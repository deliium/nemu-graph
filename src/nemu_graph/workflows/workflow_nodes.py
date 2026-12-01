"""Node registry and deterministic offline producers for the chapter graph.

Graph definitions depend only on injected ports and callables. Concrete storage,
rendering, and provider modules are never imported here.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import NoReturn, Protocol, cast
from uuid import UUID

from langgraph.types import interrupt

from nemu_graph.domain.project import Chapter
from nemu_graph.domain.revision_bundle import ProjectRevision
from nemu_graph.errors import (
    InvalidDataError,
    NemuError,
    StorageError,
    WorkflowConflictError,
    WorkflowInterruptedError,
)
from nemu_graph.services.workflow_effects import (
    MAX_EFFECT_PAYLOAD_BYTES,
    ContinuityStore,
    EffectReceipt,
    GenerationBinding,
    PanelDirectionStore,
    StoryPlanStore,
    UpstreamRef,
    WorkflowEffectStore,
    WorkflowProjectReader,
    canonical_json_bytes,
    compute_effect_key,
    derive_artifact_id,
)
from nemu_graph.services.workflow_runs import (
    STAGES,
    ApprovalDecision,
    ArtifactPointer,
    Stage,
    StartWorkflow,
)
from nemu_graph.workflows.workflow_state import (
    WorkflowState,
    pointer_from_payload,
    pointer_payload,
    validate_state_shape,
    with_warning,
)

_LOGGER = logging.getLogger("nemu_graph.workflows.workflow_nodes")

_STAGE_PREREQUISITES: dict[Stage, tuple[Stage, ...]] = {
    "load": (),
    "script_parse": ("load",),
    "narrative_plan": ("script_parse",),
    "continuity": ("narrative_plan",),
    "concept": ("continuity",),
    "concept_approval": ("concept",),
    "direction": ("continuity",),
    "layout": ("direction",),
    "render": ("layout",),
    "compose": ("layout",),
    "review": ("compose",),
    "export": ("review",),
}

# ``load`` validates and ``concept_approval`` only gates; neither produces bytes.
_NON_ARTIFACT_STAGES: frozenset[Stage] = frozenset({"load", "concept_approval"})


def _prerequisites(
    stage: Stage,
    state: WorkflowState,
    request: StartWorkflow,
) -> tuple[Stage, ...]:
    """Return the declared upstream stages, including selected branches.

    ``direction`` consumes the optional concept (and requires a completed
    approval when one is requested); ``compose`` consumes the visual receipt in
    ``comfyui`` mode. Keeping these selectors in the declaration makes the
    effect key bind every artifact the stage actually reads.
    """

    if request.generation_mode == "visual-continuity" and stage == "continuity":
        return ("load",)
    if request.generation_mode == "panel-direction" and stage == "direction":
        return ("load",)
    if stage == "direction":
        required: list[Stage] = ["continuity"]
        if state.get("develop_concept"):
            required.append("concept")
        if state.get("require_concept_approval"):
            required.append("concept_approval")
        return tuple(required)
    if stage == "compose" and state.get("mode") == "comfyui":
        return ("layout", "render")
    return _STAGE_PREREQUISITES[stage]


_PRODUCER_STAGES: tuple[Stage, ...] = tuple(
    stage for stage in STAGES if stage not in ("load", "concept_approval")
)


class RetryableStageError(Exception):
    """A known, side-effect-safe failure that may consume one retry credit."""

    code = "stage_retryable"


class StubProducer(Protocol):
    def __call__(
        self,
        context: StageContext,
        inputs: tuple[Mapping[str, object], ...],
    ) -> Mapping[str, object]: ...


@dataclass(frozen=True, slots=True)
class StageContext:
    """Declared, read-only inputs handed to one producer."""

    stage: Stage
    request: StartWorkflow
    storyboard_sha256: str
    chapter_id: UUID
    chapter_title: str
    page_count: int
    upstream: tuple[ArtifactPointer, ...]
    effect_key: str
    upstream_refs: tuple[UpstreamRef, ...] = ()


@dataclass(frozen=True, slots=True)
class StageDeps:
    request: StartWorkflow
    reader: WorkflowProjectReader
    effects: WorkflowEffectStore
    producers: Mapping[Stage, StubProducer]
    generation_binding: GenerationBinding | None = None
    story_plan: StoryPlanStore | None = None
    continuity: ContinuityStore | None = None
    direction: PanelDirectionStore | None = None


def _marker(
    context: StageContext,
    *,
    kind: str,
    extra: Mapping[str, object] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema_version": 1,
        "stage": context.stage,
        "run_id": str(context.request.run_id),
        "project_id": str(context.request.project_id),
        "chapter_id": str(context.chapter_id),
        "revision_id": str(context.request.revision_id),
        "storyboard_sha256": context.storyboard_sha256,
        "upstream": [str(pointer.artifact_id) for pointer in context.upstream],
        "kind": kind,
        "chapter_title": context.chapter_title,
        "page_count": context.page_count,
    }
    if extra:
        payload.update(extra)
    return payload


def _script_parse(
    context: StageContext, inputs: tuple[Mapping[str, object], ...]
) -> Mapping[str, object]:
    del inputs
    return _marker(context, kind="script_parse_stub")


def _narrative_plan(
    context: StageContext, inputs: tuple[Mapping[str, object], ...]
) -> Mapping[str, object]:
    del inputs
    return _marker(context, kind="narrative_plan_stub")


def _continuity(
    context: StageContext, inputs: tuple[Mapping[str, object], ...]
) -> Mapping[str, object]:
    del inputs
    return _marker(context, kind="continuity_stub")


def _concept(
    context: StageContext, inputs: tuple[Mapping[str, object], ...]
) -> Mapping[str, object]:
    del inputs
    return _marker(context, kind="concept_metadata_stub", extra={"text_only": True})


def _direction(
    context: StageContext, inputs: tuple[Mapping[str, object], ...]
) -> Mapping[str, object]:
    del inputs
    return _marker(context, kind="direction_stub")


def _layout(
    context: StageContext, inputs: tuple[Mapping[str, object], ...]
) -> Mapping[str, object]:
    del inputs
    return _marker(context, kind="layout_stub")


def _render(
    context: StageContext, inputs: tuple[Mapping[str, object], ...]
) -> Mapping[str, object]:
    del inputs
    return _marker(context, kind="render_stub", extra={"offline": True})


def _compose(
    context: StageContext, inputs: tuple[Mapping[str, object], ...]
) -> Mapping[str, object]:
    del inputs
    return _marker(context, kind="compose_plan_stub", extra={"plan_status": "planned"})


def _review(
    context: StageContext, inputs: tuple[Mapping[str, object], ...]
) -> Mapping[str, object]:
    del inputs
    return _marker(context, kind="review_plan_stub", extra={"plan_status": "planned"})


def _export(
    context: StageContext, inputs: tuple[Mapping[str, object], ...]
) -> Mapping[str, object]:
    del inputs
    return _marker(context, kind="export_plan_stub", extra={"plan_status": "planned"})


def default_stub_producers() -> dict[Stage, StubProducer]:
    """Return the deterministic offline producer registry."""

    return {
        "script_parse": _script_parse,
        "narrative_plan": _narrative_plan,
        "continuity": _continuity,
        "concept": _concept,
        "direction": _direction,
        "layout": _layout,
        "render": _render,
        "compose": _compose,
        "review": _review,
        "export": _export,
    }


def _validate_marker(
    payload: Mapping[str, object],
    *,
    stage: Stage,
    request: StartWorkflow,
    storyboard_sha256: str,
    upstream: tuple[ArtifactPointer, ...],
) -> dict[str, object]:
    marker = dict(payload)
    schema_version = marker.get("schema_version")
    kind = marker.get("kind")
    if schema_version == 2:
        if kind != "structured_v1" or not isinstance(marker.get("output"), dict):
            raise InvalidDataError("producer marker does not match its stage contract")
        generation = marker.get("generation")
        if not isinstance(generation, dict) or generation.get("contract_version") != 1:
            raise InvalidDataError("producer marker does not match its stage contract")
    elif schema_version == 1:
        if kind == "story_plan_parse_v1":
            parse = marker.get("parse")
            if not isinstance(parse, dict):
                raise InvalidDataError("producer marker does not match its stage contract")
            if not isinstance(parse.get("effect_key"), str) or not isinstance(
                parse.get("digest"), str
            ):
                raise InvalidDataError("producer marker does not match its stage contract")
        elif kind == "story_plan_v1":
            plan = marker.get("plan")
            if not isinstance(plan, dict):
                raise InvalidDataError("producer marker does not match its stage contract")
            if not isinstance(plan.get("plan_id"), str):
                raise InvalidDataError("producer marker does not match its stage contract")
        elif kind == "visual_continuity_v1":
            if stage != "continuity" or request.generation_mode != "visual-continuity":
                raise InvalidDataError("producer marker does not match its stage contract")
            continuity_id = marker.get("continuity_id")
            if (
                not isinstance(continuity_id, str)
                or len(continuity_id) != 64
                or any(character not in "0123456789abcdef" for character in continuity_id)
            ):
                raise InvalidDataError("producer marker does not match its stage contract")
            if marker.get("continuity_schema_version") != 1:
                raise InvalidDataError("producer marker does not match its stage contract")
        elif kind == "panel_direction_v1":
            if stage != "direction" or request.generation_mode != "panel-direction":
                raise InvalidDataError("producer marker does not match its stage contract")
            direction_id = marker.get("direction_id")
            if (
                not isinstance(direction_id, str)
                or len(direction_id) != 64
                or any(character not in "0123456789abcdef" for character in direction_id)
            ):
                raise InvalidDataError("producer marker does not match its stage contract")
            if marker.get("direction_schema_version") != 1:
                raise InvalidDataError("producer marker does not match its stage contract")
    else:
        raise InvalidDataError("producer marker does not match its stage contract")
    expected = {
        "stage": stage,
        "run_id": str(request.run_id),
        "project_id": str(request.project_id),
        "chapter_id": str(request.chapter_id),
        "revision_id": str(request.revision_id),
        "storyboard_sha256": storyboard_sha256,
        "upstream": [str(pointer.artifact_id) for pointer in upstream],
    }
    for key, value in expected.items():
        if marker.get(key) != value:
            raise InvalidDataError("producer marker does not match its stage contract")
    encoded = canonical_json_bytes(marker)
    if len(encoded) > MAX_EFFECT_PAYLOAD_BYTES:
        raise InvalidDataError("producer marker is too large")
    return marker


class StageNodes:
    """Builds one bound node callable per stage."""

    def __init__(self, deps: StageDeps) -> None:
        self._deps = deps

    def node(self, stage: Stage) -> Callable[[WorkflowState], WorkflowState]:
        if stage == "load":
            return self._load
        if stage == "concept_approval":
            return self._concept_approval
        return lambda state: self._run_stage(stage, state)

    def _chapter(self, revision: ProjectRevision) -> Chapter:
        for chapter in revision.project.chapters:
            if chapter.id == self._deps.request.chapter_id:
                return chapter
        raise InvalidDataError("chapter is not part of the pinned revision")

    def _revision(self) -> ProjectRevision:
        revision = self._deps.reader.load_project_revision(self._deps.request.revision_id)
        descriptor = self._deps.reader.descriptor()
        if descriptor.project_id != self._deps.request.project_id:
            raise InvalidDataError("pinned revision belongs to another project")
        if revision.project.id != self._deps.request.project_id:
            raise InvalidDataError("pinned revision project does not match")
        return revision

    def _load(self, state: WorkflowState) -> WorkflowState:
        validate_state_shape(state)
        self._chapter(self._revision())
        statuses = dict(state["stage_statuses"])
        statuses["load"] = "done"
        _LOGGER.debug(
            "workflow stage entered",
            extra={
                "event": "workflow_stage_enter",
                "run_id": str(self._deps.request.run_id),
                "stage": "load",
                "mode": state.get("mode"),
            },
        )
        return {"stage_statuses": statuses}

    def _require_prerequisites(self, stage: Stage, state: WorkflowState) -> None:
        statuses = state.get("stage_statuses", {})
        request = self._deps.request
        if request.generation_mode == "visual-continuity" and stage == "continuity":
            if statuses.get("load") != "done":
                raise InvalidDataError("workflow prerequisite is not complete")
            return
        for prerequisite in _prerequisites(stage, state, request):
            status = statuses.get(prerequisite)
            if status not in ("done", "skipped"):
                raise InvalidDataError("workflow prerequisite is not complete")

    def _upstream_receipts(
        self,
        stage: Stage,
        state: WorkflowState,
    ) -> tuple[EffectReceipt, ...]:
        statuses = state.get("stage_statuses", {})
        pointers = state.get("artifact_refs", {})
        receipts: list[EffectReceipt] = []
        for prerequisite in _prerequisites(stage, state, self._deps.request):
            if prerequisite in _NON_ARTIFACT_STAGES or statuses.get(prerequisite) == "skipped":
                continue
            pointer_payload_value = pointers.get(prerequisite)
            if pointer_payload_value is None:
                raise InvalidDataError("workflow prerequisite artifact is missing")
            pointer = pointer_from_payload(pointer_payload_value)
            if pointer.revision_id != self._deps.request.revision_id:
                raise StorageError("workflow prerequisite revision does not match")
            receipt = self._deps.effects.get_by_artifact(
                self._deps.request.run_id, pointer.revision_id, pointer.artifact_id
            )
            if receipt.stage != prerequisite:
                raise StorageError("workflow prerequisite stage does not match")
            receipts.append(receipt)
        return tuple(receipts)

    def _raise_interrupted(self, stage: Stage) -> NoReturn:
        _LOGGER.error(
            "workflow stage interrupted",
            extra={
                "event": "workflow_stage_interrupted",
                "run_id": str(self._deps.request.run_id),
                "stage": stage,
                "error_code": "workflow_interrupted",
            },
        )
        raise WorkflowInterruptedError() from None

    def _run_stage(self, stage: Stage, state: WorkflowState) -> WorkflowState:
        try:
            validate_state_shape(state)
            if state.get("outcome") != "running":
                return {}
            self._require_prerequisites(stage, state)
            revision = self._revision()
            chapter = self._chapter(revision)
            storyboard_sha256 = revision.manifest.storyboard_sha256
            receipts = self._upstream_receipts(stage, state)
            upstream = tuple(receipt.pointer() for receipt in receipts)
            effect_storyboard = (
                self._deps.request.direction.continuity_id
                if self._deps.request.generation_mode == "panel-direction"
                and self._deps.request.direction is not None
                else storyboard_sha256
            )
            effect_key = compute_effect_key(
                self._deps.request,
                stage,
                storyboard_sha256=effect_storyboard,
                upstream=tuple(
                    UpstreamRef(
                        artifact_id=str(receipt.artifact_id),
                        revision_id=str(receipt.revision_id),
                        payload_sha256=receipt.payload_sha256,
                    )
                    for receipt in receipts
                ),
                binding=self._deps.generation_binding,
            )
        except NemuError as error:
            return self._fail(state, stage, error.code)
        except Exception:
            self._raise_interrupted(stage)

        _LOGGER.debug(
            "workflow stage entered",
            extra={
                "event": "workflow_stage_enter",
                "run_id": str(self._deps.request.run_id),
                "stage": stage,
                "mode": state.get("mode"),
            },
        )

        context = StageContext(
            stage=stage,
            request=self._deps.request,
            storyboard_sha256=storyboard_sha256,
            chapter_id=chapter.id,
            chapter_title=chapter.title,
            page_count=len(chapter.pages),
            upstream=upstream,
            effect_key=effect_key,
            upstream_refs=tuple(
                UpstreamRef(
                    artifact_id=str(receipt.artifact_id),
                    revision_id=str(receipt.revision_id),
                    payload_sha256=receipt.payload_sha256,
                )
                for receipt in receipts
            ),
        )

        try:
            existing = self._deps.effects.get_by_key(effect_key)
            if existing is not None:
                _validate_marker(
                    existing.decoded(),
                    stage=stage,
                    request=self._deps.request,
                    storyboard_sha256=storyboard_sha256,
                    upstream=upstream,
                )
                self._validate_story_plan_backing(stage, existing)
                self._validate_continuity_backing(stage, existing)
                self._validate_direction_backing(stage, existing)
        except NemuError as error:
            return self._fail(state, stage, error.code)
        if existing is not None:
            _LOGGER.debug(
                "workflow effect reused",
                extra={
                    "event": "workflow_effect_reused",
                    "run_id": str(self._deps.request.run_id),
                    "stage": stage,
                    "artifact_id": str(existing.artifact_id),
                },
            )
            return self._mark_done(state, stage, existing.pointer())

        if stage == "continuity" and self._deps.request.generation_mode == "visual-continuity":
            try:
                recovered = self._recover_continuity_publication(state, context, effect_key)
            except NemuError as error:
                return self._fail(state, stage, error.code)
            if recovered is not None:
                return recovered
        if stage == "direction" and self._deps.request.generation_mode == "panel-direction":
            try:
                recovered = self._recover_direction_publication(state, context, effect_key)
            except NemuError as error:
                return self._fail(state, stage, error.code)
            if recovered is not None:
                return recovered

        producer = self._deps.producers.get(stage)
        if producer is None:
            return self._fail(state, stage, "producer_registry_incomplete")
        try:
            payload = producer(context, tuple(receipt.decoded() for receipt in receipts))
            marker = _validate_marker(
                payload,
                stage=stage,
                request=self._deps.request,
                storyboard_sha256=storyboard_sha256,
                upstream=upstream,
            )
        except RetryableStageError:
            return self._retry_or_fail(state, stage)
        except WorkflowConflictError:
            # A story-plan resume without pinned source must stay resumable.
            raise
        except NemuError as error:
            return self._fail(state, stage, error.code)
        except Exception:
            self._raise_interrupted(stage)

        encoded = canonical_json_bytes(marker)
        receipt = EffectReceipt(
            effect_key=effect_key,
            artifact_id=derive_artifact_id(effect_key),
            run_id=self._deps.request.run_id,
            revision_id=self._deps.request.revision_id,
            stage=stage,
            payload_sha256=hashlib.sha256(encoded).hexdigest(),
            payload=encoded,
        )
        try:
            stored = self._deps.effects.put(receipt)
        except NemuError as error:
            if (
                stage == "narrative_plan"
                and self._deps.request.generation_mode == "story-plan"
                and self._deps.story_plan is not None
                and self._deps.story_plan.has_plan(self._deps.request.run_id)
            ):
                # The artifact is committed; only its acknowledgment is missing.
                # Surface recoverable uncertainty instead of a terminal failure.
                self._raise_interrupted(stage)
            if (
                stage == "continuity"
                and self._deps.request.generation_mode == "visual-continuity"
                and self._deps.continuity is not None
                and self._deps.continuity.has_publication(self._deps.request.run_id)
            ):
                self._raise_interrupted(stage)
            if (
                stage == "direction"
                and self._deps.request.generation_mode == "panel-direction"
                and self._deps.direction is not None
                and self._deps.direction.has_publication(self._deps.request.run_id)
            ):
                self._raise_interrupted(stage)
            return self._fail(state, stage, error.code)

        _LOGGER.debug(
            "workflow effect committed",
            extra={
                "event": "workflow_effect_committed",
                "run_id": str(self._deps.request.run_id),
                "stage": stage,
                "artifact_id": str(stored.artifact_id),
            },
        )
        return self._mark_done(state, stage, stored.pointer())

    def _validate_story_plan_backing(self, stage: Stage, receipt: EffectReceipt) -> None:
        if self._deps.request.generation_mode != "story-plan":
            return
        store = self._deps.story_plan
        if store is None:
            raise StorageError("story plan storage is unavailable")
        marker = receipt.decoded()
        if stage == "script_parse":
            parse = marker.get("parse")
            if not isinstance(parse, Mapping):
                raise StorageError("story plan parse marker is invalid")
            record = store.get_parse(self._deps.request.run_id)
            if record is None:
                raise StorageError("story plan parse metadata is missing")
            if (
                record.effect_key != parse.get("effect_key")
                or record.digest != parse.get("digest")
                or record.metadata_version != parse.get("metadata_version")
            ):
                raise StorageError("story plan parse metadata does not match its receipt")
        elif stage == "narrative_plan":
            plan = marker.get("plan")
            if not isinstance(plan, Mapping):
                raise StorageError("story plan marker is invalid")
            reference = store.get_for_run(self._deps.request.run_id)
            if reference is None:
                raise StorageError("story plan association is missing")
            if reference.plan_id != plan.get("plan_id"):
                raise StorageError("story plan association does not match its receipt")
            store.get_by_id(reference.plan_id)

    def _validate_continuity_backing(self, stage: Stage, receipt: EffectReceipt) -> None:
        if self._deps.request.generation_mode != "visual-continuity" or stage != "continuity":
            return
        store = self._deps.continuity
        if store is None:
            raise StorageError("continuity storage is unavailable")
        marker = receipt.decoded()
        published = store.get_for_run(self._deps.request.run_id)
        if published is None:
            raise StorageError("continuity publication is missing")
        if (
            marker.get("continuity_id") != published.continuity_id
            or marker.get("continuity_schema_version") != published.schema_version
        ):
            raise StorageError("continuity marker does not match its publication")

    def _recover_continuity_publication(
        self,
        struct_state: WorkflowState,
        context: StageContext,
        effect_key: str,
    ) -> WorkflowState | None:
        store = self._deps.continuity
        if store is None:
            raise StorageError("continuity storage is unavailable")
        published = store.get_for_run(context.request.run_id)
        if published is None:
            return None
        if published.effect_key != effect_key:
            raise StorageError("continuity publication does not match its effect key")
        marker = _marker(
            context,
            kind="visual_continuity_v1",
            extra={
                "continuity_id": published.continuity_id,
                "continuity_schema_version": published.schema_version,
            },
        )
        _validate_marker(
            marker,
            stage="continuity",
            request=context.request,
            storyboard_sha256=context.storyboard_sha256,
            upstream=context.upstream,
        )
        encoded = canonical_json_bytes(marker)
        receipt = EffectReceipt(
            effect_key=effect_key,
            artifact_id=derive_artifact_id(effect_key),
            run_id=context.request.run_id,
            revision_id=context.request.revision_id,
            stage="continuity",
            payload_sha256=hashlib.sha256(encoded).hexdigest(),
            payload=encoded,
        )
        try:
            stored = self._deps.effects.put(receipt)
        except NemuError:
            self._raise_interrupted("continuity")
        _LOGGER.debug(
            "continuity publication recovered",
            extra={
                "event": "continuity_replayed",
                "run_id": str(context.request.run_id),
                "stage": "continuity",
                "artifact_id": published.continuity_id,
            },
        )
        return self._mark_done(struct_state, "continuity", stored.pointer())

    def _validate_direction_backing(self, stage: Stage, receipt: EffectReceipt) -> None:
        if self._deps.request.generation_mode != "panel-direction" or stage != "direction":
            return
        store = self._deps.direction
        if store is None:
            raise StorageError("direction storage is unavailable")
        marker = receipt.decoded()
        published = store.get_for_run(self._deps.request.run_id)
        if published is None:
            raise StorageError("direction publication is missing")
        if (
            marker.get("direction_id") != published.direction_id
            or marker.get("direction_schema_version") != published.schema_version
        ):
            raise StorageError("direction marker does not match its publication")

    def _recover_direction_publication(
        self,
        struct_state: WorkflowState,
        context: StageContext,
        effect_key: str,
    ) -> WorkflowState | None:
        store = self._deps.direction
        if store is None:
            raise StorageError("direction storage is unavailable")
        published = store.get_pending_for_run(context.request.run_id)
        if published is None:
            return None
        if published.effect_key != effect_key:
            raise StorageError("direction publication does not match its effect key")
        marker = _marker(
            context,
            kind="panel_direction_v1",
            extra={
                "direction_id": published.direction_id,
                "direction_schema_version": published.schema_version,
            },
        )
        _validate_marker(
            marker,
            stage="direction",
            request=context.request,
            storyboard_sha256=context.storyboard_sha256,
            upstream=context.upstream,
        )
        encoded = canonical_json_bytes(marker)
        receipt = EffectReceipt(
            effect_key=effect_key,
            artifact_id=derive_artifact_id(effect_key),
            run_id=context.request.run_id,
            revision_id=context.request.revision_id,
            stage="direction",
            payload_sha256=hashlib.sha256(encoded).hexdigest(),
            payload=encoded,
        )
        try:
            stored = self._deps.effects.put(receipt)
        except NemuError:
            self._raise_interrupted("direction")
        _LOGGER.debug(
            "direction publication recovered",
            extra={
                "event": "direction_replayed",
                "run_id": str(context.request.run_id),
                "stage": "direction",
                "artifact_id": published.direction_id,
            },
        )
        return self._mark_done(struct_state, "direction", stored.pointer())

    def _mark_done(
        self,
        state: WorkflowState,
        stage: Stage,
        pointer: ArtifactPointer,
    ) -> WorkflowState:
        statuses = dict(state["stage_statuses"])
        statuses[stage] = "done"
        pointers = dict(state.get("artifact_refs", {}))
        pointers[stage] = pointer_payload(pointer)
        update: WorkflowState = {
            "stage_statuses": statuses,
            "artifact_refs": pointers,
        }
        if stage == "continuity" and self._deps.request.generation_mode == "visual-continuity":
            update["outcome"] = "completed"
            return update
        if stage == "direction" and self._deps.request.generation_mode == "panel-direction":
            for downstream in (
                "script_parse",
                "narrative_plan",
                "continuity",
                "concept",
                "concept_approval",
                "layout",
                "render",
                "compose",
                "review",
                "export",
            ):
                statuses[downstream] = "skipped"
            update["stage_statuses"] = statuses
            update["outcome"] = "completed"
            return update
        if stage == "export" or (
            stage == "narrative_plan" and self._deps.request.generation_mode == "story-plan"
        ):
            if self._deps.request.generation_mode == "story-plan":
                for downstream in (
                    "continuity",
                    "concept",
                    "concept_approval",
                    "direction",
                    "layout",
                    "render",
                    "compose",
                    "review",
                    "export",
                ):
                    statuses[cast(Stage, downstream)] = "skipped"
                update["stage_statuses"] = statuses
            update["outcome"] = "completed"
        return update

    def _fail(self, state: WorkflowState, stage: Stage, code: str) -> WorkflowState:
        statuses = dict(state["stage_statuses"])
        statuses[stage] = "failed"
        _LOGGER.warning(
            "workflow stage failed",
            extra={
                "event": "workflow_stage_failed",
                "run_id": str(self._deps.request.run_id),
                "stage": stage,
                "status": "failed",
                "error_code": code,
            },
        )
        return {
            "stage_statuses": statuses,
            "outcome": "failed",
            "error_code": code,
        }

    def _retry_or_fail(self, state: WorkflowState, stage: Stage) -> WorkflowState:
        budget = state.get("retries_remaining", 0)
        statuses = dict(state["stage_statuses"])
        if budget <= 0:
            return self._fail(state, stage, "retry_exhausted")
        statuses[stage] = "retry_pending"
        _LOGGER.warning(
            "workflow stage retry",
            extra={
                "event": "workflow_stage_retry",
                "run_id": str(self._deps.request.run_id),
                "stage": stage,
                "status": "retry_pending",
                "retries_remaining": budget - 1,
            },
        )
        return {
            "stage_statuses": statuses,
            "retries_remaining": budget - 1,
            "warning_codes": with_warning(list(state.get("warning_codes", [])), "retry_scheduled"),
            "outcome": "running",
        }

    def _concept_approval(self, state: WorkflowState) -> WorkflowState:
        try:
            validate_state_shape(state)
            if state.get("outcome") != "running":
                return {}
            self._require_prerequisites("concept_approval", state)
            pointer_value = state.get("artifact_refs", {}).get("concept")
            if pointer_value is None:
                return self._fail(state, "concept_approval", "missing_concept_artifact")
            pointer = pointer_from_payload(pointer_value)
        except NemuError as error:
            return self._fail(state, "concept_approval", error.code)
        except Exception:
            self._raise_interrupted("concept_approval")

        # Side-effect-free preamble: no writes, receipts, or notifications occur
        # before the single human interrupt.
        decision = interrupt(
            {
                "kind": "concept_approval",
                "concept": pointer_payload(pointer),
            }
        )
        statuses = dict(state["stage_statuses"])
        try:
            validated = _parse_decision(decision)
        except InvalidDataError:
            statuses["concept_approval"] = "failed"
            return {
                "stage_statuses": statuses,
                "outcome": "failed",
                "error_code": "invalid_data",
            }
        if validated == "approve":
            statuses["concept_approval"] = "done"
            return {"stage_statuses": statuses}
        statuses["concept_approval"] = "rejected"
        return {
            "stage_statuses": statuses,
            "outcome": "rejected",
            "error_code": None,
        }


def _parse_decision(decision: object) -> ApprovalDecision:
    if not isinstance(decision, Mapping):
        raise InvalidDataError("approval decision is invalid")
    value = decision.get("decision")
    if value == "approve":
        return "approve"
    if value == "reject":
        return "reject"
    raise InvalidDataError("approval decision is invalid")


__all__ = [
    "RetryableStageError",
    "StageContext",
    "StageDeps",
    "StageNodes",
    "StubProducer",
    "default_stub_producers",
]
