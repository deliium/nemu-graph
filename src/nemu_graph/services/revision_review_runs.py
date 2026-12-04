"""Transport-neutral review run service over the durable ledger and LangGraph."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from langgraph.types import Command
from langsmith import tracing_context

from nemu_graph.domain.incremental_review import (
    ArtistPaintEditV1,
    CandidateManifestV1,
    GenerationRequirementV1,
    ReviewRunRecordV1,
    ReviewTargetV1,
    RevisionDecisionV1,
    RevisionEditV1,
    RevisionReviewStartV1,
    review_digest,
)
from nemu_graph.errors import StorageError, WorkflowConflictError
from nemu_graph.services.incremental_stages import (
    DeterministicReviewMaterializer,
    ReviewMaterializer,
    StageExecutor,
)
from nemu_graph.services.ports import RevisionReviewStore
from nemu_graph.services.revision_dependencies import (
    RevisionSnapshot,
    snapshot_from_payload,
)

_LOGGER = logging.getLogger("nemu_graph.services.revision_review_runs")

_GraphBuilder = Callable[
    [ReviewRunRecordV1, object, ReviewMaterializer, RevisionReviewStore],
    object,
]

_SHA256_LENGTH = 64

RenderExecutor = Callable[[ReviewRunRecordV1, GenerationRequirementV1], tuple[str, bytes]]


@dataclass(frozen=True)
class ReviewStatus:
    """Bounded status projection; never contains creative payloads."""

    run_id: UUID
    thread_id: str
    review_id: UUID | None
    round: int
    status: str
    active_interrupt_id: str | None
    interrupt_kind: str | None
    candidate_id: UUID | None
    candidate_digest: str | None
    preview_ref: str | None
    required_nodes: tuple[str, ...]
    reused_nodes: tuple[str, ...]
    removed_nodes: tuple[str, ...]
    render_requirement_id: str | None
    remaining_retries: int
    error_code: str | None


@dataclass(frozen=True)
class StageUsage:
    stage: str
    planned_units: int
    executed_units: int
    reused_units: int
    provider_attempts: int
    observed_input_tokens: int | None
    observed_output_tokens: int | None
    unknown_usage_attempts: int
    estimated_input_tokens_avoided: int | None
    avoided_units_without_estimate: int
    failed_attempts: tuple[tuple[str, int, str], ...] = ()
    completed_attempts: int = 0
    latency_ms: int | None = None


@dataclass(frozen=True)
class ReviewUsage:
    run_id: UUID
    stages: tuple[StageUsage, ...]
    initial_credits: int
    remaining_credits: int


def _config(run_id: UUID) -> dict[str, object]:
    return {
        "configurable": {"thread_id": str(run_id)},
        "recursion_limit": 64,
    }


def _get_state(graph: object, config: dict[str, object]) -> object:
    with tracing_context(enabled=False):
        return graph.get_state(config)  # type: ignore[attr-defined]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _decode_snapshot(data: bytes) -> RevisionSnapshot:
    try:
        payload = json.loads(data)
    except (TypeError, ValueError):
        raise StorageError("review baseline is invalid") from None
    if not isinstance(payload, dict):
        raise StorageError("review baseline is invalid")
    return snapshot_from_payload(payload)


def _validate_baseline(request: RevisionReviewStartV1, snapshot: RevisionSnapshot) -> None:
    if (
        snapshot.project_id != request.project_id
        or snapshot.chapter_id != request.chapter_id
        or snapshot.creative_head != request.expected_creative_head
    ):
        raise WorkflowConflictError("review baseline scope is stale")
    target = request.target
    if target.kind == "scene":
        if not any(scene.scene_id == target.scene_id for scene in snapshot.scenes):
            raise WorkflowConflictError("review scene target is not in scope")
        return
    if target.kind == "page":
        if not any(str(page.page_id) == str(target.page_id) for page in snapshot.pages):
            raise WorkflowConflictError("review page target is not in scope")
        return
    if target.kind == "panel":
        page = next(
            (page for page in snapshot.pages if str(page.page_id) == str(target.page_id)),
            None,
        )
        if page is None or not any(panel.panel_id == str(target.panel_id) for panel in page.panels):
            raise WorkflowConflictError("review panel target is not in scope")
        return
    slot = next((item for item in snapshot.concept_slots if item.slot == target.slot), None)
    if slot is None or slot.version != str(target.entry.version):
        raise WorkflowConflictError("review concept target is not in scope")


def _interrupt_kind(interrupt: object) -> str | None:
    value = getattr(interrupt, "value", None)
    if isinstance(value, Mapping):
        kind = value.get("kind")
        return str(kind) if isinstance(kind, str) else None
    return None


class RevisionReviewService:
    """Start, inspect, resume, preview, and account for one review thread."""

    def __init__(
        self,
        store: RevisionReviewStore,
        open_checkpointer: Callable[[bool], AbstractContextManager[Any]],
        build_graph: _GraphBuilder,
        *,
        render_policy: str = "fixture",
        overlay_loader: Callable[[ArtistPaintEditV1], bytes] | None = None,
        stage_executor: StageExecutor | None = None,
        preview_loader: Callable[[ReviewTargetV1], bytes | None] | None = None,
        allow_fixture_render: bool = False,
        render_executor: RenderExecutor | None = None,
        checkpoint_exists: Callable[[], bool] | None = None,
    ) -> None:
        self._store = store
        self._open_checkpointer = open_checkpointer
        self._build_graph = build_graph
        self._render_policy = render_policy
        self._overlay_loader = overlay_loader
        self._stage_executor = stage_executor
        self._preview_loader = preview_loader
        self._allow_fixture_render = allow_fixture_render
        self._render_executor = render_executor
        self._checkpoint_exists = checkpoint_exists or (lambda: True)

    # -- public operations ---------------------------------------------------

    def start(self, request: RevisionReviewStartV1, baseline_bytes: bytes) -> ReviewStatus:
        baseline_snapshot = _decode_snapshot(baseline_bytes)
        _validate_baseline(request, baseline_snapshot)
        run = self._store.register_run(request)
        if self._store.get_policy(run.run_id) is None:
            initial_policy = "deferred" if request.render is not None else self._render_policy
            self._store.set_policy(run.run_id, initial_policy)
        self._store.store_baseline(run.run_id, baseline_bytes)
        create = not self._checkpoint_exists()
        if create and self._has_run_progress(run.run_id):
            raise StorageError("review progress exists without a checkpoint")
        with self._open_checkpointer(create) as checkpointer:
            graph = self._graph(run, checkpointer, {})
            snapshot = _get_state(graph, _config(run.run_id))
            if getattr(snapshot, "values", None):
                return self._project(run, snapshot)
            if self._has_run_progress(run.run_id):
                raise StorageError("review progress exists without a checkpoint")
            self._invoke(graph, self._initial_state(run), run.run_id)
            return self._project(run, _get_state(graph, _config(run.run_id)))

    def status(self, run_id: UUID) -> ReviewStatus:
        run = self._store.require_run(run_id)
        with self._open_checkpointer(False) as checkpointer:
            graph = self._graph(run, checkpointer, {})
            snapshot = _get_state(graph, _config(run.run_id))
            if not getattr(snapshot, "values", None) and self._has_run_progress(run_id):
                raise StorageError("review progress exists without a checkpoint")
            return self._project(run, snapshot)

    def decide(self, run_id: UUID, interrupt_id: str, decision: RevisionDecisionV1) -> ReviewStatus:
        run = self._store.require_run(run_id)
        if run.target.kind == "concept":
            raise WorkflowConflictError("concept decisions use the native concept command")
        # Validate a persisted decision against the journal before any overlay bytes
        # are read. A terminal decision must replay without touching the artist file.
        prior = self._store.get_decision(decision.decision_id)
        if prior is not None:
            self._validate_prior_decision(run, interrupt_id, decision, prior)
        with self._open_checkpointer(False) as checkpointer:
            if prior is not None:
                graph = self._graph(run, checkpointer, {})
                snapshot = _get_state(graph, _config(run.run_id))
                if prior.outcome is not None:
                    return self._project(run, snapshot)
                if prior.interrupt_id is None:
                    raise WorkflowConflictError("review decision has no active interrupt")
                graph = self._graph(run, checkpointer, self._overlay_bytes(decision.edit))
                self._invoke(
                    graph,
                    Command(resume={prior.interrupt_id: {"decision_id": str(prior.decision_id)}}),
                    run.run_id,
                )
                return self._project(run, _get_state(graph, _config(run.run_id)))
            graph = self._graph(run, checkpointer, self._overlay_bytes(decision.edit))
            snapshot = _get_state(graph, _config(run.run_id))
            values = dict(getattr(snapshot, "values", {}) or {})
            interrupts = tuple(getattr(snapshot, "interrupts", ()) or ())
            active = next((item for item in interrupts if str(item.id) == interrupt_id), None)
            if active is None:
                raise WorkflowConflictError("review interrupt is stale")
            self._validate_decision(run, values, active, decision)
            record = self._store.journal_decision(run.run_id, interrupt_id, decision)
            self._invoke(
                graph,
                Command(resume={interrupt_id: {"decision_id": str(record.decision_id)}}),
                run.run_id,
            )
            return self._project(run, _get_state(graph, _config(run.run_id)))

    def continue_run(self, run_id: UUID) -> ReviewStatus:
        run = self._store.require_run(run_id)
        with self._open_checkpointer(False) as checkpointer:
            graph = self._graph(run, checkpointer, {})
            snapshot = _get_state(graph, _config(run.run_id))
            values = dict(getattr(snapshot, "values", {}) or {})
            interrupts = tuple(getattr(snapshot, "interrupts", ()) or ())
            if any(_interrupt_kind(item) == "revision_review" for item in interrupts):
                record = self._store.find_round_decision(run_id, int(str(values.get("round", 0))))
                if (
                    record is not None
                    and record.outcome is None
                    and record.interrupt_id is not None
                ):
                    self._invoke(
                        graph,
                        Command(
                            resume={record.interrupt_id: {"decision_id": str(record.decision_id)}}
                        ),
                        run_id,
                    )
                    return self._project(run, _get_state(graph, _config(run.run_id)))
                raise WorkflowConflictError("review is waiting for an explicit human decision")
            if values.get("status") in {"completed", "rejected", "failed"}:
                return self._project(run, snapshot)
            if not interrupts and not getattr(snapshot, "next", ()):
                requirement_id = values.get("render_requirement_id")
                if values.get("status") == "interrupted" and requirement_id is not None:
                    requirement = self._store.get_requirement(UUID(str(requirement_id)))
                    if requirement is None:
                        raise StorageError("review render requirement is missing")
                    if requirement.status == "waiting":
                        return self._project(run, snapshot)
                    resumed = {
                        **values,
                        "status": "running",
                        "render_requirement_id": None,
                    }
                    self._invoke(graph, resumed, run.run_id)
                    return self._project(run, _get_state(graph, _config(run.run_id)))
                if self._has_run_progress(run_id):
                    raise WorkflowConflictError("review has no resumable progress")
                self._invoke(graph, self._initial_state(run), run.run_id)
            else:
                self._invoke(graph, None, run.run_id)
            return self._project(run, _get_state(graph, _config(run.run_id)))

    def preview(
        self, run_id: UUID, candidate_id: UUID, member_id: str | None = None
    ) -> tuple[CandidateManifestV1, bytes, str]:
        candidate = self._store.get_candidate(candidate_id)
        if candidate is None:
            from nemu_graph.errors import NotFoundError

            raise NotFoundError("review candidate not found")
        manifest, manifest_bytes = candidate
        if manifest.run_id != run_id:
            raise WorkflowConflictError("review candidate belongs to another run")
        if member_id is None:
            return manifest, manifest_bytes, "application/json"
        member = next((item for item in manifest.members if item.member_id == member_id), None)
        if member is None:
            from nemu_graph.errors import NotFoundError

            raise NotFoundError("review candidate member not found")
        return manifest, self._store.read_member(candidate_id, member_id), member.media_type

    def complete_render(self, run_id: UUID, requirement_id: UUID) -> ReviewStatus:
        """Explicit offline render completion for one exact requirement."""

        if not self._allow_fixture_render and self._render_executor is None:
            raise WorkflowConflictError("review render requires a live backend")
        run = self._store.require_run(run_id)
        requirement = self._store.get_requirement(requirement_id)
        if requirement is None or requirement.run_id != run_id:
            from nemu_graph.errors import NotFoundError

            raise NotFoundError("review render requirement not found")
        if requirement.status == "waiting":
            if self._render_executor is not None:
                media_digest, media = self._render_executor(run, requirement)
                self._store.store_render_media(media_digest, media)
                updated = requirement.model_copy(
                    update={"status": "published", "media_digest": media_digest}
                )
            else:
                updated = requirement.model_copy(update={"status": "published"})
            self._store.record_requirement(updated)
            _LOGGER.info(
                "review render attached",
                extra={
                    "event": "revision_render_attached",
                    "run_id": str(run_id),
                    "artifact_id": str(requirement_id),
                    "stage": "generation",
                },
            )
        return self.continue_run(run_id)

    def usage(self, run_id: UUID) -> ReviewUsage:
        run = self._store.require_run(run_id)
        receipts = self._store.stages(run_id)
        attempts = self._store.attempts(run_id)
        stages: list[StageUsage] = []
        for stage in sorted({item.node_stage for item in receipts}):
            stage_receipts = [item for item in receipts if item.node_stage == stage]
            stage_attempts = [item for item in attempts if item.stage == stage]
            known_input = [
                item.input_tokens
                for item in stage_attempts
                if item.state == "completed" and item.input_tokens is not None
            ]
            known_output = [
                item.output_tokens
                for item in stage_attempts
                if item.state == "completed" and item.output_tokens is not None
            ]
            unknown = [
                item
                for item in stage_attempts
                if item.state == "completed"
                and (item.input_tokens is None or item.output_tokens is None)
            ]
            failed = tuple(
                (item.effect_key, item.ordinal, item.error_code or "failed")
                for item in stage_attempts
                if item.state == "failed"
            )
            completed_attempts = sum(1 for item in stage_attempts if item.state == "completed")
            known_latency = [
                item.latency_ms
                for item in stage_attempts
                if item.state == "completed" and item.latency_ms is not None
            ]
            reused_receipts = [item for item in stage_receipts if item.disposition == "reused"]
            reused = len(reused_receipts)
            paid = stage in {"direction", "concept", "narrative"}
            estimates: list[int] = []
            unknown_reused = 0
            if paid:
                for receipt in reused_receipts:
                    comparable = [
                        item.input_tokens
                        for item in stage_attempts
                        if item.node_scope == receipt.node_scope
                        and item.state == "completed"
                        and item.input_tokens is not None
                    ]
                    if comparable:
                        estimates.append(max(comparable))
                    else:
                        unknown_reused += 1
            stages.append(
                StageUsage(
                    stage=stage,
                    planned_units=len(stage_receipts),
                    executed_units=sum(
                        1 for item in stage_receipts if item.disposition == "required"
                    ),
                    reused_units=reused,
                    provider_attempts=sum(1 for item in stage_attempts if item.state != "reserved"),
                    observed_input_tokens=sum(known_input) if known_input else None,
                    observed_output_tokens=sum(known_output) if known_output else None,
                    unknown_usage_attempts=len(unknown),
                    estimated_input_tokens_avoided=(sum(estimates) if estimates else None),
                    avoided_units_without_estimate=unknown_reused,
                    failed_attempts=failed,
                    completed_attempts=completed_attempts,
                    latency_ms=sum(known_latency) if known_latency else None,
                )
            )
        remaining = run.retry_budget - sum(1 for item in attempts if item.credit_consumed)
        return ReviewUsage(
            run_id=run_id,
            stages=tuple(stages),
            initial_credits=run.retry_budget,
            remaining_credits=max(0, remaining),
        )

    # -- internals -----------------------------------------------------------

    def _published_media(self, requirement_id: UUID) -> tuple[str, bytes] | None:
        requirement = self._store.get_requirement(requirement_id)
        if (
            requirement is None
            or requirement.status != "published"
            or requirement.media_digest is None
        ):
            return None
        return (
            requirement.media_digest,
            self._store.read_render_media(requirement.media_digest),
        )

    def _graph(
        self,
        run: ReviewRunRecordV1,
        checkpointer: object,
        overlay_bytes: Mapping[str, bytes],
    ) -> object:
        baseline_data = self._store.get_baseline(run.run_id)
        try:
            payload = json.loads(baseline_data)
        except (TypeError, ValueError):
            raise StorageError("review baseline is invalid") from None
        if not isinstance(payload, dict):
            raise StorageError("review baseline is invalid")
        baseline: RevisionSnapshot = snapshot_from_payload(payload)
        policy = self._store.get_policy(run.run_id)
        if policy is None:
            policy = "deferred" if run.render is not None else self._render_policy
        materializer = DeterministicReviewMaterializer(
            baseline=baseline,
            target=run.target,
            baseline_digest=_sha(baseline_data),
            overlay_bytes=overlay_bytes,
            render_policy=policy,
            stage_executor=self._stage_executor,
            preview_loader=self._preview_loader,
            published_media=self._published_media,
        )
        return self._build_graph(run, checkpointer, materializer, self._store)

    def _initial_state(self, run: ReviewRunRecordV1) -> dict[str, object]:
        return {
            "schema_version": 1,
            "run_id": str(run.run_id),
            "round": 0,
            "review_id": str(self._review_id(run.run_id, 0)),
            "status": "running",
            "outcome": None,
            "error_code": None,
            "decision_id": None,
            "required_nodes": [],
            "reused_nodes": [],
            "removed_nodes": [],
            "render_requirement_id": None,
        }

    def _review_id(self, run_id: UUID, round: int) -> UUID:
        from uuid import NAMESPACE_URL, uuid5

        return uuid5(NAMESPACE_URL, f"nemu:revision-review:{run_id}:{round}")

    def _overlay_bytes(self, edit: RevisionEditV1 | None) -> Mapping[str, bytes]:
        if isinstance(edit, ArtistPaintEditV1) and self._overlay_loader is not None:
            return {edit.page_slot: self._overlay_loader(edit)}
        return {}

    def _invoke(self, graph: object, payload: object, run_id: UUID) -> None:
        _LOGGER.debug(
            "review graph invoked",
            extra={"event": "revision_review_resumed", "run_id": str(run_id)},
        )
        with tracing_context(enabled=False):
            graph.invoke(  # type: ignore[attr-defined]
                payload,
                _config(run_id),
                durability="sync",
            )

    def _has_run_progress(self, run_id: UUID) -> bool:
        return bool(
            self._store.get_round(run_id, 0)
            or self._store.find_round_decision(run_id, 0)
            or any(item.run_id == run_id for item in self._store.stages(run_id))
            or any(item.run_id == run_id for item in self._store.attempts(run_id))
        )

    def _validate_prior_decision(
        self,
        run: ReviewRunRecordV1,
        interrupt_id: str,
        decision: RevisionDecisionV1,
        prior: object,
    ) -> None:
        """Validate an already-journaled decision before touching artist bytes."""

        if getattr(prior, "run_id", None) != run.run_id:
            raise WorkflowConflictError("review decision belongs to another run")
        if getattr(prior, "command_digest", None) != review_digest(decision):
            raise WorkflowConflictError("review decision conflicts with prior use")
        if getattr(prior, "interrupt_id", None) != interrupt_id:
            raise WorkflowConflictError("review decision interrupt changed")

    def _validate_decision(
        self,
        run: ReviewRunRecordV1,
        values: Mapping[str, object],
        interrupt: object,
        decision: RevisionDecisionV1,
    ) -> None:
        value = getattr(interrupt, "value", None)
        if not isinstance(value, Mapping) or value.get("kind") != "revision_review":
            raise WorkflowConflictError("review interrupt kind is invalid")
        if (
            str(value.get("review_id")) != str(decision.review_id)
            or str(value.get("candidate_id")) != str(decision.candidate_id)
            or str(value.get("candidate_digest")) != decision.candidate_digest
            or int(str(value.get("round"))) != decision.round
        ):
            raise WorkflowConflictError("review decision does not match the interrupt")
        if decision.expected_creative_head != run.creative_head:
            raise WorkflowConflictError("review expected creative head is stale")
        expected = run.accepted_parent
        if decision.expected_incremental_revision_id != expected:
            raise WorkflowConflictError("review expected parent is stale")
        if values.get("candidate_id") != str(decision.candidate_id):
            raise WorkflowConflictError("review candidate changed")
        if int(str(values.get("round", -1))) != decision.round:
            raise WorkflowConflictError("review round changed")

    def _project(self, run: ReviewRunRecordV1, snapshot: object) -> ReviewStatus:
        values = dict(getattr(snapshot, "values", {}) or {})
        interrupts = tuple(getattr(snapshot, "interrupts", ()) or ())
        candidate_id = values.get("candidate_id")
        round = int(str(values.get("round", 0)))
        review_id = values.get("review_id")
        active_interrupt = interrupts[0] if interrupts else None
        remaining = run.retry_budget - sum(
            1 for item in self._store.attempts(run.run_id) if item.credit_consumed
        )
        status = str(values.get("status", "running"))
        if interrupts and status == "running":
            status = "interrupted"
        return ReviewStatus(
            run_id=run.run_id,
            thread_id=str(run.run_id),
            review_id=None if review_id is None else UUID(str(review_id)),
            round=round,
            status=status,
            active_interrupt_id=(None if active_interrupt is None else str(active_interrupt.id)),
            interrupt_kind=(
                None if active_interrupt is None else _interrupt_kind(active_interrupt)
            ),
            candidate_id=None if candidate_id is None else UUID(str(candidate_id)),
            candidate_digest=(
                None
                if values.get("candidate_digest") is None
                else str(values.get("candidate_digest"))
            ),
            preview_ref=None if candidate_id is None else str(candidate_id),
            required_nodes=tuple(str(item) for item in values.get("required_nodes", [])),
            reused_nodes=tuple(str(item) for item in values.get("reused_nodes", [])),
            removed_nodes=tuple(str(item) for item in values.get("removed_nodes", [])),
            render_requirement_id=(
                None
                if values.get("render_requirement_id") is None
                else str(values.get("render_requirement_id"))
            ),
            remaining_retries=max(0, remaining),
            error_code=(
                None if values.get("error_code") is None else str(values.get("error_code"))
            ),
        )


__all__ = [
    "RenderExecutor",
    "ReviewStatus",
    "ReviewUsage",
    "RevisionReviewService",
    "StageUsage",
]
