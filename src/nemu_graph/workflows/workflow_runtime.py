"""LangGraph-backed workflow-run service.

One operation opens a project-scoped runtime session, builds the graph from
injected ports, and projects the latest checkpoint into transport-neutral DTOs.
Checkpoint state carries only identifiers, selectors, stage status, reference
pointers, warnings, and a retry budget.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Protocol, cast
from uuid import UUID

from langgraph.types import Command
from langsmith import tracing_context

from nemu_graph.domain.execution import CancellationToken
from nemu_graph.domain.revisions import ProjectDescriptor
from nemu_graph.errors import (
    InvalidDataError,
    NotFoundError,
    StorageError,
    WorkflowConflictError,
)
from nemu_graph.services.generation_gateway import GenerationPolicy
from nemu_graph.services.generation_report import build_story_plan_usage, build_usage_report
from nemu_graph.services.workflow_effects import (
    GenerationBinding,
    WorkflowProjectReader,
    WorkflowSessionPort,
)
from nemu_graph.services.workflow_runs import (
    STAGES,
    WORKFLOW_SCHEMA_VERSION,
    ApprovalPrompt,
    ApprovalResume,
    ArtifactPointer,
    CheckpointSummary,
    ContinueRun,
    ContinuityResult,
    RunStatus,
    Stage,
    StageStatus,
    StageUsage,
    StartWorkflow,
    StoryPlanResult,
    WorkflowRunService,
    WorkflowStatus,
    WorkflowUsage,
    canonical_uuid,
    validate_history_limit,
)
from nemu_graph.workflows.chapter_workflow import build_chapter_graph
from nemu_graph.workflows.workflow_nodes import StageDeps, StubProducer
from nemu_graph.workflows.workflow_state import (
    WorkflowState,
    continuity_binding_digest,
    initialize_state,
    pointer_from_payload,
    validate_state_shape,
)

_LOGGER = logging.getLogger("nemu_graph.workflows.workflow_runtime")

_RECURSION_LIMIT = 64


class SessionOpener(Protocol):
    def __call__(
        self,
        *,
        initialize: bool,
        migrate: bool = False,
    ) -> AbstractContextManager[WorkflowSessionPort]: ...


BindingFactory = Callable[[StartWorkflow, str | None], GenerationBinding | None]
ProducerFactory = Callable[
    [
        StartWorkflow,
        WorkflowSessionPort,
        str | None,
        str | None,
        CancellationToken | None,
    ],
    Mapping[Stage, StubProducer],
]


@dataclass(frozen=True, slots=True)
class WorkflowRuntime:
    open_session: SessionOpener
    open_reader: Callable[[], WorkflowProjectReader]
    producers: Mapping[Stage, StubProducer]
    binding_factory: BindingFactory | None = None
    producer_factory: ProducerFactory | None = None
    read_story_plan: Callable[..., StoryPlanResult] | None = None
    read_continuity: Callable[..., ContinuityResult] | None = None


def _config(run_id: UUID) -> dict[str, object]:
    return {
        "configurable": {"thread_id": str(run_id)},
        "recursion_limit": _RECURSION_LIMIT,
    }


def _checkpoint_id(snapshot: object) -> str | None:
    config = getattr(snapshot, "config", None)
    if not isinstance(config, Mapping):
        return None
    configurable = config.get("configurable")
    if not isinstance(configurable, Mapping):
        return None
    value = configurable.get("checkpoint_id")
    return str(value) if value else None


def _policy_ceilings(binding: GenerationBinding | None) -> tuple[int, int]:
    if binding is None or not binding.policy_json:
        return 0, 0
    try:
        policy = GenerationPolicy.from_payload(json.loads(binding.policy_json))
    except ValueError:
        return 0, 0
    return policy.input_token_ceiling, policy.output_token_ceiling


def _get_state(graph: object, config: dict[str, object]) -> object:
    with tracing_context(enabled=False):
        return graph.get_state(config)  # type: ignore[attr-defined]


def _stage_names(names: object) -> tuple[str, ...]:
    if not isinstance(names, (tuple, list)):
        return ()
    return tuple(str(name) for name in names if str(name) in STAGES)


def _binding_matches(values: Mapping[str, object], run: StartWorkflow) -> bool:
    if not (
        values.get("project_id") == str(run.project_id)
        and values.get("chapter_id") == str(run.chapter_id)
        and values.get("revision_id") == str(run.revision_id)
        and values.get("mode") == run.mode
        and values.get("develop_concept") == run.develop_concept
        and values.get("require_concept_approval") == run.require_concept_approval
    ):
        return False
    expected = continuity_binding_digest(run)
    if expected is None:
        return True
    return values.get("continuity_binding_sha256") == expected


class LangGraphWorkflowRunService(WorkflowRunService):
    """Reusable in-process service bound to one explicit project root."""

    def __init__(self, runtime: WorkflowRuntime) -> None:
        self._runtime = runtime

    def start(
        self,
        request: StartWorkflow,
        *,
        script_path: str | None = None,
        continuity_input_path: str | None = None,
        cancellation: CancellationToken | None = None,
    ) -> WorkflowStatus:
        self._validate_project_binding(request)
        self._validate_invocation_options(request, script_path, continuity_input_path)
        existing = self._inspect_existing(request.run_id)
        if existing is not None and existing != request:
            _LOGGER.warning(
                "workflow start conflict",
                extra={
                    "event": "workflow_conflict",
                    "run_id": str(request.run_id),
                    "error_code": "workflow_conflict",
                },
            )
            raise WorkflowConflictError("workflow run inputs conflict")

        if existing is not None:
            # Duplicate starts inspect durable work before any live provider
            # settings or script bytes are needed.
            with self._runtime.open_session(initialize=False, migrate=True) as session:
                self._require_generation_binding(session, request)
                return self._start_with_session(
                    session,
                    request,
                    script_path,
                    continuity_input_path,
                    cancellation,
                )

        binding = self._binding_for_start(request, script_path)
        with self._runtime.open_session(initialize=True, migrate=True) as session:
            session.run_store.register(request, binding=binding)
            return self._start_with_session(
                session,
                request,
                script_path,
                continuity_input_path,
                cancellation,
            )

    def _inspect_existing(self, run_id: UUID) -> StartWorkflow | None:
        try:
            with self._runtime.open_session(initialize=False) as session:
                return session.run_store.get(run_id)
        except NotFoundError:
            return None

    def _start_with_session(
        self,
        session: WorkflowSessionPort,
        request: StartWorkflow,
        script_path: str | None,
        continuity_input_path: str | None,
        cancellation: CancellationToken | None,
    ) -> WorkflowStatus:
        graph = self._graph(session, request, script_path, continuity_input_path, cancellation)
        snapshot = _get_state(graph, _config(request.run_id))
        if _checkpoint_id(snapshot) is None and self._has_progress(session, request.run_id):
            raise StorageError("workflow progress exists without a checkpoint")
        if _checkpoint_id(snapshot) is not None:
            _LOGGER.info(
                "workflow start reused",
                extra={
                    "event": "workflow_started",
                    "run_id": str(request.run_id),
                    "mode": request.mode,
                },
            )
            return self._project(graph, snapshot, request, history_limit=0, session=session)

        self._log_started(request)
        with tracing_context(enabled=False):
            graph.invoke(  # type: ignore[attr-defined]
                initialize_state(request),
                _config(request.run_id),
                durability="sync",
            )
        return self._project(
            graph,
            _get_state(graph, _config(request.run_id)),
            request,
            history_limit=0,
            session=session,
        )

    def status(self, run_id: UUID, *, history_limit: int = 0) -> WorkflowStatus:
        run_id = canonical_uuid(run_id)
        validate_history_limit(history_limit)
        descriptor = self._runtime.open_reader().descriptor()

        with self._runtime.open_session(initialize=False, migrate=False) as session:
            run = self._registered_run(session, run_id, descriptor)
            self._require_generation_binding(session, run)
            if session.checkpointer is None:
                if self._has_progress(session, run_id):
                    raise StorageError("workflow progress exists without a checkpoint")
                return self._ready_status(run, history_limit)

            graph = self._graph(session, run, None, None, None)
            snapshot = _get_state(graph, _config(run_id))
            if _checkpoint_id(snapshot) is None and self._has_progress(session, run_id):
                raise StorageError("workflow progress exists without a checkpoint")
            return self._project(graph, snapshot, run, history_limit=history_limit, session=session)

    def resume(
        self,
        run_id: UUID,
        request: ApprovalResume | ContinueRun,
        *,
        script_path: str | None = None,
        continuity_input_path: str | None = None,
        cancellation: CancellationToken | None = None,
    ) -> WorkflowStatus:
        run_id = canonical_uuid(run_id)
        descriptor = self._runtime.open_reader().descriptor()

        with self._runtime.open_session(initialize=False, migrate=True) as session:
            run = self._registered_run(session, run_id, descriptor)
            self._validate_invocation_options(run, script_path, continuity_input_path)
            self._require_generation_binding(session, run)
            if run.generation_mode == "story-plan" and isinstance(request, ApprovalResume):
                raise WorkflowConflictError("story plan runs do not accept approvals")
            if session.checkpointer is not None:
                graph = self._graph(session, run, script_path, continuity_input_path, cancellation)
                return self._resume_with_graph(graph, run, request, session)
            if self._has_progress(session, run_id):
                raise StorageError("workflow progress exists without a checkpoint")
            if isinstance(request, ApprovalResume):
                raise WorkflowConflictError("workflow is not waiting for approval")

        with self._runtime.open_session(initialize=True, migrate=True) as session:
            run = self._registered_run(session, run_id, descriptor)
            self._validate_invocation_options(run, script_path, continuity_input_path)
            self._require_generation_binding(session, run)
            graph = self._graph(session, run, script_path, continuity_input_path, cancellation)
            return self._resume_with_graph(graph, run, request, session)

    def usage(self, run_id: UUID) -> WorkflowUsage:
        run_id = canonical_uuid(run_id)
        descriptor = self._runtime.open_reader().descriptor()
        with self._runtime.open_session(initialize=False, migrate=False) as session:
            run = self._registered_run(session, run_id, descriptor)
            self._require_generation_binding(session, run)
            if run.generation_mode == "visual-continuity":
                return WorkflowUsage(
                    run_id=run_id,
                    generation_mode="visual-continuity",
                    stages=(
                        StageUsage(
                            stage="continuity",
                            disposition="not_started",
                            cache_hit=False,
                            cache_lookup_ms=None,
                            completeness="unavailable",
                        ),
                    ),
                )
            binding = session.generation_store.get_binding(run_id)
            attempts = session.generation_store.attempts_for_run(run_id)
            results = session.generation_store.results_for_run(run_id)
            input_ceiling, output_ceiling = _policy_ceilings(binding)
            if binding is not None and binding.generation_mode == "story-plan":
                return build_story_plan_usage(
                    run_id,
                    binding,
                    session.generation_store.units_for_run(run_id),
                    attempts,
                    results,
                    input_ceiling=input_ceiling,
                    output_ceiling=output_ceiling,
                )
            return build_usage_report(
                run_id,
                binding,
                attempts,
                results,
                input_ceiling=input_ceiling,
                output_ceiling=output_ceiling,
            )

    def story_plan(
        self,
        *,
        run_id: UUID | None = None,
        plan_id: str | None = None,
    ) -> StoryPlanResult:
        if self._runtime.read_story_plan is None:
            raise StorageError("story plan reads are not configured")
        return self._runtime.read_story_plan(run_id=run_id, plan_id=plan_id)

    def continuity(
        self,
        *,
        run_id: UUID,
    ) -> ContinuityResult:
        if self._runtime.read_continuity is None:
            raise StorageError("continuity reads are not configured")
        return self._runtime.read_continuity(run_id=run_id)

    def _resume_with_graph(
        self,
        graph: object,
        run: StartWorkflow,
        request: ApprovalResume | ContinueRun,
        session: WorkflowSessionPort,
    ) -> WorkflowStatus:
        config = _config(run.run_id)
        snapshot = _get_state(graph, config)
        if _checkpoint_id(snapshot) is None and self._has_progress(session, run.run_id):
            raise StorageError("workflow progress exists without a checkpoint")
        values = dict(getattr(snapshot, "values", {}) or {})
        if values:
            self._validate_values(values, run)
            if values.get("outcome") in ("completed", "rejected", "failed"):
                raise WorkflowConflictError("workflow is already terminal")

        interrupts = tuple(getattr(snapshot, "interrupts", ()) or ())
        if interrupts:
            if not isinstance(request, ApprovalResume):
                raise WorkflowConflictError("workflow is waiting for approval")
            target = next(
                (item for item in interrupts if str(item.id) == request.interrupt_id),
                None,
            )
            if target is None:
                raise WorkflowConflictError("approval interrupt id is stale")
            decision_payload = {"decision": request.decision}
            self._log_resumed(run)
            with tracing_context(enabled=False):
                graph.invoke(  # type: ignore[attr-defined]
                    Command(resume={str(target.id): decision_payload}),
                    config,
                    durability="sync",
                )
            return self._project(
                graph,
                _get_state(graph, config),
                run,
                history_limit=0,
                session=session,
            )

        if isinstance(request, ApprovalResume):
            raise WorkflowConflictError("workflow is not waiting for approval")
        if values and not getattr(snapshot, "next", ()):
            raise WorkflowConflictError("workflow has no resumable progress")

        self._log_resumed(run)
        with tracing_context(enabled=False):
            graph.invoke(  # type: ignore[attr-defined]
                None if values else initialize_state(run),
                config,
                durability="sync",
            )
        return self._project(
            graph,
            _get_state(graph, config),
            run,
            history_limit=0,
            session=session,
        )

    def _registered_run(
        self,
        session: WorkflowSessionPort,
        run_id: UUID,
        descriptor: ProjectDescriptor,
    ) -> StartWorkflow:
        run = session.run_store.get(run_id)
        if run is None or run.project_id != descriptor.project_id:
            raise NotFoundError("workflow run not found")
        return run

    def _validate_invocation_options(
        self,
        run: StartWorkflow,
        script_path: str | None,
        continuity_input_path: str | None,
    ) -> None:
        if run.generation_mode == "visual-continuity":
            if script_path is not None:
                raise InvalidDataError("continuity runs reject a script path")
            return
        if continuity_input_path is not None:
            raise InvalidDataError("continuity input requires the continuity mode")

    def _validate_project_binding(self, request: StartWorkflow) -> None:
        reader = self._runtime.open_reader()
        descriptor = reader.descriptor()
        if descriptor.project_id != request.project_id:
            raise InvalidDataError("workflow project binding does not match")
        revision = reader.load_project_revision(request.revision_id)
        if revision.project.id != request.project_id:
            raise InvalidDataError("workflow revision belongs to another project")
        if not any(chapter.id == request.chapter_id for chapter in revision.project.chapters):
            raise InvalidDataError("workflow chapter is not part of the revision")

    def _binding_for_start(
        self,
        request: StartWorkflow,
        script_path: str | None,
    ) -> GenerationBinding | None:
        if request.generation_mode == "visual-continuity":
            return None
        factory = self._runtime.binding_factory
        if factory is None:
            raise StorageError("workflow generation binding is not configured")
        binding = factory(request, script_path)
        if binding is None or binding.generation_mode != request.generation_mode:
            raise StorageError("generation binding does not match the run")
        return binding

    def _require_generation_binding(
        self,
        session: WorkflowSessionPort,
        run: StartWorkflow,
    ) -> GenerationBinding | None:
        binding = session.generation_store.get_binding(run.run_id)
        if run.generation_mode == "visual-continuity":
            if binding is not None:
                raise StorageError("continuity runs do not use a generation binding")
            if run.continuity is None:
                raise StorageError("continuity inputs are missing")
            return None
        if binding is not None and binding.generation_mode != run.generation_mode:
            raise StorageError("generation binding does not match the run")
        if run.generation_mode in ("structured", "story-plan"):
            if binding is None:
                raise StorageError("generation binding is missing")
            if binding.generation_mode != run.generation_mode:
                raise StorageError("generation binding is invalid")
            if run.generation_mode == "story-plan" and binding.story_options() != run.story_options:
                raise StorageError("story plan options do not match the run")
        return binding

    def _has_progress(self, session: WorkflowSessionPort, run_id: UUID) -> bool:
        return (
            session.effect_store.has_receipts(run_id)
            or session.generation_store.has_generation_progress(run_id)
            or session.story_plan_store.has_plan(run_id)
            or session.story_plan_store.get_parse(run_id) is not None
            or session.story_plan_store.get_failure(run_id) is not None
            or session.continuity_store.has_publication(run_id)
        )

    def _graph(
        self,
        session: WorkflowSessionPort,
        run: StartWorkflow,
        script_path: str | None,
        continuity_input_path: str | None,
        cancellation: CancellationToken | None,
    ) -> object:
        if session.checkpointer is None:
            raise StorageError("workflow checkpoint storage is unavailable")
        producers: dict[Stage, StubProducer] = dict(self._runtime.producers)
        binding = None
        if run.generation_mode in ("structured", "story-plan", "visual-continuity"):
            binding = self._require_generation_binding(session, run)
            factory = self._runtime.producer_factory
            if factory is None:
                raise StorageError("structured generation is not configured")
            producers.update(
                factory(run, session, script_path, continuity_input_path, cancellation)
            )
        deps = StageDeps(
            request=run,
            reader=self._runtime.open_reader(),
            effects=session.effect_store,
            producers=producers,
            generation_binding=binding,
            story_plan=session.story_plan_store,
            continuity=session.continuity_store,
        )
        return build_chapter_graph(deps, session.checkpointer)

    def _validate_values(self, values: Mapping[str, object], run: StartWorkflow) -> None:
        state = cast(WorkflowState, dict(values))
        try:
            validate_state_shape(state)
        except ValueError:
            raise StorageError("workflow checkpoint state is invalid") from None
        if not _binding_matches(values, run):
            raise StorageError("workflow checkpoint binding does not match")

    def _project(
        self,
        graph: object,
        snapshot: object,
        run: StartWorkflow,
        *,
        history_limit: int,
        session: WorkflowSessionPort | None = None,
    ) -> WorkflowStatus:
        values = dict(getattr(snapshot, "values", {}) or {})
        if not values:
            return self._ready_status(
                run,
                history_limit,
                graph=graph,
                snapshot=snapshot,
            )
        self._validate_values(values, run)
        stage_statuses = cast(dict[Stage, StageStatus], dict(values["stage_statuses"]))
        artifact_refs = {
            cast(Stage, stage): pointer_from_payload(payload)
            for stage, payload in dict(values.get("artifact_refs", {})).items()
        }
        if session is not None:
            self._validate_story_plan_completion(session, run, values, artifact_refs)
            self._validate_continuity_completion(session, run, values, artifact_refs)
        warning_codes = tuple(str(code) for code in values.get("warning_codes", []))
        outcome = str(values.get("outcome", "running"))
        interrupts = tuple(getattr(snapshot, "interrupts", ()) or ())
        next_stages = _stage_names(getattr(snapshot, "next", ()))

        if interrupts:
            status: RunStatus = "interrupted"
            approval = self._approval_prompt(interrupts)
            _LOGGER.info(
                "workflow paused",
                extra={
                    "event": "workflow_paused",
                    "run_id": str(run.run_id),
                    "status": "interrupted",
                    "mode": run.mode,
                },
            )
        elif next_stages:
            status = "recoverable"
            approval = None
        elif outcome in ("completed", "rejected", "failed"):
            status = cast(RunStatus, outcome)
            approval = None
            _LOGGER.info(
                "workflow finished",
                extra={
                    "event": "workflow_finished",
                    "run_id": str(run.run_id),
                    "status": status,
                    "error_code": values.get("error_code"),
                    "mode": run.mode,
                },
            )
        else:
            raise StorageError("workflow checkpoint has no terminal outcome")

        history = self._history(graph, run, history_limit)
        _LOGGER.debug(
            "workflow inspected",
            extra={
                "event": "workflow_inspected",
                "run_id": str(run.run_id),
                "status": status,
                "mode": run.mode,
                "retries_remaining": int(values.get("retries_remaining", 0)),
            },
        )
        return WorkflowStatus(
            schema_version=WORKFLOW_SCHEMA_VERSION,
            run_id=run.run_id,
            project_id=run.project_id,
            chapter_id=run.chapter_id,
            revision_id=run.revision_id,
            mode=run.mode,
            develop_concept=run.develop_concept,
            require_concept_approval=run.require_concept_approval,
            status=status,
            next_stages=next_stages,
            stage_statuses=stage_statuses,
            retries_remaining=int(values.get("retries_remaining", 0)),
            artifact_refs=artifact_refs,
            warning_codes=warning_codes,
            error_code=cast(str | None, values.get("error_code")),
            approval=approval,
            history=history,
        )

    def _validate_story_plan_completion(
        self,
        session: WorkflowSessionPort,
        run: StartWorkflow,
        values: Mapping[str, object],
        artifact_refs: Mapping[Stage, ArtifactPointer],
    ) -> None:
        if run.generation_mode != "story-plan":
            return
        if values.get("outcome") != "completed":
            return
        reference = session.story_plan_store.get_for_run(run.run_id)
        if reference is None:
            raise StorageError("story plan association is missing")
        pointer = artifact_refs.get("narrative_plan")
        if pointer is None:
            raise StorageError("story plan receipt is missing")
        if pointer.revision_id != run.revision_id:
            raise StorageError("story plan receipt revision does not match")
        receipt = session.effect_store.get_by_artifact(
            run.run_id, pointer.revision_id, pointer.artifact_id
        )
        if receipt.stage != "narrative_plan":
            raise StorageError("story plan receipt stage does not match")
        marker = receipt.decoded()
        plan_info = marker.get("plan")
        if not isinstance(plan_info, Mapping):
            raise StorageError("story plan receipt marker is invalid")
        if plan_info.get("plan_id") != reference.plan_id:
            raise StorageError("story plan receipt does not match its association")
        session.story_plan_store.get_by_id(reference.plan_id)

    def _validate_continuity_completion(
        self,
        session: WorkflowSessionPort,
        run: StartWorkflow,
        values: Mapping[str, object],
        artifact_refs: Mapping[Stage, ArtifactPointer],
    ) -> None:
        if run.generation_mode != "visual-continuity":
            return
        if values.get("outcome") != "completed":
            return
        published = session.continuity_store.get_for_run(run.run_id)
        if published is None:
            raise StorageError("continuity publication is missing")
        pointer = artifact_refs.get("continuity")
        if pointer is None:
            raise StorageError("continuity receipt is missing")
        if pointer.revision_id != run.revision_id:
            raise StorageError("continuity receipt revision does not match")
        receipt = session.effect_store.get_by_artifact(
            run.run_id, pointer.revision_id, pointer.artifact_id
        )
        if receipt.stage != "continuity" or receipt.effect_key != published.effect_key:
            raise StorageError("continuity receipt does not match its publication")
        marker = receipt.decoded()
        if marker.get("continuity_id") != published.continuity_id:
            raise StorageError("continuity marker does not match its publication")

    def _ready_status(
        self,
        run: StartWorkflow,
        history_limit: int = 0,
        *,
        graph: object | None = None,
        snapshot: object | None = None,
    ) -> WorkflowStatus:
        state = initialize_state(run)
        history = (
            () if graph is None or snapshot is None else self._history(graph, run, history_limit)
        )
        return WorkflowStatus(
            schema_version=WORKFLOW_SCHEMA_VERSION,
            run_id=run.run_id,
            project_id=run.project_id,
            chapter_id=run.chapter_id,
            revision_id=run.revision_id,
            mode=run.mode,
            develop_concept=run.develop_concept,
            require_concept_approval=run.require_concept_approval,
            status="ready",
            next_stages=(),
            stage_statuses=state["stage_statuses"],
            retries_remaining=run.retry_budget,
            artifact_refs={},
            warning_codes=tuple(state["warning_codes"]),
            error_code=None,
            approval=None,
            history=history,
        )

    def _approval_prompt(self, interrupts: tuple[Any, ...]) -> ApprovalPrompt:
        for item in interrupts:
            value = getattr(item, "value", None)
            if not isinstance(value, Mapping) or value.get("kind") != "concept_approval":
                continue
            pointer_value = value.get("concept")
            if not isinstance(pointer_value, Mapping):
                raise StorageError("workflow approval prompt is invalid")
            try:
                pointer = pointer_from_payload(
                    {
                        "artifact_id": str(pointer_value["artifact_id"]),
                        "revision_id": str(pointer_value["revision_id"]),
                    }
                )
            except (KeyError, InvalidDataError, ValueError):
                raise StorageError("workflow approval prompt is invalid") from None
            return ApprovalPrompt(
                interrupt_id=str(item.id),
                kind="concept_approval",
                concept=pointer,
            )
        raise StorageError("workflow interrupt is not a supported approval")

    def _history(
        self,
        graph: object,
        run: StartWorkflow,
        history_limit: int,
    ) -> tuple[CheckpointSummary, ...]:
        if history_limit <= 0:
            return ()
        entries: list[CheckpointSummary] = []
        with tracing_context(enabled=False):
            snapshots = list(
                graph.get_state_history(  # type: ignore[attr-defined]
                    _config(run.run_id), limit=history_limit
                )
            )
        for snapshot in snapshots:
            checkpoint_id = _checkpoint_id(snapshot)
            if checkpoint_id is None:
                continue
            entries.append(
                CheckpointSummary(
                    checkpoint_id=checkpoint_id,
                    next_stages=_stage_names(getattr(snapshot, "next", ())),
                    status=self._history_status(snapshot, run),
                )
            )
        return tuple(entries)

    def _history_status(self, snapshot: object, run: StartWorkflow) -> RunStatus:
        values = dict(getattr(snapshot, "values", {}) or {})
        interrupts = tuple(getattr(snapshot, "interrupts", ()) or ())
        next_stages = _stage_names(getattr(snapshot, "next", ()))
        if interrupts:
            return "interrupted"
        if next_stages:
            return "recoverable"
        outcome = str(values.get("outcome", "running"))
        if outcome in ("completed", "rejected", "failed"):
            return cast(RunStatus, outcome)
        if not values:
            return "ready"
        _LOGGER.warning(
            "workflow history is inconsistent",
            extra={
                "event": "workflow_history_inconsistent",
                "run_id": str(run.run_id),
                "error_code": "storage_error",
            },
        )
        raise StorageError("workflow checkpoint has no terminal outcome")

    def _log_started(self, request: StartWorkflow) -> None:
        _LOGGER.info(
            "workflow started",
            extra={
                "event": "workflow_started",
                "run_id": str(request.run_id),
                "mode": request.mode,
                "status": "running",
            },
        )

    def _log_resumed(self, run: StartWorkflow) -> None:
        _LOGGER.info(
            "workflow resumed",
            extra={
                "event": "workflow_resumed",
                "run_id": str(run.run_id),
                "mode": run.mode,
                "status": "running",
            },
        )


__all__ = ["LangGraphWorkflowRunService", "WorkflowRuntime"]
