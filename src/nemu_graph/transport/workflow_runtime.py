"""Dependency assembly for the durable chapter workflow runtime.

This is the only module that combines repository sessions, the official saver,
published revisions, offline stubs, settings, and the structured provider.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast
from uuid import UUID

import httpx
from pydantic import BaseModel, TypeAdapter, ValidationError

from nemu_graph.composition.structural_svg import render_structural_svg
from nemu_graph.domain.concept_png import MAX_CONCEPT_PNG_BYTES, concept_png_dimensions
from nemu_graph.domain.concepts import (
    CandidatePackageV1,
    ConceptFixtureRepliesV1,
    ConceptInputV1,
    ConceptRegistrationV1,
    ConceptReviewCommandV1,
    VisualPropBindingsV1,
    concept_digest,
    decode_concept,
    encode_concept,
)
from nemu_graph.domain.continuity import decode_continuity_input
from nemu_graph.domain.execution import CancellationToken, ExecutionControl
from nemu_graph.domain.incremental_review import (
    ArtistPaintEditV1,
    CandidateManifestV1,
    ReviewRunRecordV1,
    ReviewTargetV1,
    RevisionDecisionV1,
)
from nemu_graph.domain.panel_direction import (
    build_manifest,
    direction_seed_digest,
    encode_direction_seed,
    encode_page_direction,
    page_direction_digest,
)
from nemu_graph.domain.revision_bundle import ProjectRevision
from nemu_graph.domain.story_plan import (
    ScriptMarkdownError,
    SourceSpan,
    StoryPlanOptions,
    blocking_finding,
    remediation_for,
)
from nemu_graph.domain.structural_nemu import (
    CachedStructuralPageV1,
    StructuralChapterInputV1,
    StructuralExportResult,
    StructuralManifestV1,
    StructuralPageBlobRefV1,
    StructuralPageLayoutV1,
    StructuralPageRefV1,
    StructuralPageResultV1,
    StructuralPreset,
    chapter_input_fingerprint,
    page_input_fingerprint,
    preset_geometry,
)
from nemu_graph.domain.values import Sha256, VersionRef
from nemu_graph.errors import (
    ConceptAncestryUnverifiedError,
    ContinuityNotReadyError,
    DirectionNotReadyError,
    GenerationConfigError,
    GenerationInputError,
    InvalidDataError,
    NemuError,
    NotFoundError,
    StorageError,
    StoryPlanFailedError,
    StoryPlanNotReadyError,
    StructuralLayoutInvalidError,
    StructuredOutputExhaustedError,
    WorkflowConflictError,
)
from nemu_graph.generation.models import StructuredLLMRequest, StructuredLLMResult
from nemu_graph.generation.panel_direction_stages import PANEL_DIRECTION_SPEC
from nemu_graph.generation.stage_outputs import NarrativePlanV1, ParsedScriptV1
from nemu_graph.generation.stages import (
    spec_for,
)
from nemu_graph.generation.story_plan_stages import (
    SceneDecisionV1,
    SegmentationDecisionV1,
)
from nemu_graph.integrations.fixtures import (
    FixtureConceptRenderBackend,
    FixtureLLMProvider,
    FixtureVisualRenderBackend,
)
from nemu_graph.integrations.providers import build_llm_provider
from nemu_graph.layout.structural_input import project_structural_inputs
from nemu_graph.layout.structural_layout import layout_page, validate_layout
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.mvp_inputs import read_owned_bytes
from nemu_graph.repositories.review_checkpoints import (
    open_review_checkpoint_connection,
    review_checkpoint_exists,
)
from nemu_graph.repositories.review_invocation import review_invocation_gate
from nemu_graph.repositories.revision_review_inputs import (
    read_review_decision,
    read_review_start,
)
from nemu_graph.repositories.revision_reviews import RevisionReviewRepository
from nemu_graph.repositories.script_inputs import (
    load_concept_input,
    load_continuity_source,
    load_markdown_source,
    load_script_source,
)
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.services.concept_media import (
    FixtureConceptMedia,
    concept_reference_package,
    snapshot_artist_media,
    verify_concept_references,
)
from nemu_graph.services.concept_planning import (
    ConceptBindingScope,
    bind_concept_input,
    concept_binding,
    concept_policy,
)
from nemu_graph.services.concept_projection import (
    VisualSelector,
    build_visual_context,
    check_visual_freshness,
    publish_fixture_render,
    verify_visual_render,
)
from nemu_graph.services.concept_review import ConceptReviewService
from nemu_graph.services.continuity import (
    bind_continuity_inputs,
    catalog_digest,
    enrich_snapshot_pins,
    evaluate_continuity,
)
from nemu_graph.services.generation_context import (
    build_continuity_input,
    build_narrative_plan_input,
    build_script_parse_input,
)
from nemu_graph.services.generation_gateway import (
    GenerationContext,
    GenerationPolicy,
    StructuredGenerationGateway,
)
from nemu_graph.services.incremental_stages import ReviewMaterializer, StageExecutor
from nemu_graph.services.panel_direction import (
    build_direction_seed,
    build_direction_stage_input,
    creative_decision,
    materialize_direction_page,
    seed_digest,
)
from nemu_graph.services.ports import (
    ContinuitySource,
    MarkdownSource,
    RevisionReviewStore,
    ScriptSource,
    StructuredLLMProvider,
)
from nemu_graph.services.revision_review_runs import (
    RenderExecutor,
    ReviewStatus,
    ReviewUsage,
    RevisionReviewService,
)
from nemu_graph.services.script_markdown import ParsedChapter, parse_chapter_markdown
from nemu_graph.services.story_planning import (
    SceneDecisionResult,
    SceneUnit,
    SegmentationUnit,
    assemble_story_plan,
    build_scene_unit,
    build_segmentation_unit,
    segment_parsed_chapter,
    verify_plan_against_projection,
    verify_plan_against_source,
)
from nemu_graph.services.workflow_effects import (
    DIRECTION_EFFECT_BINDING_VERSION,
    DIRECTION_RECIPE_REVISION,
    STORY_PLAN_EFFECT_BINDING_VERSION,
    STORY_PLAN_RECIPE_REVISION,
    STRUCTURED_EFFECT_BINDING_VERSION,
    STRUCTURED_STAGES,
    ContinuityStore,
    GenerationBinding,
    GenerationStore,
    GenerationUnit,
    PanelDirectionRegistrationV1,
    PanelDirectionStore,
    SourceKind,
    StoryPlanFailure,
    StoryPlanParseRecord,
    StoryPlanStore,
    WorkflowSessionPort,
    canonical_json_bytes,
    compute_direction_unit_effect_key,
    compute_story_plan_unit_effect_key,
    make_page_refs,
)
from nemu_graph.services.workflow_runs import (
    ApprovalResume,
    ConceptMedia,
    ConceptPlanner,
    ConceptRunInputsV1,
    ContinueRun,
    ContinuityResult,
    ContinuityRunInputs,
    DirectionResult,
    DirectionRunInputsV1,
    DirectionSeedRefV1,
    Stage,
    StartWorkflow,
    StoryPlanResult,
    WorkflowRunService,
    WorkflowStatus,
    WorkflowUsage,
)
from nemu_graph.settings import Settings, load_settings
from nemu_graph.transport.mvp_delivery import (
    BuildOptions,
    build_project,
    export_accepted_pages,
    revise_project,
)
from nemu_graph.transport.mvp_editor import (
    EditorPrepareOptions,
    EditorPrepareResult,
    prepare_editor,
)
from nemu_graph.transport.mvp_planning import (
    CatalogBootstrapResult,
    InitResult,
    PlanOptions,
    PlanResult,
    bootstrap_catalog,
    initialize_project,
    plan_chapter,
)
from nemu_graph.transport.page_export_runtime import (
    export_pages,
    load_page_composition_inputs,
)
from nemu_graph.transport.render_runtime import (  # noqa: F401
    ConceptRenderSourceV1 as ConceptRenderSourceV1,
)
from nemu_graph.transport.render_runtime import (
    ConceptRenderTargetV1 as ConceptRenderTargetV1,
)
from nemu_graph.transport.render_runtime import (
    PanelRenderTargetV1 as PanelRenderTargetV1,
)
from nemu_graph.transport.render_runtime import (
    PlannedConceptBriefLookup as PlannedConceptBriefLookup,
)
from nemu_graph.transport.render_runtime import (
    RenderCommandResult as RenderCommandResult,
)
from nemu_graph.transport.render_runtime import (
    RenderJobV1 as RenderJobV1,
)
from nemu_graph.transport.render_runtime import (
    RenderManifestV1 as RenderManifestV1,
)
from nemu_graph.transport.render_runtime import (
    RenderStartOptions as RenderStartOptions,
)
from nemu_graph.transport.render_runtime import (
    prepare_concept_render as prepare_concept_render,
)
from nemu_graph.transport.render_runtime import (
    prepare_panel_render as prepare_panel_render,
)
from nemu_graph.transport.render_runtime import (
    read_planned_concept_brief as read_planned_concept_brief,
)
from nemu_graph.transport.render_runtime import (
    render_cancel as render_cancel,
)
from nemu_graph.transport.render_runtime import (
    render_media as render_media,
)
from nemu_graph.transport.render_runtime import (
    render_resume as render_resume,
)
from nemu_graph.transport.render_runtime import (
    render_start as render_start,
)
from nemu_graph.transport.render_runtime import (
    render_status as render_status,
)
from nemu_graph.workflows.checkpoints import make_checkpointer
from nemu_graph.workflows.concept_workflow import ConceptWorkflowDeps
from nemu_graph.workflows.incremental_review import (
    IncrementalReviewDeps,
    build_incremental_review_graph,
)
from nemu_graph.workflows.workflow_nodes import (
    StageContext,
    StubProducer,
    default_stub_producers,
)
from nemu_graph.workflows.workflow_runtime import (
    LangGraphWorkflowRunService,
    WorkflowRuntime,
)

_LOGGER = logging.getLogger("nemu_graph.transport.workflow_runtime")

ProviderFactory = Callable[[], StructuredLLMProvider]


class _EphemeralDeepSeek:
    """Build a caller-owned HTTPX client per attempt and always close it."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def generate_structured(
        self,
        request: StructuredLLMRequest,
        execution: ExecutionControl,
    ) -> StructuredLLMResult:
        client = httpx.Client(trust_env=False, follow_redirects=False)
        try:
            provider = build_llm_provider(self._settings, client)
            if provider is None:
                raise GenerationConfigError("structured generation provider is disabled")
            structured = cast(StructuredLLMProvider, provider)
            return structured.generate_structured(request, execution)
        finally:
            client.close()


class _LazyProvider:
    """Resolve settings and provider only when an attempt actually dispatches."""

    def __init__(
        self,
        env_file: Path | None,
        provider_factory: ProviderFactory | None,
        backend: str,
        policy: GenerationPolicy,
        *,
        concept: bool = False,
    ) -> None:
        self._env_file = env_file
        self._provider_factory = provider_factory
        self._backend = backend
        self._policy = policy
        self._provider: StructuredLLMProvider | None = None
        self._concept = concept

    def generate_structured(
        self,
        request: StructuredLLMRequest,
        execution: ExecutionControl,
    ) -> StructuredLLMResult:
        if self._provider is None:
            if self._backend != self._policy.backend:
                raise GenerationConfigError("generation backend differs from the registered run")
            if self._provider_factory is not None:
                self._provider = self._provider_factory()
            else:
                settings = load_settings(self._env_file)
                if settings.llm_provider == "disabled":
                    raise GenerationConfigError("structured generation provider is disabled")
                live_policy = policy_from_settings(settings, backend=self._backend)
                if self._concept:
                    live_policy = concept_policy(live_policy)
                if live_policy.fingerprint() != self._policy.fingerprint():
                    raise GenerationConfigError(
                        "generation settings differ from the registered run"
                    )
                self._provider = _EphemeralDeepSeek(settings)
        return self._provider.generate_structured(request, execution)


class _StructuredStageProducer:
    """Bind one graph stage to the injected gateway and typed upstream output."""

    def __init__(
        self,
        reader: SQLiteProjectStore,
        gateway: StructuredGenerationGateway,
        binding: GenerationBinding,
        script_loader: Callable[[], ScriptSource | None],
        *,
        input_ceiling: int,
        cancellation: CancellationToken | None,
    ) -> None:
        self._reader = reader
        self._gateway = gateway
        self._binding = binding
        self._script_loader = script_loader
        self._input_ceiling = input_ceiling
        self._cancellation = cancellation or CancellationToken()

    def __call__(
        self,
        context: StageContext,
        inputs: tuple[Mapping[str, object], ...],
    ) -> Mapping[str, object]:
        stage = context.stage
        if stage not in STRUCTURED_STAGES:
            raise InvalidDataError("stage is not a structured generation stage")
        revision = self._reader.load_project_revision(context.request.revision_id)
        base = GenerationContext(
            request=context.request,
            stage=stage,
            spec=spec_for(stage),
            effect_key=context.effect_key,
            storyboard_sha256=context.storyboard_sha256,
            upstream=context.upstream_refs,
            upstream_digests=_upstream_digests(inputs),
            binding=self._binding,
            policy=self._gateway.policy,
        )
        recovered = self._gateway.recover(base)
        if recovered is not None:
            _LOGGER.info(
                "structured stage recovered",
                extra={
                    "event": "structured_stage_recovered",
                    "run_id": str(context.request.run_id),
                    "stage": stage,
                },
            )
            return recovered.marker

        script: ScriptSource | None = None
        if stage == "script_parse" and self._binding.source_kind == "script":
            script = self._script_loader()
            if script is None:
                raise InvalidDataError("script input is unavailable")
            if script.sha256 != self._binding.source_sha256:
                raise InvalidDataError("script input changed since the run was registered")

        if stage == "script_parse":
            stage_input = build_script_parse_input(
                revision,
                context.chapter_id,
                script,
                input_ceiling=self._input_ceiling,
            )
        elif stage == "narrative_plan":
            parsed = _upstream_model(inputs, ParsedScriptV1)
            stage_input = build_narrative_plan_input(
                revision,
                context.chapter_id,
                parsed,
                input_ceiling=self._input_ceiling,
            )
        else:
            plan = _upstream_model(inputs, NarrativePlanV1)
            stage_input = build_continuity_input(
                revision,
                context.chapter_id,
                plan,
                input_ceiling=self._input_ceiling,
            )
        outcome = self._gateway.generate(
            replace(base, stage_input=stage_input),
            ExecutionControl(cancellation=self._cancellation),
        )
        return outcome.marker


def _upstream_digests(inputs: tuple[Mapping[str, object], ...]) -> tuple[str, ...]:
    digests: list[str] = []
    for marker in inputs:
        generation = marker.get("generation")
        if isinstance(generation, Mapping):
            digest = generation.get("output_sha256")
            if isinstance(digest, str):
                digests.append(digest)
    return tuple(digests)


def _upstream_model[ModelT: BaseModel](
    inputs: tuple[Mapping[str, object], ...],
    model: type[ModelT],
) -> ModelT:
    if not inputs:
        raise InvalidDataError("required structured upstream output is missing")
    marker = inputs[-1]
    if marker.get("schema_version") != 2 or marker.get("kind") != "structured_v1":
        raise InvalidDataError("required structured upstream output is missing")
    output = marker.get("output")
    if not isinstance(output, Mapping):
        raise InvalidDataError("structured upstream output is corrupt")
    try:
        return model.model_validate(dict(output))
    except Exception:
        raise InvalidDataError("structured upstream output is corrupt") from None


def _story_marker(
    context: StageContext,
    *,
    kind: str,
    extra: Mapping[str, object],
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
    payload.update(extra)
    return payload


def _span_payload(span: SourceSpan) -> dict[str, object]:
    return span.model_dump(mode="json")


def _finding_payload(
    code: str,
    *,
    event_ids: tuple[int, ...] = (),
    spans: tuple[SourceSpan, ...] = (),
) -> dict[str, object]:
    return {
        "code": code,
        "severity": blocking_finding(code),
        "event_ids": list(event_ids),
        "spans": [_span_payload(span) for span in spans],
        "remediation": remediation_for(code),
    }


class _StoryPlanProducerBase:
    """Shared unit execution and safe failure recording for story planning."""

    def __init__(
        self,
        reader: SQLiteProjectStore,
        gateway: StructuredGenerationGateway,
        generation_store: GenerationStore,
        binding: GenerationBinding,
        store: StoryPlanStore,
        source_loader: Callable[[], MarkdownSource | None],
        *,
        input_ceiling: int,
        cancellation: CancellationToken | None,
    ) -> None:
        self._reader = reader
        self._gateway = gateway
        self._generation_store = generation_store
        self._binding = binding
        self._store = store
        self._source_loader = source_loader
        self._input_ceiling = input_ceiling
        self._cancellation = cancellation or CancellationToken()

    def _options(self) -> StoryPlanOptions:
        options = self._binding.story_options()
        if options is None:
            raise StorageError("story plan options are missing")
        return options

    def _source(self) -> MarkdownSource:
        source = self._source_loader()
        if source is None:
            raise WorkflowConflictError("story plan source is required to resume")
        if source.sha256 != self._binding.source_sha256:
            raise WorkflowConflictError("story plan source does not match the run")
        return source

    def _unit_context(
        self,
        unit: SceneUnit | SegmentationUnit,
        context: StageContext,
        stage: Stage,
    ) -> tuple[str, GenerationUnit]:
        provisional = GenerationUnit(
            kind="scene" if isinstance(unit, SceneUnit) else "segmentation",
            ordinal=unit.ordinal,
            slot=unit.ordinal,
            input_digest=unit.stage_input.digest,
            source_digest=unit.source_digest,
            spec_digest=unit.spec.schema_digest(),
            effect_key=unit.stage_input.digest,
            input_digests=(unit.stage_input.digest,),
            coordinates=unit.coordinates,
        )
        effect_key = compute_story_plan_unit_effect_key(
            context.request, stage, self._binding, provisional
        )
        return effect_key, replace(provisional, effect_key=effect_key)

    def _run_unit(
        self,
        unit: SceneUnit | SegmentationUnit,
        context: StageContext,
        stage: Stage,
        parsed: ParsedChapter,
    ) -> BaseModel:
        effect_key, generation_unit = self._unit_context(unit, context, stage)
        _LOGGER.debug(
            "story plan unit dispatched",
            extra={
                "event": "story_plan_unit",
                "run_id": str(context.request.run_id),
                "stage": stage,
                "kind": generation_unit.kind,
                "ordinal": unit.ordinal,
                "estimated_input_tokens": unit.stage_input.estimated_input_tokens,
            },
        )
        generation = GenerationContext(
            request=context.request,
            stage=stage,
            spec=unit.spec,
            effect_key=effect_key,
            storyboard_sha256=context.storyboard_sha256,
            upstream=context.upstream_refs,
            binding=self._binding,
            policy=self._gateway.policy,
            stage_input=unit.stage_input,
            unit=generation_unit,
        )
        try:
            outcome = self._gateway.generate(
                generation, ExecutionControl(cancellation=self._cancellation)
            )
        except StructuredOutputExhaustedError as error:
            code = self._terminal_code(effect_key)
            local_findings = error.findings or self._stored_findings(effect_key)
            findings = self._anchored_findings(local_findings, unit, parsed, code)
            _LOGGER.warning(
                "story plan unit exhausted",
                extra={
                    "event": "story_plan_unit_exhausted",
                    "run_id": str(context.request.run_id),
                    "stage": stage,
                    "kind": generation_unit.kind,
                    "ordinal": unit.ordinal,
                    "error_code": code,
                },
            )
            self._record_failure(context.stage, code, findings)
            raise
        except GenerationInputError:
            self._record_failure(
                context.stage,
                "generation_input_too_large",
                (_finding_payload("source_limit"),),
            )
            raise
        return outcome.output

    def _recover_unit(
        self,
        unit: SceneUnit | SegmentationUnit,
        context: StageContext,
        stage: Stage,
    ) -> BaseModel | None:
        effect_key, generation_unit = self._unit_context(unit, context, stage)
        generation = GenerationContext(
            request=context.request,
            stage=stage,
            spec=unit.spec,
            effect_key=effect_key,
            storyboard_sha256=context.storyboard_sha256,
            upstream=context.upstream_refs,
            binding=self._binding,
            policy=self._gateway.policy,
            stage_input=unit.stage_input,
            unit=generation_unit,
        )
        outcome = self._gateway.recover(generation)
        return None if outcome is None else outcome.output

    def _replay_failure(self) -> None:
        failure = self._store.get_failure(self._binding.run_id)
        if failure is None:
            return
        _LOGGER.warning(
            "story plan failure replayed",
            extra={
                "event": "story_plan_failure_replayed",
                "run_id": str(self._binding.run_id),
                "failed_stage": failure.failed_stage,
                "error_code": failure.error_code,
            },
        )
        raise StoryPlanFailedError(failure.error_code, failure.findings)

    def _terminal_code(self, effect_key: str) -> str:
        records = self._generation_store.attempts(effect_key)
        for record in reversed(records):
            if record.outcome == "invalid" and record.error_code:
                return record.error_code
        return "structured_output_exhausted"

    def _stored_findings(self, effect_key: str) -> tuple[dict[str, object], ...]:
        records = self._generation_store.attempts(effect_key)
        for record in reversed(records):
            if record.outcome != "invalid":
                continue
            findings = self._generation_store.unit_findings(effect_key, record.attempt_number)
            if findings:
                return findings
        return ()

    def _anchored_findings(
        self,
        local_findings: tuple[dict[str, object], ...],
        unit: SceneUnit | SegmentationUnit,
        parsed: ParsedChapter,
        fallback_code: str,
    ) -> tuple[dict[str, object], ...]:
        if not local_findings:
            return (_finding_payload(fallback_code),)
        produced: list[dict[str, object]] = []
        for item in local_findings:
            code = str(item.get("code") or fallback_code)
            raw_ids = item.get("local_event_ids")
            local_ids = tuple(int(value) for value in raw_ids) if isinstance(raw_ids, list) else ()
            global_ids = tuple(unit.segment.event_start + value - 1 for value in local_ids)
            spans = tuple(
                parsed.events[event_id - 1].span
                for event_id in global_ids
                if 1 <= event_id <= len(parsed.events)
            )
            if len(spans) != len(global_ids):
                global_ids = ()
                spans = ()
            produced.append(_finding_payload(code, event_ids=global_ids, spans=spans))
        return tuple(produced[:32])

    def _record_failure(
        self,
        stage: Stage,
        code: str,
        findings: tuple[dict[str, object], ...],
    ) -> None:
        _LOGGER.warning(
            "story plan failure recorded",
            extra={
                "event": "story_plan_failure_recorded",
                "run_id": str(self._binding.run_id),
                "stage": stage,
                "error_code": code,
                "finding_count": len(findings),
                "findings_truncated": len(findings) > 32,
            },
        )
        self._store.record_failure(
            StoryPlanFailure(
                run_id=self._binding.run_id,
                failed_stage=stage,
                error_code=code,
                findings=findings[:32],
                findings_truncated=len(findings) > 32,
            )
        )

    def _verify_parse(self, payload: bytes, parsed: object) -> None:
        from nemu_graph.services.script_markdown import ParsedChapter

        assert isinstance(parsed, ParsedChapter)
        try:
            metadata = json.loads(payload)
        except ValueError:
            raise StorageError("story plan parse metadata is corrupt") from None
        if not isinstance(metadata, dict):
            raise StorageError("story plan parse metadata is corrupt")
        if (
            metadata.get("source_sha256") != parsed.source_sha256
            or metadata.get("source_length") != parsed.source_length
        ):
            raise StorageError("story plan parse metadata does not match the source")
        events = metadata.get("events")
        if not isinstance(events, list) or len(events) != len(parsed.events):
            raise StorageError("story plan parse metadata does not match the source")
        for expected, event in zip(events, parsed.events, strict=True):
            if not isinstance(expected, dict):
                raise StorageError("story plan parse metadata is corrupt")
            if (
                expected.get("event_id") != event.event_id
                or expected.get("kind") != event.kind
                or expected.get("sha256") != event.sha256
                or expected.get("span") != event.span.model_dump(mode="json")
            ):
                raise StorageError("story plan parse metadata does not match the source")

    def _parse_metadata(self, parsed: object, segments: tuple[object, ...]) -> dict[str, object]:
        from nemu_graph.services.script_markdown import ParsedChapter

        assert isinstance(parsed, ParsedChapter)
        return {
            "version": 1,
            "source_sha256": parsed.source_sha256,
            "source_length": parsed.source_length,
            "events": [
                {
                    "event_id": event.event_id,
                    "kind": event.kind,
                    "span": _span_payload(event.span),
                    "sha256": event.sha256,
                }
                for event in parsed.events
            ],
            "scenes": [
                {
                    "event_start": segment.event_start,  # type: ignore[attr-defined]
                    "event_end": segment.event_end,  # type: ignore[attr-defined]
                    "heading": segment.heading,  # type: ignore[attr-defined]
                    "origin": segment.origin,  # type: ignore[attr-defined]
                }
                for segment in segments
            ],
        }


class _StoryPlanParseProducer(_StoryPlanProducerBase):
    """Run deterministic scanning plus any eligible segmentation unit."""

    def __call__(
        self,
        context: StageContext,
        inputs: tuple[Mapping[str, object], ...],
    ) -> Mapping[str, object]:
        del inputs
        self._replay_failure()
        raw = self._source()
        options = self._options()
        try:
            parsed = parse_chapter_markdown(raw.data, options)
        except ScriptMarkdownError as error:
            _LOGGER.warning(
                "story plan parse failed",
                extra={
                    "event": "story_plan_parse_failed",
                    "run_id": str(context.request.run_id),
                    "stage": "script_parse",
                    "error_code": error.finding_code,
                },
            )
            self._record_failure(
                "script_parse", error.finding_code, (_finding_payload(error.finding_code),)
            )
            raise InvalidDataError("script markdown is invalid") from None

        segments = list(parsed.segments)
        eligible = next((item for item in segments if not item.deterministic), None)
        if eligible is not None:
            try:
                unit = build_segmentation_unit(
                    parsed,
                    eligible,
                    ordinal=1,
                    input_ceiling=self._input_ceiling,
                )
            except GenerationInputError:
                self._record_failure(
                    "script_parse",
                    "generation_input_too_large",
                    (_finding_payload("source_limit"),),
                )
                raise
            if unit is not None:
                decision = cast(
                    SegmentationDecisionV1,
                    self._run_unit(unit, context, "script_parse", parsed),
                )
                replacement = segment_parsed_chapter(parsed, eligible, decision)
                position = segments.index(eligible)
                segments[position : position + 1] = replacement

        _LOGGER.debug(
            "story plan parsed",
            extra={
                "event": "story_plan_parsed",
                "run_id": str(context.request.run_id),
                "stage": "script_parse",
                "event_count": len(parsed.events),
                "scene_count": len(segments),
            },
        )
        metadata = self._parse_metadata(parsed, tuple(segments))
        payload = canonical_json_bytes(metadata)
        record = StoryPlanParseRecord(
            run_id=context.request.run_id,
            effect_key=context.effect_key,
            metadata_version=1,
            digest=hashlib.sha256(payload).hexdigest(),
            payload=payload,
        )
        self._store.put_parse(record)
        return _story_marker(
            context,
            kind="story_plan_parse_v1",
            extra={
                "parse": {
                    "effect_key": record.effect_key,
                    "metadata_version": record.metadata_version,
                    "digest": record.digest,
                    "source_sha256": parsed.source_sha256,
                    "event_count": len(parsed.events),
                    "scene_count": len(segments),
                }
            },
        )


class _StoryPlanNarrativeProducer(_StoryPlanProducerBase):
    """Recover or generate scene decisions, assemble, and publish one plan."""

    def __call__(
        self,
        context: StageContext,
        inputs: tuple[Mapping[str, object], ...],
    ) -> Mapping[str, object]:
        reference = self._store.get_for_run(context.request.run_id)
        failure = self._store.get_failure(context.request.run_id)
        if reference is not None and failure is not None:
            raise StorageError("story plan run has both a plan and a terminal failure")
        if failure is not None:
            self._replay_failure()
        if reference is not None:
            plan = self._store.get_by_id(reference.plan_id)
            if (
                plan.project_id != context.request.project_id
                or plan.chapter_id != context.request.chapter_id
                or plan.base_revision_id != context.request.revision_id
                or reference.revision_id != context.request.revision_id
                or reference.schema_version != plan.schema_version
            ):
                raise StorageError("story plan association does not match the run")
            _LOGGER.debug(
                "story plan publication replayed",
                extra={
                    "event": "story_plan_publication_replayed",
                    "run_id": str(context.request.run_id),
                    "stage": "narrative_plan",
                    "page_count": len(plan.pages),
                    "beat_count": len(plan.beats),
                },
            )
            return _story_marker(
                context,
                kind="story_plan_v1",
                extra={
                    "plan": {
                        "plan_id": reference.plan_id,
                        "schema_version": reference.schema_version,
                        "revision_id": str(reference.revision_id),
                        "page_count": len(plan.pages),
                        "beat_count": len(plan.beats),
                    }
                },
            )
        if not inputs:
            raise InvalidDataError("story plan parse metadata is missing")
        parse_marker = inputs[-1]
        if parse_marker.get("kind") != "story_plan_parse_v1":
            raise InvalidDataError("story plan parse marker is missing")
        parse_info = parse_marker.get("parse")
        if not isinstance(parse_info, Mapping):
            raise InvalidDataError("story plan parse marker is invalid")
        record = self._store.get_parse(context.request.run_id)
        if record is None:
            raise StorageError("story plan parse metadata is missing")
        if (
            record.effect_key != parse_info.get("effect_key")
            or record.digest != parse_info.get("digest")
            or record.metadata_version != parse_info.get("metadata_version")
        ):
            raise StorageError("story plan parse metadata does not match its receipt")

        raw = self._source()
        options = self._options()
        try:
            parsed = parse_chapter_markdown(raw.data, options)
        except ScriptMarkdownError as error:
            _LOGGER.warning(
                "story plan parse failed",
                extra={
                    "event": "story_plan_parse_failed",
                    "run_id": str(context.request.run_id),
                    "stage": "narrative_plan",
                    "error_code": error.finding_code,
                },
            )
            self._record_failure(
                "narrative_plan", error.finding_code, (_finding_payload(error.finding_code),)
            )
            raise InvalidDataError("script markdown is invalid") from None
        self._verify_parse(record.payload, parsed)

        segments = list(parsed.segments)
        eligible = next((item for item in segments if not item.deterministic), None)
        if eligible is not None:
            try:
                unit = build_segmentation_unit(
                    parsed,
                    eligible,
                    ordinal=1,
                    input_ceiling=self._input_ceiling,
                )
            except GenerationInputError:
                self._record_failure(
                    "script_parse",
                    "generation_input_too_large",
                    (_finding_payload("source_limit"),),
                )
                raise
            if unit is not None:
                recovered = self._recover_unit(unit, context, "script_parse")
                decision = (
                    recovered
                    if recovered is not None
                    else self._run_unit(unit, context, "script_parse", parsed)
                )
                replacement = segment_parsed_chapter(
                    parsed, eligible, cast(SegmentationDecisionV1, decision)
                )
                position = segments.index(eligible)
                segments[position : position + 1] = replacement

        revision = self._reader.load_project_revision(context.request.revision_id)
        chapter = next(
            (item for item in revision.project.chapters if item.id == context.chapter_id),
            None,
        )
        if chapter is None:
            raise InvalidDataError("chapter is not part of the pinned revision")

        decisions: list[SceneDecisionResult] = []
        for ordinal, segment in enumerate(segments, start=1):
            try:
                scene_unit = build_scene_unit(
                    revision,
                    chapter,
                    parsed,
                    segment,
                    ordinal=ordinal,
                    input_ceiling=self._input_ceiling,
                )
            except GenerationInputError:
                self._record_failure(
                    "narrative_plan",
                    "generation_input_too_large",
                    (_finding_payload("source_limit"),),
                )
                raise
            recovered = self._recover_unit(scene_unit, context, "narrative_plan")
            decision = (
                recovered
                if recovered is not None
                else self._run_unit(scene_unit, context, "narrative_plan", parsed)
            )
            decisions.append(SceneDecisionResult(segment, cast(SceneDecisionV1, decision)))

        from nemu_graph.services.story_planning import style_facts

        try:
            plan = assemble_story_plan(
                parsed,
                project_id=context.request.project_id,
                chapter_id=context.request.chapter_id,
                base_revision_id=context.request.revision_id,
                options=options,
                segments=tuple(segments),
                decisions=tuple(decisions),
                style_facts=style_facts(revision),
            )
            verify_plan_against_source(plan, raw.data)
            verify_plan_against_projection(plan, revision, raw.data)
        except ValueError:
            self._record_failure("narrative_plan", "storage_error", ())
            raise StorageError("story plan assembly does not match the source") from None
        reference = self._store.publish(context.request.run_id, context.effect_key, plan)
        _LOGGER.debug(
            "story plan published",
            extra={
                "event": "story_plan_published",
                "run_id": str(context.request.run_id),
                "stage": "narrative_plan",
                "page_count": len(plan.pages),
                "beat_count": len(plan.beats),
            },
        )
        return _story_marker(
            context,
            kind="story_plan_v1",
            extra={
                "plan": {
                    "plan_id": reference.plan_id,
                    "schema_version": reference.schema_version,
                    "revision_id": str(reference.revision_id),
                    "page_count": len(plan.pages),
                    "beat_count": len(plan.beats),
                }
            },
        )


class _ContinuityProducer:
    """Reduce authored evidence over one already-published StoryPlan."""

    def __init__(
        self,
        reader: SQLiteProjectStore,
        store: ContinuityStore,
        plan_store: StoryPlanStore,
        source_loader: Callable[[], ContinuitySource | None],
        *,
        expected_plan_id: str,
        expected_input_sha256: str,
    ) -> None:
        self._reader = reader
        self._store = store
        self._plan_store = plan_store
        self._source_loader = source_loader
        self._expected_plan_id = expected_plan_id
        self._expected_input_sha256 = expected_input_sha256

    def __call__(
        self,
        context: StageContext,
        inputs: tuple[Mapping[str, object], ...],
    ) -> Mapping[str, object]:
        del inputs
        existing = self._store.get_for_run(context.request.run_id)
        if existing is not None:
            _LOGGER.debug(
                "continuity publication replayed",
                extra={
                    "event": "continuity_replayed",
                    "run_id": str(context.request.run_id),
                    "stage": "continuity",
                    "artifact_id": existing.continuity_id,
                },
            )
            return _story_marker(
                context,
                kind="visual_continuity_v1",
                extra={
                    "continuity_id": existing.continuity_id,
                    "continuity_schema_version": existing.schema_version,
                },
            )
        source = self._source_loader()
        if source is None:
            raise WorkflowConflictError("continuity input is required to resume")
        if source.sha256 != self._expected_input_sha256:
            raise WorkflowConflictError("continuity input does not match the run")
        try:
            document = decode_continuity_input(source.data)
        except ValueError:
            raise InvalidDataError("continuity input is invalid") from None
        reference = self._plan_store.get_for_run(context.request.continuity.story_plan_run_id)  # type: ignore[union-attr]
        if reference is None or reference.plan_id != self._expected_plan_id:
            raise StorageError("continuity story plan is missing")
        plan = self._plan_store.get_by_id(reference.plan_id)
        if (
            plan.project_id != context.request.project_id
            or plan.chapter_id != context.chapter_id
            or plan.base_revision_id != context.request.revision_id
        ):
            raise InvalidDataError("continuity story plan does not match the run")
        revision = self._reader.load_project_revision(context.request.revision_id)
        bound = bind_continuity_inputs(
            plan,
            reference.plan_id,
            revision,
            document,
            source.sha256,
        )
        artifact = enrich_snapshot_pins(evaluate_continuity(bound), revision.assets)
        published = self._store.publish(
            context.request.run_id,
            context.effect_key,
            artifact,
        )
        _LOGGER.info(
            "continuity completed",
            extra={
                "event": "continuity_completed",
                "run_id": str(context.request.run_id),
                "stage": "continuity",
                "status": "completed",
            },
        )
        return _story_marker(
            context,
            kind="visual_continuity_v1",
            extra={
                "continuity_id": published.continuity_id,
                "continuity_schema_version": published.schema_version,
            },
        )


def _direction_input_digest(inputs: DirectionRunInputsV1) -> str:
    return hashlib.sha256(canonical_json_bytes(inputs.model_dump(mode="json"))).hexdigest()


class _PanelDirectionProducer:
    """Generate every selected page, or redirect exactly one inherited page."""

    def __init__(
        self,
        reader: SQLiteProjectStore,
        gateway: StructuredGenerationGateway,
        store: PanelDirectionStore,
        binding: GenerationBinding,
        *,
        input_ceiling: int,
        cancellation: CancellationToken | None,
    ) -> None:
        self._reader = reader
        self._gateway = gateway
        self._store = store
        self._binding = binding
        self._input_ceiling = input_ceiling
        self._cancellation = cancellation or CancellationToken()

    def __call__(
        self,
        context: StageContext,
        inputs: tuple[Mapping[str, object], ...],
    ) -> Mapping[str, object]:
        del inputs
        request = context.request
        selectors = request.direction
        if selectors is None:
            raise InvalidDataError("direction inputs are missing")
        existing = self._store.get_for_run(request.run_id)
        if existing is not None:
            return self._marker(context, existing.direction_id)
        parent = (
            None
            if selectors.parent_direction_id is None
            else self._store.get_by_id(selectors.parent_direction_id)
        )
        note = self._store.get_redirect_note(request.run_id)
        seeds = tuple(
            self._store.get_seed(request.run_id, item.page_number)
            for item in selectors.seed_digests
        )
        # Preflight every selected page before the first paid dispatch.
        for seed in seeds:
            if parent is not None and selectors.redirected_page_number != seed.page_number:
                continue
            preflight_prior = (
                None if parent is None else creative_decision(parent.page(seed.page_number), seed)
            )
            build_direction_stage_input(
                seed,
                self._gateway.policy,
                redirect_note=None if parent is None else note,
                prior_page=preflight_prior,
            )
        pages: list[object] = []
        for seed in seeds:
            if parent is not None and selectors.redirected_page_number != seed.page_number:
                pages.append(parent.page(seed.page_number))
                continue
            prior_page = None
            if parent is not None:
                prior_page = creative_decision(parent.page(seed.page_number), seed)
            stage_input = build_direction_stage_input(
                seed,
                self._gateway.policy,
                redirect_note=None if parent is None else note,
                prior_page=prior_page,
            )
            seed_sha = seed_digest(seed)
            unit = GenerationUnit(
                kind="direction_page",
                ordinal=seed.page_number,
                slot=seed.page_number,
                input_digest=stage_input.digest,
                source_digest=seed_sha,
                spec_digest=PANEL_DIRECTION_SPEC.schema_digest(),
                effect_key=stage_input.digest,
                input_digests=(seed_sha, stage_input.digest),
            )
            effect_key = compute_direction_unit_effect_key(request, self._binding, unit)
            generation = GenerationContext(
                request=request,
                stage="direction",
                spec=PANEL_DIRECTION_SPEC,
                effect_key=effect_key,
                storyboard_sha256=context.storyboard_sha256,
                upstream=context.upstream_refs,
                binding=self._binding,
                policy=self._gateway.policy,
                stage_input=stage_input,
                unit=replace(unit, effect_key=effect_key),
            )
            recovered = self._gateway.recover(generation)
            if recovered is None:
                if self._binding.policy_fingerprint != self._gateway.policy.fingerprint():
                    raise WorkflowConflictError("direction generation settings changed")
                _LOGGER.debug(
                    "direction page dispatched",
                    extra={
                        "event": "direction_unit_dispatched",
                        "run_id": str(request.run_id),
                        "stage": "direction",
                        "slot": seed.page_number,
                    },
                )
                outcome = self._gateway.generate(
                    generation,
                    ExecutionControl(cancellation=self._cancellation),
                )
                decision = outcome.output
                if outcome.disposition == "recovered":
                    _LOGGER.debug(
                        "direction unit recovered",
                        extra={
                            "event": "direction_unit_recovered",
                            "run_id": str(request.run_id),
                            "stage": "direction",
                            "slot": seed.page_number,
                        },
                    )
            else:
                decision = recovered.output
                _LOGGER.debug(
                    "direction unit recovered",
                    extra={
                        "event": "direction_unit_recovered",
                        "run_id": str(request.run_id),
                        "stage": "direction",
                        "slot": seed.page_number,
                    },
                )
            page = materialize_direction_page(seed, decision)  # type: ignore[arg-type]
            _LOGGER.debug(
                "direction page validated",
                extra={
                    "event": "direction_page_validated",
                    "run_id": str(request.run_id),
                    "stage": "direction",
                    "status": "validated",
                    "slot": seed.page_number,
                },
            )
            pages.append(page)
        if not all(hasattr(page, "page_number") for page in pages):
            raise StorageError("direction pages are invalid")
        manifest, direction_id, _ = build_manifest(
            project_id=request.project_id,
            chapter_id=request.chapter_id,
            base_revision_id=request.revision_id,
            visual_revision_id=selectors.visual_revision_id,
            story_plan_id=selectors.story_plan_id,
            continuity_id=selectors.continuity_id,
            pages=make_page_refs(seeds, tuple(pages)),  # type: ignore[arg-type]
            parent_direction_id=selectors.parent_direction_id,
            redirected_page_number=selectors.redirected_page_number,
        )
        published = self._store.publish(
            request.run_id,
            context.effect_key,
            manifest,
            tuple(pages),  # type: ignore[arg-type]
        )
        _LOGGER.info(
            "direction published",
            extra={
                "event": "direction_published",
                "run_id": str(request.run_id),
                "stage": "direction",
                "status": "completed",
                "artifact_id": published.direction_id,
            },
        )
        return self._marker(context, published.direction_id)

    def _marker(self, context: StageContext, direction_id: str) -> dict[str, object]:
        return _story_marker(
            context,
            kind="panel_direction_v1",
            extra={
                "direction_id": direction_id,
                "direction_schema_version": 1,
            },
        )


def policy_from_settings(settings: Settings, *, backend: str) -> GenerationPolicy:
    endpoint = ""
    if backend == "deepseek":
        endpoint = hashlib.sha256(settings.deepseek_base_url.encode("utf-8")).hexdigest()
    return GenerationPolicy(
        backend=backend,
        model=settings.deepseek_model,
        input_token_ceiling=settings.generation_input_token_ceiling,
        output_token_ceiling=settings.generation_output_token_ceiling,
        stage_output_token_ceilings=tuple(
            sorted(settings.generation_stage_output_token_ceilings.items())
        ),
        thinking_mode=settings.deepseek_thinking_mode,
        stage_timeout_seconds=settings.generation_stage_timeout_seconds,
        request_limit_per_minute=settings.generation_request_limit_per_minute,
        token_limit_per_minute=settings.generation_token_limit_per_minute,
        repair_credits=settings.generation_repair_credits,
        throttle_credits=settings.generation_throttle_credits,
        input_price_usd_per_million=settings.generation_input_price_usd_per_million,
        output_price_usd_per_million=settings.generation_output_price_usd_per_million,
        endpoint_fingerprint=endpoint,
    )


def read_story_plan(
    project_root: Path,
    *,
    run_id: UUID | None = None,
    plan_id: str | None = None,
) -> StoryPlanResult:
    """Read a published StoryPlan without a provider, saver, or gate."""

    repository = WorkflowRuntimeRepository(project_root)
    with repository.open_story_plan_read() as store:
        if plan_id is not None:
            plan = store.get_by_id(plan_id)
            return StoryPlanResult(
                plan_id=plan_id,
                revision_id=plan.base_revision_id,
                plan=plan,
            )
        if run_id is None:
            raise InvalidDataError("a run or plan identifier is required")
        request = store.get_run_request(run_id)
        if request is None:
            raise NotFoundError("workflow run not found")
        if request.generation_mode != "story-plan":
            raise InvalidDataError("workflow run is not a story planning run")
        reference = store.get_for_run(run_id)
        if reference is not None:
            plan = store.get_by_id(reference.plan_id)
            return StoryPlanResult(
                plan_id=reference.plan_id,
                revision_id=reference.revision_id,
                plan=plan,
            )
        failure = store.get_failure(run_id)
        if failure is not None:
            raise StoryPlanFailedError(failure.error_code, failure.findings)
        raise StoryPlanNotReadyError()


def read_continuity(
    project_root: Path,
    *,
    run_id: UUID,
) -> ContinuityResult:
    """Read a published continuity artifact without a provider or saver."""

    repository = WorkflowRuntimeRepository(project_root)
    with repository.open_continuity_read() as store:
        request = store.get_run_request(run_id)
        if request.generation_mode != "visual-continuity":
            raise NotFoundError("workflow run not found")
        published = store.get_for_run(run_id)
        if published is None:
            raise ContinuityNotReadyError()
        return ContinuityResult(
            continuity_id=published.continuity_id,
            artifact=published.artifact,
        )


def read_direction(
    project_root: Path,
    *,
    run_id: UUID | None = None,
    direction_id: str | None = None,
    page: int | None = None,
) -> DirectionResult:
    """Read one verified direction manifest or page without a provider or saver."""

    if (run_id is None) == (direction_id is None):
        raise InvalidDataError("exactly one run or direction identifier is required")
    if page is not None and (type(page) is not int or page < 1):
        raise InvalidDataError("direction page is invalid")
    repository = WorkflowRuntimeRepository(project_root)
    with repository.open_direction_read() as store:
        published = (
            store.get_for_run(run_id) if run_id is not None else store.get_by_id(direction_id or "")
        )
        if published is None:
            raise DirectionNotReadyError()
        if page is None:
            return DirectionResult(
                direction_id=published.direction_id,
                manifest=published.manifest,
            )
        selected = published.page(page)
        payload = encode_page_direction(selected)
        return DirectionResult(
            direction_id=published.direction_id,
            manifest=published.manifest,
            page=selected,
            page_sha256=page_direction_digest(payload),
        )


def read_panel_direction(
    project_root: Path,
    *,
    run_id: UUID | None = None,
    direction_id: str | None = None,
    page: int | None = None,
) -> DirectionResult:
    """Documented page-direction read entry point."""

    return read_direction(
        project_root,
        run_id=run_id,
        direction_id=direction_id,
        page=page,
    )


def _valid_sha(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def load_structural_inputs(
    project_root: Path,
    *,
    direction_id: str,
    preset: StructuralPreset,
) -> StructuralChapterInputV1:
    """Read and project one completed direction without a provider or gate."""

    if not _valid_sha(direction_id):
        raise InvalidDataError("direction identifier is invalid")
    if preset not in ("manga", "compact"):
        raise InvalidDataError("structural preset is invalid")
    workspace = Workspace(project_root)
    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open_direction_read() as store:
        published = store.get_by_id(direction_id)
        manifest = published.manifest
        seeds = tuple(
            store.get_seed(
                published.run_id,
                ref.page_number,
                expected_sha256=ref.seed_sha256,
            )
            for ref in manifest.pages
        )
    try:
        with repository.open_story_plan_read() as plans:
            plan = plans.get_by_id(manifest.story_plan_id)
    except NotFoundError:
        raise StorageError("structural input provenance is inconsistent") from None
    try:
        revision = _load_revision(workspace.root, manifest.base_revision_id)
    except NotFoundError:
        raise StorageError("structural input provenance is inconsistent") from None
    if (
        revision.project.id != manifest.project_id
        or revision.manifest.revision_id != manifest.base_revision_id
        or not any(chapter.id == manifest.chapter_id for chapter in revision.project.chapters)
    ):
        raise StorageError("structural input provenance is inconsistent")
    try:
        chapter = project_structural_inputs(
            manifest=manifest,
            pages=published.pages,
            seeds=seeds,
            plan=plan,
            preset=preset,
        )
    except ValueError:
        raise StorageError("structural input provenance is inconsistent") from None
    _LOGGER.debug(
        "structural input verified",
        extra={
            "event": "structural_input_verified",
            "command": "structural-nemu",
            "project_id": str(manifest.project_id),
            "revision_id": str(manifest.base_revision_id),
            "artifact_id": published.direction_id,
        },
    )
    return chapter


def _failed_page_projection(page_number: int, result: StructuralPageResultV1) -> dict[str, object]:
    return {
        "page_number": page_number,
        "findings": [item.model_dump(mode="json") for item in result.findings],
        "omitted_count": result.omitted_count,
    }


def export_structural_nemu(
    project_root: Path,
    *,
    direction_id: str,
    preset: StructuralPreset,
) -> StructuralExportResult:
    """Publish one verified chapter export, reusing unchanged page members."""

    chapter = load_structural_inputs(
        project_root,
        direction_id=direction_id,
        preset=preset,
    )
    store = StructuralExportRepository(Workspace(project_root))
    failures: list[dict[str, object]] = []
    pending: dict[int, tuple[StructuralPageLayoutV1, bytes]] = {}
    blobs: dict[int, StructuralPageBlobRefV1 | CachedStructuralPageV1] = {}
    for page in chapter.pages:
        input_sha = page_input_fingerprint(page)
        cached = store.lookup_page(input_sha)
        if cached is not None:
            findings = validate_layout(page, cached.layout)
            if findings:
                raise StorageError("structural page cache layout is invalid")
            blobs[page.page_number] = cached
            _LOGGER.debug(
                "structural page cache hit",
                extra={
                    "event": "structural_page_cache",
                    "entity_id": str(page.page_id),
                    "disposition": "hit",
                },
            )
            continue
        result = layout_page(page)
        if not result.ok or result.layout is None:
            failures.append(_failed_page_projection(page.page_number, result))
            continue
        layout = result.layout
        fallback = any(item.code == "fallback_template_used" for item in result.findings)
        if fallback:
            _LOGGER.warning(
                "structural safe fallback selected",
                extra={
                    "event": "structural_template_selected",
                    "entity_id": str(page.page_id),
                    "variant": layout.template_id,
                    "disposition": "fallback",
                    "status": "advisory",
                },
            )
        else:
            _LOGGER.debug(
                "structural template selected",
                extra={
                    "event": "structural_template_selected",
                    "entity_id": str(page.page_id),
                    "variant": layout.template_id,
                    "disposition": "ranked",
                },
            )
        svg_bytes = render_structural_svg(page, layout)
        pending[page.page_number] = (layout, svg_bytes)
    if failures:
        _LOGGER.error(
            "structural layout failed",
            extra={
                "event": "structural_nemu_failed",
                "command": "structural-nemu",
                "error_code": "invalid_data",
            },
        )
        raise StructuralLayoutInvalidError(tuple(failures))

    page_refs: list[StructuralPageRefV1] = []
    source_by_page = {item.page_number: item for item in chapter.source_pages}
    for page in chapter.pages:
        source = source_by_page[page.page_number]
        input_sha = page_input_fingerprint(page)
        if page.page_number in pending:
            layout, svg_bytes = pending[page.page_number]
            published_blob = store.publish_page(
                layout,
                input_sha256=input_sha,
                svg_bytes=svg_bytes,
            )
            _LOGGER.debug(
                "structural page cache miss",
                extra={
                    "event": "structural_page_cache",
                    "entity_id": str(page.page_id),
                    "disposition": "miss",
                },
            )
            _LOGGER.debug(
                "structural SVG rendered",
                extra={
                    "event": "structural_svg_rendered",
                    "entity_id": str(page.page_id),
                    "version": 1,
                },
            )
        else:
            cached_blob = blobs.get(page.page_number)
            if cached_blob is None:
                raise StorageError("structural page publication is incomplete")
            published_blob = StructuralPageBlobRefV1(
                input_sha256=cached_blob.input_sha256,
                layout_sha256=cached_blob.layout_sha256,
                svg_sha256=cached_blob.svg_sha256,
            )
        page_refs.append(
            StructuralPageRefV1(
                page_number=page.page_number,
                page_id=page.page_id,
                source_page_sha256=source.source_page_sha256,
                source_seed_sha256=source.source_seed_sha256,
                input_sha256=published_blob.input_sha256,
                layout_sha256=published_blob.layout_sha256,
                svg_sha256=published_blob.svg_sha256,
            )
        )

    geometry = preset_geometry(preset)
    draft = StructuralManifestV1(
        project_id=chapter.project_id,
        chapter_id=chapter.chapter_id,
        base_revision_id=chapter.base_revision_id,
        direction_id=chapter.direction_id,
        story_plan_id=chapter.story_plan_id,
        preset=preset,
        geometry=geometry,
        input_sha256="0" * 64,
        pages=tuple(page_refs),
    )
    manifest = StructuralManifestV1(
        project_id=chapter.project_id,
        chapter_id=chapter.chapter_id,
        base_revision_id=chapter.base_revision_id,
        direction_id=chapter.direction_id,
        story_plan_id=chapter.story_plan_id,
        preset=preset,
        geometry=geometry,
        input_sha256=chapter_input_fingerprint(draft),
        pages=tuple(page_refs),
    )
    manifest_id = store.publish_manifest(manifest)
    _LOGGER.info(
        "structural manifest published",
        extra={
            "event": "structural_manifest_published",
            "artifact_id": manifest_id,
            "project_id": str(manifest.project_id),
        },
    )
    return StructuralExportResult(
        manifest_id=manifest_id,
        manifest_path=f"pages/exported/structural-nemu/manifests/{manifest_id}.json",
        manifest=manifest,
    )


def build_continuity_run_inputs(
    project_root: Path,
    *,
    story_plan_run_id: UUID,
    continuity_input_path: str,
    project_id: UUID | None = None,
    chapter_id: UUID | None = None,
    revision_id: UUID | None = None,
) -> ContinuityRunInputs:
    """Resolve the exact pins required to register a continuity run."""

    workspace = Workspace(project_root)
    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open_story_plan_read() as store:
        reference = store.get_for_run(story_plan_run_id)
        if reference is None:
            raise ContinuityNotReadyError()
        plan = store.get_by_id(reference.plan_id)
    source = load_continuity_source(workspace, continuity_input_path)
    try:
        document = decode_continuity_input(source.data)
    except ValueError:
        raise InvalidDataError("continuity input is invalid") from None
    if document.story_plan_id != reference.plan_id:
        raise InvalidDataError("continuity evidence names another story plan")
    if plan.base_revision_id != reference.revision_id:
        raise StorageError("continuity story plan provenance is inconsistent")
    if project_id is not None and plan.project_id != project_id:
        raise InvalidDataError("continuity story plan belongs to another project")
    if chapter_id is not None and plan.chapter_id != chapter_id:
        raise InvalidDataError("continuity story plan belongs to another chapter")
    if revision_id is not None and plan.base_revision_id != revision_id:
        raise InvalidDataError("continuity story plan belongs to another revision")
    reader = SQLiteProjectStore.open_existing(
        workspace,
        FilesystemArtifactStore(workspace),
    )
    revision = reader.load_project_revision(reference.revision_id)
    return ContinuityRunInputs(
        story_plan_run_id=story_plan_run_id,
        story_plan_id=reference.plan_id,
        input_sha256=source.sha256,
        storyboard_sha256=revision.manifest.storyboard_sha256,
        catalog_sha256=catalog_digest(revision.assets),
    )


@dataclass(frozen=True, slots=True)
class DirectionStartOptions:
    run_id: UUID
    continuity_run_id: UUID
    script_input: str
    continuity_input: str
    visual_revision_id: UUID | None = None
    retry_budget: int = 1


@dataclass(frozen=True, slots=True)
class DirectionRedirectOptions:
    run_id: UUID
    parent_direction_id: str
    page: int
    note: str
    retry_budget: int = 1


def _load_revision(root: Path, revision_id: UUID) -> ProjectRevision:
    workspace = Workspace(root)
    reader = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
    return reader.load_project_revision(revision_id)


def _redirect_input_digest(parent_direction_id: str, page: int, note: str) -> str:
    return hashlib.sha256(
        canonical_json_bytes(
            {
                "parent_direction_id": parent_direction_id,
                "page": page,
                "note": note,
            }
        )
    ).hexdigest()


def _replay_registered_start(
    workspace: Workspace,
    options: DirectionStartOptions,
    service: WorkflowRunService,
    existing: StartWorkflow,
    *,
    cancellation: CancellationToken | None,
) -> WorkflowStatus | None:
    """Replay a pinned direction start without rebuilding seeds or policy."""

    selectors = existing.direction
    if existing.generation_mode != "panel-direction" or selectors is None:
        raise WorkflowConflictError("workflow run inputs conflict")
    if selectors.continuity_run_id is None:
        return None
    if selectors.continuity_run_id != options.continuity_run_id:
        raise WorkflowConflictError("workflow run inputs conflict")
    continuity = read_continuity(workspace.root, run_id=options.continuity_run_id)
    if continuity.continuity_id != selectors.continuity_id:
        raise WorkflowConflictError("workflow run inputs conflict")
    if (
        options.visual_revision_id is not None
        and options.visual_revision_id != selectors.visual_revision_id
    ):
        raise WorkflowConflictError("workflow run inputs conflict")
    plan_source = load_markdown_source(workspace, options.script_input)
    if hashlib.sha256(plan_source.data).hexdigest() != selectors.script_sha256:
        raise WorkflowConflictError("workflow run inputs conflict")
    continuity_source = load_continuity_source(workspace, options.continuity_input)
    if hashlib.sha256(continuity_source.data).hexdigest() != selectors.continuity_input_sha256:
        raise WorkflowConflictError("workflow run inputs conflict")
    request = StartWorkflow(
        run_id=existing.run_id,
        project_id=existing.project_id,
        chapter_id=existing.chapter_id,
        revision_id=existing.revision_id,
        retry_budget=existing.retry_budget,
        generation_mode="panel-direction",
        direction=selectors,
    )
    return service.start(request, cancellation=cancellation)


def start_panel_direction(
    root: Path,
    options: DirectionStartOptions,
    service: WorkflowRunService,
    *,
    cancellation: CancellationToken | None = None,
) -> WorkflowStatus:
    """Verify narrative, continuity, and visual evidence, then start direction."""

    workspace = Workspace(root)
    existing = service.registered_request(options.run_id)
    if existing is not None:
        replayed = _replay_registered_start(
            workspace, options, service, existing, cancellation=cancellation
        )
        if replayed is not None:
            return replayed
    continuity = read_continuity(workspace.root, run_id=options.continuity_run_id)
    artifact = continuity.artifact
    plan_result = read_story_plan(workspace.root, plan_id=artifact.story_plan_id)
    plan = plan_result.plan
    plan_source = load_markdown_source(workspace, options.script_input)
    continuity_source = load_continuity_source(workspace, options.continuity_input)
    try:
        document = decode_continuity_input(continuity_source.data)
    except ValueError:
        raise InvalidDataError("continuity input is invalid") from None
    base_revision = _load_revision(workspace.root, artifact.base_revision_id)
    visual_id = options.visual_revision_id or artifact.base_revision_id
    visual_revision = _load_revision(workspace.root, visual_id)
    bundle = build_direction_seed(
        plan,
        artifact.story_plan_id,
        plan_source.data,
        artifact,
        continuity.continuity_id,
        document,
        continuity_source.data,
        base_revision,
        visual_revision,
        lambda base, child: verify_concept_ancestry(workspace, base, child),
    )
    selectors = DirectionRunInputsV1(
        story_plan_id=artifact.story_plan_id,
        continuity_id=continuity.continuity_id,
        visual_revision_id=visual_id,
        seed_digests=tuple(
            DirectionSeedRefV1(
                page_number=seed.page_number,
                seed_sha256=direction_seed_digest(encode_direction_seed(seed)),
            )
            for seed in bundle.pages
        ),
        continuity_run_id=options.continuity_run_id,
        script_sha256=hashlib.sha256(plan_source.data).hexdigest(),
        continuity_input_sha256=hashlib.sha256(continuity_source.data).hexdigest(),
    )
    request = StartWorkflow(
        run_id=options.run_id,
        project_id=artifact.project_id,
        chapter_id=artifact.chapter_id,
        revision_id=artifact.base_revision_id,
        retry_budget=options.retry_budget,
        generation_mode="panel-direction",
        direction=selectors,
    )
    registration = PanelDirectionRegistrationV1(seeds=bundle.pages)
    return service.start(
        request,
        direction_registration=registration,
        cancellation=cancellation,
    )


def redirect_panel_direction(
    root: Path,
    options: DirectionRedirectOptions,
    service: WorkflowRunService,
    *,
    cancellation: CancellationToken | None = None,
) -> WorkflowStatus:
    """Recompute exactly one page from a published parent direction."""

    if not options.note.strip() or len(options.note) > 512:
        raise InvalidDataError("direction redirect note is invalid")
    if type(options.page) is not int or options.page < 1:
        raise InvalidDataError("direction page is invalid")
    existing = service.registered_request(options.run_id)
    if existing is not None:
        selectors = existing.direction
        if existing.generation_mode != "panel-direction" or selectors is None:
            raise WorkflowConflictError("workflow run inputs conflict")
        expected_digest = _redirect_input_digest(
            options.parent_direction_id, options.page, options.note
        )
        if (
            selectors.parent_direction_id != options.parent_direction_id
            or selectors.redirected_page_number != options.page
            or selectors.redirect_input_digest != expected_digest
        ):
            raise WorkflowConflictError("workflow run inputs conflict")
        request = StartWorkflow(
            run_id=existing.run_id,
            project_id=existing.project_id,
            chapter_id=existing.chapter_id,
            revision_id=existing.revision_id,
            retry_budget=existing.retry_budget,
            generation_mode="panel-direction",
            direction=selectors,
        )
        return service.start(request, cancellation=cancellation)
    repository = WorkflowRuntimeRepository(root)
    with repository.open_direction_read() as store:
        parent = store.get_by_id(options.parent_direction_id)
        manifest = parent.manifest
        if options.page > len(manifest.pages):
            raise NotFoundError("direction page not found")
        parent_run = parent.run_id
        seeds = tuple(store.get_seed(parent_run, page.page_number) for page in manifest.pages)
    selected = seeds[options.page - 1]
    selected_digest = direction_seed_digest(encode_direction_seed(selected))
    redirect_digest = _redirect_input_digest(
        options.parent_direction_id, options.page, options.note
    )
    selectors = DirectionRunInputsV1(
        story_plan_id=manifest.story_plan_id,
        continuity_id=manifest.continuity_id,
        visual_revision_id=manifest.visual_revision_id,
        seed_digests=tuple(
            DirectionSeedRefV1(
                page_number=seed.page_number,
                seed_sha256=(
                    selected_digest
                    if seed.page_number == options.page
                    else direction_seed_digest(encode_direction_seed(seed))
                ),
            )
            for seed in seeds
        ),
        parent_direction_id=options.parent_direction_id,
        redirected_page_number=options.page,
        redirect_input_digest=redirect_digest,
    )
    request = StartWorkflow(
        run_id=options.run_id,
        project_id=manifest.project_id,
        chapter_id=manifest.chapter_id,
        revision_id=manifest.base_revision_id,
        retry_budget=options.retry_budget,
        generation_mode="panel-direction",
        direction=selectors,
    )
    registration = PanelDirectionRegistrationV1(seeds=seeds, redirect_note=options.note)
    status = service.start(
        request,
        direction_registration=registration,
        cancellation=cancellation,
    )
    _LOGGER.info(
        "direction page redirected",
        extra={
            "event": "direction_page_redirected",
            "run_id": str(options.run_id),
            "artifact_id": options.parent_direction_id,
            "status": status.status,
        },
    )
    return status


@dataclass(frozen=True, slots=True)
class ConceptStartOptions:
    run_id: UUID
    project_id: UUID
    chapter_id: UUID
    revision_id: UUID
    story_plan_id: str
    planner: ConceptPlanner
    media: ConceptMedia
    concept_input: str | None = None
    fixture_replies: str | None = None
    media_input: str | None = None
    retry_budget: int = 1
    expected_input_sha256: str | None = None
    expected_fixture_sha256: str | None = None
    expected_media_sha256: str | None = None


def _concept_readers(
    workspace: Workspace,
) -> tuple[FilesystemArtifactStore, SQLiteProjectStore]:
    blobs = FilesystemArtifactStore(workspace)
    return blobs, SQLiteProjectStore.open_existing(workspace, blobs)


def verify_concept_ancestry(
    workspace: Workspace, requesting_base: UUID, visual_revision: UUID
) -> bool:
    if requesting_base == visual_revision:
        return True
    repository = WorkflowRuntimeRepository(workspace.root)
    blobs, projects = _concept_readers(workspace)
    try:
        with repository.open_concept_read() as store:
            return ConceptReviewService(projects, store, blobs, blobs).verify_descendant(
                requesting_base, visual_revision
            )
    except NotFoundError:
        raise ConceptAncestryUnverifiedError() from None


def start_concept_workflow(
    root: Path,
    options: ConceptStartOptions,
    service: WorkflowRunService,
    *,
    cancellation: CancellationToken | None = None,
) -> WorkflowStatus:
    if (
        options.planner not in ("structured", "fixture")
        or options.media not in ("artist", "fixture")
        or (
            options.planner != "fixture"
            and (options.fixture_replies or options.expected_fixture_sha256)
        )
        or (options.media != "artist" and (options.media_input or options.expected_media_sha256))
    ):
        raise InvalidDataError("concept invocation flags do not match the selected modes")
    digests = (
        options.story_plan_id,
        options.expected_input_sha256,
        options.expected_fixture_sha256,
        options.expected_media_sha256,
    )
    try:
        for digest in digests:
            if digest is not None:
                TypeAdapter(Sha256).validate_python(digest, strict=True)
    except ValidationError:
        raise InvalidDataError("concept digest is invalid") from None
    previous = service.registered_request(options.run_id)
    if previous is not None:
        old = previous.concept
        if old is None or (
            previous.project_id,
            previous.chapter_id,
            previous.revision_id,
            previous.retry_budget,
            old.story_plan_id,
            old.planner,
            old.media,
        ) != (
            options.project_id,
            options.chapter_id,
            options.revision_id,
            options.retry_budget,
            options.story_plan_id,
            options.planner,
            options.media,
        ):
            raise WorkflowConflictError("concept invocation does not match the registered run")
        _check_concept_digests(options, old)
        return service.start(previous, cancellation=cancellation)
    if (
        options.concept_input is None
        or (options.planner == "fixture" and options.fixture_replies is None)
        or (options.media == "artist" and options.media_input is None)
    ):
        raise InvalidDataError("fresh concept invocation requires its selected input files")
    workspace = Workspace(root)
    repository = WorkflowRuntimeRepository(workspace.root)
    blobs, projects = _concept_readers(workspace)
    raw = load_concept_input(workspace, options.concept_input)
    fixture = None
    try:
        authored = decode_concept(raw, ConceptInputV1)
        if options.fixture_replies is not None:
            fixture = decode_concept(
                load_concept_input(workspace, options.fixture_replies), ConceptFixtureRepliesV1
            )
    except ValueError:
        raise InvalidDataError("concept input JSON is invalid") from None
    snapshot = None
    if options.media_input is not None:
        snapshot = snapshot_artist_media(
            load_concept_input(workspace, options.media_input),
            authored.sheet_kinds,
            read_sheet=blobs.read_artist_concept_sheet,
            blobs=blobs,
        )
    scope = ConceptBindingScope(
        options.project_id, options.chapter_id, options.revision_id, options.story_plan_id
    )
    with repository.open_story_plan_read() as plans:
        seed = bind_concept_input(
            raw,
            scope,
            plans,
            projects,
            verify_descendant=lambda base, child: verify_concept_ancestry(workspace, base, child),
            artist_rounds=() if snapshot is None else snapshot.rounds,
            fixture=fixture,
        )
    selectors = ConceptRunInputsV1(
        story_plan_id=seed.story_plan_id,
        story_plan_base=seed.story_plan_base,
        storyboard_sha256=seed.storyboard_sha256,
        track=seed.track,
        subject=seed.subject,
        sheet_kinds=seed.sheet_kinds,
        input_sha256=seed.input_sha256,
        planner=options.planner,
        media=options.media,
        fixture_replies_sha256=None if fixture is None else concept_digest(encode_concept(fixture)),
        artist_manifest_sha256=None if snapshot is None else snapshot.manifest_sha256,
        reference_fingerprints=seed.reference_fingerprints,
    )
    _check_concept_digests(options, selectors)
    registration = ConceptRegistrationV1(seed=seed, artist_media=snapshot)
    request = StartWorkflow(
        options.run_id,
        options.project_id,
        options.chapter_id,
        options.revision_id,
        retry_budget=options.retry_budget,
        generation_mode="visual-development",
        concept=selectors,
    )
    pins = concept_reference_package(seed)
    if pins.items:
        verify_concept_references(
            pins, projects.load_project_revision(request.revision_id).assets, blobs
        )
    return service.start(request, concept_registration=registration, cancellation=cancellation)


def _check_concept_digests(options: ConceptStartOptions, values: ConceptRunInputsV1) -> None:
    if any(
        expected is not None and expected != actual
        for expected, actual in (
            (options.expected_input_sha256, values.input_sha256),
            (options.expected_fixture_sha256, values.fixture_replies_sha256),
            (options.expected_media_sha256, values.artist_manifest_sha256),
        )
    ):
        raise WorkflowConflictError("concept input digests conflict with the selected run")


def read_concept_package(
    root: Path, run_id: UUID, round: int | None = None, *, visual_revision: UUID | None = None
) -> dict[str, object]:
    workspace = Workspace(root)
    repository = WorkflowRuntimeRepository(workspace.root)
    _, projects = _concept_readers(workspace)
    head = visual_revision or projects.head_revision_id()
    if head is None:
        raise NotFoundError("visual revision not found")
    revision = projects.load_project_revision(head)
    with repository.open_concept_read() as store:
        for selected in (round,) if round is not None else (2, 1, 0):
            published = store.get_round(run_id, selected, "candidates")
            if published is not None:
                break
        else:
            raise NotFoundError("concept candidates not found")
        if not isinstance(published.package, CandidatePackageV1):
            raise StorageError("concept candidates have the wrong package type")
        package = published.package
        decision = store.find_round_decision(run_id, selected)
        rejected = (
            decision.command.candidate
            if decision is not None
            and decision.result is not None
            and decision.rejection is not None
            else None
        )
        contents = package.model_dump(mode="json")
        for item, candidate in zip(contents["candidates"], package.candidates, strict=True):
            item["status"] = package.candidate_status(
                candidate,
                revision.assets,
                closed=decision is not None and decision.result is not None,
                rejected_candidate=rejected,
            )
        for asset in contents["assets"]:
            asset["blob"].pop("path", None)
        contents["package_id"] = published.package_id
        contents["visual_revision"] = str(head)
    try:
        prompt = open_workflow_service(workspace.root).status(run_id).concept_review
    except NemuError:
        prompt = None
    if prompt is not None and prompt.round == selected:
        contents["review"] = prompt.to_dict()
    return contents


def read_concept_media(root: Path, run_id: UUID, round: int, asset_id: UUID, version: int) -> bytes:
    workspace = Workspace(root)
    ref = VersionRef(id=asset_id, version=version)
    with WorkflowRuntimeRepository(workspace.root).open_concept_read() as store:
        published = store.get_round(run_id, round, "candidates")
        if published is None or not isinstance(published.package, CandidatePackageV1):
            raise NotFoundError("concept media package not found")
        package = published.package
        for asset in package.assets:
            if (asset.id, asset.version) == (ref.id, ref.version):
                data = FilesystemArtifactStore(workspace).read_concept_blob(asset.blob)
                metadata = next((item for item in package.media if item.asset == ref), None)
                if metadata is None or (len(data), *concept_png_dimensions(data)) != (
                    metadata.size_bytes,
                    metadata.width,
                    metadata.height,
                ):
                    raise StorageError("concept media does not match its package")
                return data
    raise NotFoundError("concept media asset not found")


def read_concept_command(root: Path, path: str) -> ConceptReviewCommandV1:
    try:
        return decode_concept(load_concept_input(Workspace(root), path), ConceptReviewCommandV1)
    except ValueError:
        raise InvalidDataError("concept decision file is invalid") from None


def publish_visual_context(
    root: Path,
    run_id: UUID,
    visual_revision: UUID,
    selector: VisualSelector,
    *,
    prop_bindings: str | None = None,
    include_references: bool = False,
    fixture_render: bool = False,
) -> dict[str, object]:
    if fixture_render and selector.panel_id is None:
        raise InvalidDataError("fixture render requires a bound panel")
    workspace = Workspace(root)
    continuity = read_continuity(workspace.root, run_id=run_id)
    blobs, projects = _concept_readers(workspace)
    revision = projects.load_project_revision(visual_revision)
    bindings = None
    if prop_bindings is not None:
        try:
            bindings = decode_concept(
                load_concept_input(workspace, prop_bindings), VisualPropBindingsV1
            )
        except ValueError:
            raise InvalidDataError("visual prop bindings are invalid") from None
    direction = build_visual_context(
        continuity.artifact,
        revision,
        selector,
        bindings,
        include_references,
        continuity_id=continuity.continuity_id,
        verify_ancestry=lambda base, child: verify_concept_ancestry(workspace, base, child),
    )
    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open_visual_write() as store:
        artifact_id = store.put_visual(visual_revision, direction)
        result: dict[str, object] = {
            "artifact_id": artifact_id,
            "visual_revision": str(visual_revision),
            "projection": direction.model_dump(mode="json"),
        }
        if fixture_render:
            render_id, render = publish_fixture_render(
                direction,
                revision,
                store,
                FixtureVisualRenderBackend(),
                blobs,
                blobs,
            )
            result["render"] = {
                "artifact_id": render_id,
                "projection": render.model_dump(mode="json"),
            }
    return result


def read_visual_freshness(root: Path, artifact_id: str, against: UUID) -> dict[str, object]:
    workspace = Workspace(root)
    blobs, projects = _concept_readers(workspace)
    try:
        TypeAdapter(Sha256).validate_python(artifact_id, strict=True)
    except ValidationError:
        raise InvalidDataError("visual artifact digest is invalid") from None
    with WorkflowRuntimeRepository(workspace.root).open_concept_read() as store:
        artifact = store.get_visual(artifact_id)
    verify_visual_render(artifact, blobs)
    return check_visual_freshness(
        artifact_id,
        artifact,
        projects.load_project_revision(against),
        lambda base, child: verify_concept_ancestry(workspace, base, child),
    )


def open_workflow_service(
    project_root: Path,
    *,
    env_file: Path | None = None,
    provider_factory: ProviderFactory | None = None,
    provider_backend: str | None = None,
) -> WorkflowRunService:
    """Assemble one project-scoped service with offline stubs and optional LLM."""

    workspace = Workspace(project_root)
    repository = WorkflowRuntimeRepository(
        workspace.root,
        checkpointer_factory=make_checkpointer,
    )
    backend = provider_backend or ("fixture" if provider_factory is not None else "deepseek")

    def open_reader() -> SQLiteProjectStore:
        return SQLiteProjectStore.open_existing(
            workspace,
            FilesystemArtifactStore(workspace),
        )

    def binding_factory(
        request: StartWorkflow,
        script_path: str | None,
    ) -> GenerationBinding | None:
        if request.generation_mode == "visual-continuity":
            if script_path is not None or request.continuity is None:
                raise InvalidDataError("continuity inputs are invalid")
            return None
        if request.generation_mode == "offline":
            if script_path is not None:
                raise InvalidDataError("a script path requires structured generation")
            revision = open_reader().load_project_revision(request.revision_id)
            return GenerationBinding(
                run_id=request.run_id,
                generation_mode="offline",
                source_kind="revision",
                source_sha256=revision.manifest.storyboard_sha256,
                policy_fingerprint=hashlib.sha256(b"nemu-graph/offline/v1").hexdigest(),
                policy_json="{}",
                schema_version=2,
            )
        if request.concept is not None and request.concept.planner == "fixture":
            return concept_binding(
                request,
                GenerationPolicy(
                    backend="concept-fixture",
                    model="fixture-v1",
                    input_token_ceiling=16384,
                    output_token_ceiling=1024,
                    stage_timeout_seconds=30.0,
                    request_limit_per_minute=60,
                    token_limit_per_minute=1_000_000,
                    repair_credits=0,
                    throttle_credits=0,
                ),
            )
        settings = load_settings(env_file)
        if provider_factory is None and settings.llm_provider == "disabled":
            raise GenerationConfigError("structured generation provider is disabled")
        policy = policy_from_settings(settings, backend=backend)
        if request.concept is not None:
            return concept_binding(request, concept_policy(policy))
        if request.generation_mode == "panel-direction":
            if script_path is not None or request.direction is None:
                raise InvalidDataError("direction inputs are invalid")
            return GenerationBinding(
                run_id=request.run_id,
                generation_mode="panel-direction",
                source_kind="direction_input",
                source_sha256=_direction_input_digest(request.direction),
                policy_fingerprint=policy.fingerprint(),
                policy_json=policy.to_json(),
                schema_version=DIRECTION_EFFECT_BINDING_VERSION,
                recipe_revision=DIRECTION_RECIPE_REVISION,
            )
        if request.generation_mode == "story-plan":
            if script_path is None:
                raise InvalidDataError("a script path is required for story planning")
            if request.story_options is None:
                raise InvalidDataError("story plan options are required")
            markdown = load_markdown_source(workspace, script_path)
            return GenerationBinding(
                run_id=request.run_id,
                generation_mode="story-plan",
                source_kind="markdown",
                source_sha256=markdown.sha256,
                policy_fingerprint=policy.fingerprint(),
                policy_json=policy.to_json(),
                schema_version=STORY_PLAN_EFFECT_BINDING_VERSION,
                story_options_json=canonical_json_bytes(
                    request.story_options.model_dump(mode="json")
                ).decode("utf-8"),
                recipe_revision=STORY_PLAN_RECIPE_REVISION,
            )
        source_kind: SourceKind
        if script_path is not None:
            script = load_script_source(workspace, script_path)
            source_kind = "script"
            source_digest = script.sha256
        else:
            revision = open_reader().load_project_revision(request.revision_id)
            source_kind = "revision"
            source_digest = revision.manifest.storyboard_sha256
        return GenerationBinding(
            run_id=request.run_id,
            generation_mode="structured",
            source_kind=source_kind,
            source_sha256=source_digest,
            policy_fingerprint=policy.fingerprint(),
            policy_json=policy.to_json(),
            schema_version=STRUCTURED_EFFECT_BINDING_VERSION,
        )

    def producer_factory(
        request: StartWorkflow,
        session: WorkflowSessionPort,
        script_path: str | None,
        continuity_input_path: str | None,
        cancellation: CancellationToken | None,
    ) -> Mapping[Stage, StubProducer]:
        if request.generation_mode == "visual-continuity":
            inputs = request.continuity
            if inputs is None or script_path is not None:
                raise InvalidDataError("continuity inputs are invalid")

            def continuity_loader() -> ContinuitySource | None:
                if continuity_input_path is None:
                    return None
                return load_continuity_source(workspace, continuity_input_path)

            return {
                "continuity": _ContinuityProducer(
                    open_reader(),
                    session.continuity_store,
                    session.story_plan_store,
                    continuity_loader,
                    expected_plan_id=inputs.story_plan_id,
                    expected_input_sha256=inputs.input_sha256,
                )
            }
        binding = session.generation_store.get_binding(request.run_id)
        if binding is None or not binding.policy_json:
            raise StorageError("structured generation binding is missing")
        try:
            policy = GenerationPolicy.from_payload(json.loads(binding.policy_json))
        except ValueError:
            raise StorageError("structured generation policy is corrupt") from None
        if policy.fingerprint() != binding.policy_fingerprint:
            raise StorageError("structured generation policy does not match its binding")
        if request.generation_mode == "panel-direction" and backend != policy.backend:
            raise WorkflowConflictError("direction generation settings changed")
        gateway = StructuredGenerationGateway(
            session.generation_store,
            _LazyProvider(env_file, provider_factory, backend, policy),
            policy,
        )

        def script_loader() -> ScriptSource | None:
            if script_path is None:
                return None
            return load_script_source(workspace, script_path)

        def markdown_loader() -> MarkdownSource | None:
            if script_path is None:
                return None
            return load_markdown_source(workspace, script_path)

        reader = open_reader()
        if request.generation_mode == "panel-direction":
            return {
                "direction": _PanelDirectionProducer(
                    reader,
                    gateway,
                    session.direction_store,
                    binding,
                    input_ceiling=policy.input_token_ceiling,
                    cancellation=cancellation,
                )
            }
        if request.generation_mode == "story-plan":
            common = {
                "reader": reader,
                "gateway": gateway,
                "generation_store": session.generation_store,
                "binding": binding,
                "store": session.story_plan_store,
                "source_loader": markdown_loader,
                "input_ceiling": policy.input_token_ceiling,
                "cancellation": cancellation,
            }
            return {
                "script_parse": _StoryPlanParseProducer(**common),  # type: ignore[arg-type]
                "narrative_plan": _StoryPlanNarrativeProducer(**common),  # type: ignore[arg-type]
            }

        producers: dict[Stage, StubProducer] = {}
        for stage in sorted(STRUCTURED_STAGES, key=str):
            producers[stage] = _StructuredStageProducer(
                reader,
                gateway,
                binding,
                script_loader,
                input_ceiling=policy.input_token_ceiling,
                cancellation=cancellation,
            )
        return producers

    def concept_review(session: WorkflowSessionPort) -> ConceptReviewService:
        blobs = FilesystemArtifactStore(workspace)
        return ConceptReviewService(
            SQLiteProjectStore.open(workspace, blobs), session.concept_store, blobs, blobs
        )

    def concept_factory(
        request: StartWorkflow,
        session: WorkflowSessionPort,
        cancellation: CancellationToken | None,
    ) -> ConceptWorkflowDeps:
        binding = session.generation_store.get_binding(request.run_id)
        if binding is None or request.concept is None:
            raise StorageError("concept generation binding is missing")
        try:
            policy = GenerationPolicy.from_payload(json.loads(binding.policy_json))
        except ValueError:
            raise StorageError("concept generation policy is corrupt") from None
        if concept_binding(request, policy) != binding:
            raise StorageError("concept generation policy does not match")
        registration = session.concept_store.get_seed(request.run_id)
        blobs = FilesystemArtifactStore(workspace)
        reader = open_reader()

        def gateway(round: int) -> StructuredGenerationGateway:
            fixture = registration.seed.fixture
            if fixture is None:
                provider: StructuredLLMProvider = _LazyProvider(
                    env_file, provider_factory, backend, policy, concept=True
                )
            else:

                def fixture_reply(
                    _: StructuredLLMRequest, __: ExecutionControl
                ) -> StructuredLLMResult:
                    if round >= len(fixture.rounds):
                        raise InvalidDataError("fixture has no planner reply for this round")
                    return StructuredLLMResult(
                        text=fixture.rounds[round].model_dump_json(), finish_reason="stop"
                    )

                provider = FixtureLLMProvider(factory=fixture_reply)
            return StructuredGenerationGateway(session.generation_store, provider, policy)

        def media() -> FixtureConceptMedia:
            refs = concept_reference_package(registration.seed)
            if refs.items:
                verify_concept_references(
                    refs, reader.load_project_revision(request.revision_id).assets, blobs
                )
            return FixtureConceptMedia(
                FixtureConceptRenderBackend(), session.concept_media_cache, refs
            )

        return ConceptWorkflowDeps(
            reader,
            session.concept_store,
            concept_review(session),
            blobs,
            binding,
            gateway,
            media,
            cancellation,
        )

    runtime = WorkflowRuntime(
        open_session=lambda *, initialize, migrate=False: cast(
            AbstractContextManager[WorkflowSessionPort],
            repository.open(initialize=initialize, migrate=migrate),
        ),
        open_reader=open_reader,
        producers=default_stub_producers(),
        binding_factory=binding_factory,
        producer_factory=producer_factory,
        read_story_plan=read_story_plan,
        read_continuity=read_continuity,
        read_direction=lambda **kwargs: read_direction(workspace.root, **kwargs),
        concept_factory=concept_factory,
        concept_review=concept_review,
    )
    _LOGGER.debug(
        "workflow service assembled",
        extra={"event": "workflow_service_assembled", "operation": "assemble"},
    )
    return LangGraphWorkflowRunService(runtime)


def open_review_service(
    project_root: Path,
    *,
    render_policy: str = "fixture",
    stage_executor: StageExecutor | None = None,
    preview_loader: Callable[[ReviewTargetV1], bytes | None] | None = None,
    allow_fixture_render: bool = False,
    render_executor: RenderExecutor | None = None,
) -> RevisionReviewService:
    """Assemble the review service with the official SQLite saver."""

    workspace = Workspace(project_root)
    store = RevisionReviewRepository(workspace)

    @contextmanager
    def open_checkpointer(create: bool) -> Iterator[object]:
        with open_review_checkpoint_connection(workspace.root, create=create) as connection:
            yield make_checkpointer(connection)

    def overlay_loader(edit: object) -> bytes:
        if not isinstance(edit, ArtistPaintEditV1):
            raise InvalidDataError("review overlay edit is invalid")
        data = read_owned_bytes(
            workspace,
            edit.png_path,
            max_bytes=MAX_CONCEPT_PNG_BYTES,
            missing_message="review overlay file not found",
            invalid_message="review overlay file could not be read",
        )
        if hashlib.sha256(data).hexdigest() != edit.png_sha256:
            raise InvalidDataError("review overlay digest does not match")
        return data

    def build_review_graph(
        run: ReviewRunRecordV1,
        checkpointer: object,
        materializer: ReviewMaterializer,
        store: RevisionReviewStore,
    ) -> object:
        return build_incremental_review_graph(
            IncrementalReviewDeps(run=run, store=store, materializer=materializer),
            checkpointer,
        )

    if stage_executor is None:
        from nemu_graph.transport.review_stage_context import (
            build_structural_stage_executor,
        )

        stage_executor = build_structural_stage_executor(project_root)
    return RevisionReviewService(
        store,
        open_checkpointer,
        build_review_graph,
        render_policy=render_policy,
        overlay_loader=overlay_loader,
        stage_executor=stage_executor,
        preview_loader=preview_loader,
        allow_fixture_render=allow_fixture_render,
        render_executor=render_executor,
        checkpoint_exists=lambda: review_checkpoint_exists(workspace.root),
    )


def start_review(
    project_root: Path, request_file: str, *, render_policy: str = "fixture"
) -> ReviewStatus:
    start, baseline = read_review_start(project_root, request_file)
    if baseline is None:
        from nemu_graph.domain.incremental_review import PublishedBaselineV1
        from nemu_graph.transport.review_baseline import (
            build_published_review_baseline,
        )

        if not isinstance(start.baseline, PublishedBaselineV1):
            raise InvalidDataError("review baseline is invalid")
        baseline = build_published_review_baseline(project_root, start.baseline)
    preview_loader: Callable[[ReviewTargetV1], bytes | None] | None = None
    if isinstance(start.baseline, PublishedBaselineV1) and start.baseline.export_id:
        from nemu_graph.repositories.page_exports import PageExportRepository

        export_id = start.baseline.export_id
        repository = PageExportRepository(Workspace(project_root))

        def preview_loader(target: ReviewTargetV1) -> bytes | None:
            page_id = getattr(target, "page_id", None)
            if page_id is None:
                return None
            manifest, _ = repository.read_verified(export_id)
            page = next(
                (item for item in manifest.pages if str(item.page_id) == str(page_id)),
                None,
            )
            if page is None:
                return None
            member = next((item for item in page.members if item.kind == "png"), None)
            if member is None:
                return None
            return repository.read_member(page.page_id, member)

    with review_invocation_gate(project_root):
        return open_review_service(
            project_root,
            render_policy=render_policy,
            preview_loader=preview_loader,
        ).start(start, baseline)


def review_status(project_root: Path, run_id: UUID) -> ReviewStatus:
    return open_review_service(project_root).status(run_id)


def review_usage(project_root: Path, run_id: UUID) -> ReviewUsage:
    return open_review_service(project_root).usage(run_id)


def review_preview(
    project_root: Path,
    run_id: UUID,
    candidate_id: UUID,
    member_id: str | None = None,
) -> tuple[CandidateManifestV1, bytes, str]:
    return open_review_service(project_root).preview(run_id, candidate_id, member_id)


def review_decide(
    project_root: Path,
    run_id: UUID,
    interrupt_id: str,
    decision_file: str,
) -> ReviewStatus:
    decision = read_review_decision(project_root, decision_file)
    return review_decide_command(project_root, run_id, interrupt_id, decision)


def review_decide_command(
    project_root: Path,
    run_id: UUID,
    interrupt_id: str,
    decision: RevisionDecisionV1,
) -> ReviewStatus:
    """Apply one typed review decision through the shared serialized entry point."""

    with review_invocation_gate(project_root):
        return open_review_service(project_root).decide(run_id, interrupt_id, decision)


def review_continue(project_root: Path, run_id: UUID) -> ReviewStatus:
    with review_invocation_gate(project_root):
        return open_review_service(project_root).continue_run(run_id)


def review_render(
    project_root: Path,
    run_id: UUID,
    requirement_id: UUID,
    *,
    env_file: Path | None = None,
) -> ReviewStatus:
    from nemu_graph.transport.review_stage_context import (
        build_review_render_executor,
    )

    with review_invocation_gate(project_root):
        return open_review_service(
            project_root,
            render_executor=build_review_render_executor(project_root, env_file=env_file),
        ).complete_render(run_id, requirement_id)


def local_api_openapi(port: int) -> dict[str, object]:
    from nemu_graph.transport.local_api import openapi_document

    return openapi_document(port)


def serve_local_api(
    project_root: Path,
    *,
    port: int,
    commands: bool,
    reviewer_id: UUID | None,
    bindings_path: str | None,
) -> tuple[str, int, object]:
    """Assemble one loopback server through the transport composition root."""

    from nemu_graph.transport.local_api import (
        LocalApiApp,
        LocalApiServer,
        generate_token,
    )

    token = generate_token()
    app = LocalApiApp(
        project_root,
        token=token,
        port=port,
        commands=commands,
        actor_id=reviewer_id,
        bindings_path=bindings_path,
    )
    server = LocalApiServer(app, port=port)
    app.set_port(server.port)
    return token, server.port, server


__all__ = [
    "ApprovalResume",
    "CancellationToken",
    "ContinueRun",
    "ConceptStartOptions",
    "ContinuityRunInputs",
    "DirectionRedirectOptions",
    "DirectionStartOptions",
    "StartWorkflow",
    "StoryPlanOptions",
    "ReviewStatus",
    "ReviewUsage",
    "RevisionReviewService",
    "WorkflowStatus",
    "WorkflowUsage",
    "VisualSelector",
    "build_continuity_run_inputs",
    "export_pages",
    "export_structural_nemu",
    "load_page_composition_inputs",
    "load_structural_inputs",
    "open_workflow_service",
    "open_review_service",
    "policy_from_settings",
    "read_continuity",
    "read_concept_command",
    "read_concept_media",
    "read_concept_package",
    "read_direction",
    "read_panel_direction",
    "read_review_decision",
    "read_review_start",
    "redirect_panel_direction",
    "review_continue",
    "review_decide",
    "review_decide_command",
    "review_preview",
    "review_render",
    "review_status",
    "review_usage",
    "start_concept_workflow",
    "start_panel_direction",
    "start_review",
    "read_story_plan",
    "bootstrap_catalog",
    "initialize_project",
    "CatalogBootstrapResult",
    "InitResult",
    "PlanOptions",
    "PlanResult",
    "plan_chapter",
    "BuildOptions",
    "build_project",
    "export_accepted_pages",
    "revise_project",
    "EditorPrepareOptions",
    "EditorPrepareResult",
    "prepare_editor",
]
