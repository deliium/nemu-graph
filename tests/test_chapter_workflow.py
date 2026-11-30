"""Guarded chapter graph routes, approval, retry, and replay coverage."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from uuid import UUID

import pytest
import support
from langgraph.types import Command

from nemu_graph.errors import NemuError, StorageError, WorkflowInterruptedError
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
from nemu_graph.services.workflow_effects import AttemptRecord, GenerationBinding
from nemu_graph.services.workflow_runs import ApprovalResume, ContinueRun, Stage, StartWorkflow
from nemu_graph.workflows.chapter_workflow import build_chapter_graph
from nemu_graph.workflows.workflow_nodes import (
    RetryableStageError,
    StageContext,
    StageDeps,
    StageNodes,
    StubProducer,
    default_stub_producers,
)
from nemu_graph.workflows.workflow_state import initialize_state

RUN_ID = UUID("d0000000-0000-4000-8000-000000000001")


class _Harness:
    def __init__(self, tmp_path: Path) -> None:
        self.workspace, self.revision_id = support.publish_example_project(tmp_path)
        self.root = self.workspace.root
        self.repository = WorkflowRuntimeRepository(self.root)

    def request(self, **overrides: object) -> StartWorkflow:
        values: dict[str, object] = {
            "run_id": RUN_ID,
            "project_id": support.PROJECT_ID,
            "chapter_id": support.CHAPTER_ID,
            "revision_id": self.revision_id,
            "mode": "structural",
            "develop_concept": False,
            "require_concept_approval": False,
            "retry_budget": 1,
        }
        values.update(overrides)
        return StartWorkflow(**values)  # type: ignore[arg-type]

    def _graph(
        self,
        session: object,
        request: StartWorkflow,
        producers: Mapping[Stage, StubProducer],
    ) -> object:
        reader = SQLiteProjectStore.open_existing(
            self.workspace, FilesystemArtifactStore(self.workspace)
        )
        deps = StageDeps(
            request=request,
            reader=reader,
            effects=session.effect_store,  # type: ignore[attr-defined]
            producers=producers,
        )
        return build_chapter_graph(deps, session.checkpointer)  # type: ignore[attr-defined]

    def start(
        self,
        request: StartWorkflow,
        producers: Mapping[Stage, StubProducer] | None = None,
    ) -> dict[str, object]:
        with self.repository.open(initialize=True) as session:
            session.run_store.register(request)
            graph = self._graph(session, request, producers or default_stub_producers())
            graph.invoke(  # type: ignore[attr-defined]
                initialize_state(request),
                _config(request.run_id),
                durability="sync",
            )
            return _snapshot(graph, request.run_id)

    def resume(
        self,
        request: StartWorkflow,
        interrupt_id: str,
        decision: str,
        producers: Mapping[Stage, StubProducer] | None = None,
    ) -> dict[str, object]:
        with self.repository.open(initialize=False) as session:
            graph = self._graph(session, request, producers or default_stub_producers())
            graph.invoke(  # type: ignore[attr-defined]
                Command(resume={interrupt_id: {"decision": decision}}),
                _config(request.run_id),
                durability="sync",
            )
            return _snapshot(graph, request.run_id)

    def counts(self, run_id: UUID = RUN_ID) -> dict[str, int]:
        connection = sqlite3.connect(self.root / ".nemu" / "workflow-effects.sqlite3")
        try:
            rows = connection.execute(
                "SELECT stage, COUNT(*) FROM workflow_effect WHERE run_id = ? GROUP BY stage",
                (str(run_id),),
            ).fetchall()
        finally:
            connection.close()
        return {str(stage): int(count) for stage, count in rows}

    def receipt(self, run_id: UUID, stage: str) -> tuple[str, str, bytes]:
        connection = sqlite3.connect(self.root / ".nemu" / "workflow-effects.sqlite3")
        try:
            row = connection.execute(
                "SELECT artifact_id, payload_sha256, payload FROM workflow_effect "
                "WHERE run_id = ? AND stage = ?",
                (str(run_id), stage),
            ).fetchone()
        finally:
            connection.close()
        assert row is not None
        return str(row[0]), str(row[1]), bytes(row[2])

    def payload(self, run_id: UUID, stage: str) -> dict[str, object]:
        return json.loads(self.receipt(run_id, stage)[2])


def _config(run_id: UUID) -> dict[str, object]:
    return {
        "configurable": {"thread_id": str(run_id), "checkpoint_ns": ""},
        "recursion_limit": 64,
    }


def _snapshot(graph: object, run_id: UUID) -> dict[str, object]:
    snapshot = graph.get_state(_config(run_id))  # type: ignore[attr-defined]
    return {
        "values": dict(snapshot.values),
        "next": tuple(snapshot.next),
        "interrupts": tuple(snapshot.interrupts),
    }


def _interrupt_id(snapshot: dict[str, object]) -> str:
    interrupts = snapshot["interrupts"]
    assert isinstance(interrupts, tuple) and interrupts
    return str(interrupts[0].id)


class _Counted:
    def __init__(self, producer: StubProducer, counter: list[int]) -> None:
        self._producer = producer
        self._counter = counter

    def __call__(
        self,
        context: StageContext,
        inputs: tuple[Mapping[str, object], ...],
    ) -> Mapping[str, object]:
        self._counter[0] += 1
        return self._producer(context, inputs)


def _instrumented(
    base: Mapping[Stage, StubProducer],
) -> tuple[dict[Stage, StubProducer], dict[str, list[int]]]:
    counters = {stage: [0] for stage in base}
    producers: dict[Stage, StubProducer] = {
        stage: _Counted(producer, counters[stage]) for stage, producer in base.items()
    }
    return producers, counters


@pytest.mark.parametrize(
    ("mode", "concept", "approval"),
    [
        ("structural", False, False),
        ("structural", True, False),
        ("structural", True, True),
        ("comfyui", False, False),
        ("comfyui", True, False),
        ("comfyui", True, True),
    ],
)
def test_route_matrix(
    tmp_path: Path,
    mode: str,
    concept: bool,
    approval: bool,
) -> None:
    harness = _Harness(tmp_path)
    request = harness.request(
        mode=mode,
        develop_concept=concept,
        require_concept_approval=approval,
    )
    producers, counters = _instrumented(default_stub_producers())

    snapshot = harness.start(request, producers)
    if approval:
        assert snapshot["next"] == ("concept_approval",)
        assert snapshot["values"]["outcome"] == "running"
        snapshot = harness.resume(request, _interrupt_id(snapshot), "approve", producers)

    values = snapshot["values"]
    assert values["outcome"] == "completed"
    statuses = values["stage_statuses"]
    assert statuses["export"] == "done"
    assert statuses["concept"] == ("done" if concept else "skipped")
    assert statuses["concept_approval"] == ("done" if approval else "skipped")
    assert statuses["render"] == ("done" if mode == "comfyui" else "skipped")

    counts = harness.counts(request.run_id)
    assert counts.get("concept", 0) == (1 if concept else 0)
    assert counts.get("render", 0) == (1 if mode == "comfyui" else 0)
    assert counts.get("export", 0) == 1
    assert counters["concept"][0] == (1 if concept else 0)
    assert counters["render"][0] == (1 if mode == "comfyui" else 0)


def test_rejection_is_terminal_without_downstream_effects(tmp_path: Path) -> None:
    harness = _Harness(tmp_path)
    request = harness.request(
        mode="comfyui",
        develop_concept=True,
        require_concept_approval=True,
    )
    snapshot = harness.start(request)
    snapshot = harness.resume(request, _interrupt_id(snapshot), "reject")

    values = snapshot["values"]
    assert values["outcome"] == "rejected"
    assert values["stage_statuses"]["concept_approval"] == "rejected"
    assert values["stage_statuses"]["direction"] == "pending"
    counts = harness.counts(request.run_id)
    assert counts["concept"] == 1
    assert counts.get("direction", 0) == 0
    assert counts.get("render", 0) == 0
    assert counts.get("export", 0) == 0


def test_wrong_approval_and_unknown_states_fail_closed(tmp_path: Path) -> None:
    harness = _Harness(tmp_path)
    request = harness.request(develop_concept=True, require_concept_approval=True)
    snapshot = harness.start(request)
    interrupt_id = _interrupt_id(snapshot)
    assert interrupt_id

    snapshot = harness.resume(request, "not-the-interrupt", "approve")
    values = snapshot["values"]
    assert values["outcome"] == "failed"
    assert values["error_code"] == "invalid_data"
    assert harness.counts(request.run_id).get("direction", 0) == 0


def test_approval_route_requires_a_committed_decision() -> None:
    from langgraph.graph import END

    from nemu_graph.workflows.chapter_workflow import _approval_route

    request = StartWorkflow(
        run_id=UUID("d0000000-0000-4000-8000-0000000000bb"),
        project_id=support.PROJECT_ID,
        chapter_id=support.CHAPTER_ID,
        revision_id=UUID("b0000000-0000-4000-8000-000000000001"),
        develop_concept=True,
        require_concept_approval=True,
    )
    state = initialize_state(request)

    # Pending, skipped, and unknown approval states must not reach direction.
    assert _approval_route(state) == END
    for status in ("skipped", "retry_pending"):
        statuses = dict(state["stage_statuses"])
        statuses["concept_approval"] = status
        assert _approval_route({**state, "stage_statuses": statuses}) == (
            "concept_approval" if status == "retry_pending" else END
        )

    approved = dict(state["stage_statuses"])
    approved["concept_approval"] = "done"
    assert _approval_route({**state, "stage_statuses": approved}) == "direction"

    rejected = dict(state["stage_statuses"])
    rejected["concept_approval"] = "rejected"
    assert _approval_route({**state, "stage_statuses": rejected, "outcome": "rejected"}) == END


def test_missing_prerequisite_artifact_halts_without_downstream_effects(
    tmp_path: Path,
) -> None:
    harness = _Harness(tmp_path)
    request = harness.request()
    reader = SQLiteProjectStore.open_existing(
        harness.workspace, FilesystemArtifactStore(harness.workspace)
    )

    with harness.repository.open(initialize=True) as session:
        session.run_store.register(request)
        deps = StageDeps(
            request=request,
            reader=reader,
            effects=session.effect_store,
            producers=default_stub_producers(),
        )
        nodes = StageNodes(deps)
        state = initialize_state(request)
        statuses = dict(state["stage_statuses"])
        for stage in ("load", "script_parse", "narrative_plan", "continuity"):
            statuses[stage] = "done"

        # `continuity` is marked done but its artifact pointer is absent.
        update = nodes.node("direction")({**state, "stage_statuses": statuses})

        assert update["outcome"] == "failed"
        assert update["error_code"] == "invalid_data"
        assert update["stage_statuses"]["direction"] == "failed"
        assert not session.effect_store.has_receipts(request.run_id)

    assert harness.counts(request.run_id) == {}


@pytest.mark.parametrize(("budget", "attempts"), [(0, 1), (1, 2)])
def test_retry_budget_is_bounded_and_never_negative(
    tmp_path: Path, budget: int, attempts: int
) -> None:
    harness = _Harness(tmp_path)
    request = harness.request(retry_budget=budget)
    calls = [0]

    def failing(
        context: StageContext,
        inputs: tuple[Mapping[str, object], ...],
    ) -> Mapping[str, object]:
        del context, inputs
        calls[0] += 1
        raise RetryableStageError()

    producers = dict(default_stub_producers())
    producers["narrative_plan"] = failing

    snapshot = harness.start(request, producers)
    values = snapshot["values"]
    assert values["outcome"] == "failed"
    assert values["error_code"] == "retry_exhausted"
    assert values["retries_remaining"] == 0
    assert values["stage_statuses"]["narrative_plan"] == "failed"
    assert calls[0] == attempts
    assert harness.counts(request.run_id) == {"script_parse": 1}


def test_known_failure_is_sanitized_and_prevents_export(tmp_path: Path) -> None:
    harness = _Harness(tmp_path)
    request = harness.request()

    def fatal(
        context: StageContext,
        inputs: tuple[Mapping[str, object], ...],
    ) -> Mapping[str, object]:
        del context, inputs
        raise NemuError("safe domain failure")

    producers = dict(default_stub_producers())
    producers["direction"] = fatal
    snapshot = harness.start(request, producers)
    values = snapshot["values"]
    assert values["outcome"] == "failed"
    assert values["error_code"] == "nemu_error"
    assert harness.counts(request.run_id).get("export", 0) == 0


def test_unexpected_producer_failure_persists_only_sanitized_text(
    tmp_path: Path,
) -> None:
    harness = _Harness(tmp_path)
    request = harness.request()
    sentinel = "DO-NOT-PERSIST-7f3a"

    def broken(
        context: StageContext,
        inputs: tuple[Mapping[str, object], ...],
    ) -> Mapping[str, object]:
        del context, inputs
        raise RuntimeError(sentinel)

    producers = dict(default_stub_producers())
    producers["continuity"] = broken

    with pytest.raises(WorkflowInterruptedError):
        harness.start(request, producers)

    for name in ("workflow-checkpoints.sqlite3", "workflow-effects.sqlite3"):
        data = (harness.root / ".nemu" / name).read_bytes()
        assert sentinel.encode() not in data
    effects = harness.counts(request.run_id)
    assert effects.get("direction", 0) == 0


def test_unexpected_failure_sanitizes_pending_error_and_recovers(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    harness = _Harness(tmp_path)
    request = harness.request()
    sentinel = "DO-NOT-PERSIST-9c1b"

    def broken(
        context: StageContext,
        inputs: tuple[Mapping[str, object], ...],
    ) -> Mapping[str, object]:
        del context, inputs
        raise RuntimeError(sentinel)

    producers = dict(default_stub_producers())
    producers["continuity"] = broken

    with pytest.raises(WorkflowInterruptedError):
        harness.start(request, producers)
    assert sentinel not in caplog.text

    with harness.repository.open(initialize=False) as session:
        graph = harness._graph(session, request, default_stub_producers())
        snapshot = graph.get_state(_config(request.run_id))
        errors = [str(task.error) for task in snapshot.tasks if task.error is not None]
        assert errors
        assert all(sentinel not in error for error in errors)
        assert any("workflow interrupted" in error for error in errors)

        graph.invoke(None, _config(request.run_id), durability="sync")
        final = _snapshot(graph, request.run_id)

    assert final["values"]["outcome"] == "completed"
    counts = harness.counts(request.run_id)
    assert counts.get("continuity") == 1
    assert counts.get("export") == 1


def test_committed_effect_is_reused_without_recomputing(tmp_path: Path) -> None:
    harness = _Harness(tmp_path)
    request = harness.request(mode="comfyui")
    producers, counters = _instrumented(default_stub_producers())

    harness.start(request, producers)
    first_render = harness.receipt(request.run_id, "render")
    assert counters["render"][0] == 1

    # Replaying the same registered run must reuse committed effects.
    harness.start(request, producers)
    assert counters["render"][0] == 1
    assert harness.receipt(request.run_id, "render") == first_render


def test_checkpoint_values_contain_only_bounded_fields(tmp_path: Path) -> None:
    harness = _Harness(tmp_path)
    request = harness.request(mode="comfyui", develop_concept=True)
    snapshot = harness.start(request)
    values = snapshot["values"]

    assert set(values) == {
        "schema_version",
        "project_id",
        "chapter_id",
        "revision_id",
        "mode",
        "develop_concept",
        "require_concept_approval",
        "stage_statuses",
        "artifact_refs",
        "warning_codes",
        "retries_remaining",
        "outcome",
        "error_code",
    }
    for pointer in values["artifact_refs"].values():
        assert set(pointer) == {"artifact_id", "revision_id"}
    assert "chapter_title" not in values
    assert all(len(code) <= 32 for code in values["warning_codes"])


@pytest.mark.parametrize(
    ("mode", "concept"),
    [
        ("structural", False),
        ("structural", True),
        ("comfyui", False),
        ("comfyui", True),
    ],
)
def test_downstream_effects_bind_selected_upstream_receipts(
    tmp_path: Path, mode: str, concept: bool
) -> None:
    harness = _Harness(tmp_path)
    request = harness.request(mode=mode, develop_concept=concept)
    harness.start(request)

    counts = harness.counts(request.run_id)
    artifacts = {
        stage: harness.receipt(request.run_id, stage)[0]
        for stage in ("continuity", "concept", "layout", "render")
        if stage in counts
    }

    expected_direction = [artifacts["continuity"]]
    if concept:
        expected_direction.append(artifacts["concept"])
    assert harness.payload(request.run_id, "direction")["upstream"] == expected_direction

    expected_compose = [artifacts["layout"]]
    if mode == "comfyui":
        expected_compose.append(artifacts["render"])
    assert harness.payload(request.run_id, "compose")["upstream"] == expected_compose


def test_historical_v1_revision_loads_and_bytes_survive(tmp_path: Path) -> None:
    from test_project_fixture import _historical_v1_state

    workspace = support.fixture_workspace(tmp_path)
    manifest_bytes, storyboard_bytes, revision_id = _historical_v1_state(workspace)
    artifacts = FilesystemArtifactStore(workspace)
    store = SQLiteProjectStore.open(workspace, artifacts)
    revision = store.load_project_revision(revision_id)
    chapter_id = revision.project.chapters[0].id

    repository = WorkflowRuntimeRepository(workspace.root)
    request = StartWorkflow(
        run_id=RUN_ID,
        project_id=support.PROJECT_ID,
        chapter_id=chapter_id,
        revision_id=revision_id,
    )
    with repository.open(initialize=True) as session:
        session.run_store.register(request)
        reader = SQLiteProjectStore.open_existing(workspace, artifacts)
        deps = StageDeps(
            request=request,
            reader=reader,
            effects=session.effect_store,
            producers=default_stub_producers(),
        )
        graph = build_chapter_graph(deps, session.checkpointer)
        graph.invoke(
            initialize_state(request),
            _config(request.run_id),
            durability="sync",
        )
        values = graph.get_state(_config(request.run_id)).values
        assert values["outcome"] == "completed"

    directory = workspace.root / "storyboard" / "revisions" / str(revision_id)
    assert (directory / "manifest.json").read_bytes() == manifest_bytes
    assert (directory / "storyboard.json").read_bytes() == storyboard_bytes
    assert hashlib.sha256(storyboard_bytes).hexdigest() == revision.manifest.storyboard_sha256


def _structured_request(harness: _Harness, **overrides: object) -> StartWorkflow:
    values: dict[str, object] = {
        "run_id": RUN_ID,
        "project_id": support.PROJECT_ID,
        "chapter_id": support.CHAPTER_ID,
        "revision_id": harness.revision_id,
        "mode": "structural",
        "generation_mode": "structured",
    }
    values.update(overrides)
    return StartWorkflow(**values)  # type: ignore[arg-type]


def test_structured_stages_run_through_the_normal_chapter_graph(tmp_path: Path) -> None:
    from nemu_graph.integrations.fixtures import FixtureLLMProvider
    from nemu_graph.transport.workflow_runtime import open_workflow_service

    harness = _Harness(tmp_path)
    provider = FixtureLLMProvider(factory=support.structured_reply_factory)
    service = open_workflow_service(
        harness.root, provider_factory=lambda: provider, provider_backend="fixture"
    )
    request = _structured_request(harness)

    status = service.start(request)

    assert status.status == "completed"
    assert provider.call_count == 3
    assert harness.counts(RUN_ID).get("script_parse") == 1
    assert harness.counts(RUN_ID).get("narrative_plan") == 1
    assert harness.counts(RUN_ID).get("continuity") == 1
    for stage in ("script_parse", "narrative_plan", "continuity"):
        payload = harness.payload(RUN_ID, stage)
        assert payload["schema_version"] == 2
        assert payload["kind"] == "structured_v1"
        assert payload["generation"]["contract_version"] == 1
        assert payload["output"]["schema_version"] == 1
        assert payload["run_id"] == str(RUN_ID)


def test_structured_explicit_script_route_completes_end_to_end(tmp_path: Path) -> None:
    from nemu_graph.integrations.fixtures import FixtureLLMProvider
    from nemu_graph.transport.workflow_runtime import open_workflow_service

    harness = _Harness(tmp_path)
    script = harness.root / "scripts" / "chapter.txt"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_bytes(
        (Path(__file__).resolve().parent / "fixtures" / "chapter-script.txt").read_bytes()
    )
    provider = FixtureLLMProvider(factory=support.structured_reply_factory)
    service = open_workflow_service(
        harness.root, provider_factory=lambda: provider, provider_backend="fixture"
    )
    request = _structured_request(harness)

    status = service.start(request, script_path="scripts/chapter.txt")

    assert status.status == "completed"
    assert provider.call_count == 3
    script_payload = harness.payload(RUN_ID, "script_parse")
    scenes = script_payload["output"]["scenes"]
    assert len(scenes) == 3
    assert "Aoi" in scenes[0]["intent"]
    usage = service.usage(RUN_ID).to_dict()
    assert [row["disposition"] for row in usage["stages"]] == [
        "completed",
        "completed",
        "completed",
    ]


def test_changed_script_is_rejected_before_dispatch(tmp_path: Path) -> None:
    from nemu_graph.integrations.fixtures import FixtureLLMProvider
    from nemu_graph.services.generation_gateway import GenerationPolicy
    from nemu_graph.transport.workflow_runtime import open_workflow_service

    harness = _Harness(tmp_path)
    script = harness.root / "scripts" / "chapter.txt"
    script.parent.mkdir(parents=True, exist_ok=True)
    original = b"Aoi waits at the rain-soaked bus stop.\n"
    script.write_bytes(original)
    request = _structured_request(harness)
    policy = GenerationPolicy(
        backend="fixture",
        model="fixture-model",
        input_token_ceiling=4096,
        output_token_ceiling=256,
        stage_timeout_seconds=30.0,
        request_limit_per_minute=100,
        token_limit_per_minute=1_000_000,
        repair_credits=1,
        throttle_credits=1,
    )
    binding = GenerationBinding(
        run_id=RUN_ID,
        generation_mode="structured",
        source_kind="script",
        source_sha256=support.sha256(original),
        policy_fingerprint=policy.fingerprint(),
        policy_json=policy.to_json(),
    )
    with harness.repository.open(initialize=True, migrate=True) as session:
        session.run_store.register(request, binding=binding)

    script.write_bytes(b"Aoi boards the bus instead.\n")
    provider = FixtureLLMProvider(factory=support.structured_reply_factory)
    service = open_workflow_service(
        harness.root, provider_factory=lambda: provider, provider_backend="fixture"
    )

    status = service.resume(RUN_ID, ContinueRun(), script_path="scripts/chapter.txt")

    assert status.status == "failed"
    assert status.error_code == "invalid_data"
    assert provider.call_count == 0


def test_structured_cache_reuse_across_runs_skips_dispatch(tmp_path: Path) -> None:
    from nemu_graph.integrations.fixtures import FixtureLLMProvider
    from nemu_graph.transport.workflow_runtime import open_workflow_service

    harness = _Harness(tmp_path)
    provider = FixtureLLMProvider(factory=support.structured_reply_factory)
    service = open_workflow_service(
        harness.root, provider_factory=lambda: provider, provider_backend="fixture"
    )
    second_run = UUID("d0000000-0000-4000-8000-0000000000aa")

    first = service.start(_structured_request(harness))
    assert first.status == "completed"
    assert provider.call_count == 3

    second = service.start(_structured_request(harness, run_id=second_run))
    assert second.status == "completed"
    assert provider.call_count == 3
    usage = service.usage(second_run).to_dict()
    assert [row["disposition"] for row in usage["stages"]] == [
        "cache_hit",
        "cache_hit",
        "cache_hit",
    ]
    assert [row["estimated_cost_usd"] for row in usage["stages"]] == ["0", "0", "0"]
    counts = harness.counts(second_run)
    assert counts["script_parse"] == 1
    assert counts["narrative_plan"] == 1
    assert counts["continuity"] == 1


def test_structured_with_approval_and_render_keeps_route_semantics(tmp_path: Path) -> None:
    from nemu_graph.integrations.fixtures import FixtureLLMProvider
    from nemu_graph.transport.workflow_runtime import open_workflow_service

    harness = _Harness(tmp_path)
    provider = FixtureLLMProvider(factory=support.structured_reply_factory)
    service = open_workflow_service(
        harness.root, provider_factory=lambda: provider, provider_backend="fixture"
    )
    request = _structured_request(
        harness,
        mode="comfyui",
        develop_concept=True,
        require_concept_approval=True,
    )

    paused = service.start(request)
    assert paused.status == "interrupted"
    assert paused.approval is not None
    assert provider.call_count == 3

    completed = service.resume(
        RUN_ID,
        ApprovalResume(
            interrupt_id=paused.approval.interrupt_id,
            decision="approve",
        ),
    )
    assert completed.status == "completed"
    assert provider.call_count == 3
    assert harness.counts(RUN_ID).get("render") == 1


def test_structured_binding_and_progress_fail_closed(tmp_path: Path) -> None:
    from nemu_graph.services.generation_gateway import GenerationPolicy
    from nemu_graph.services.workflow_effects import GenerationBinding
    from nemu_graph.transport.workflow_runtime import open_workflow_service

    harness = _Harness(tmp_path)
    request = _structured_request(harness)
    with harness.repository.open(initialize=True) as session:
        session.run_store.register(request)

    service = open_workflow_service(harness.root)
    with pytest.raises(StorageError):
        service.status(RUN_ID)

    policy = GenerationPolicy(
        backend="fixture",
        model="fixture-model",
        input_token_ceiling=4096,
        output_token_ceiling=256,
        stage_timeout_seconds=30.0,
        request_limit_per_minute=100,
        token_limit_per_minute=1_000_000,
        repair_credits=1,
        throttle_credits=1,
    )
    binding = GenerationBinding(
        run_id=RUN_ID,
        generation_mode="structured",
        source_kind="revision",
        source_sha256="a" * 64,
        policy_fingerprint=policy.fingerprint(),
        policy_json=policy.to_json(),
    )
    with harness.repository.open(initialize=True) as session:
        session.generation_store.bind(binding)

    ready = service.status(RUN_ID)
    assert ready.status == "ready"

    with harness.repository.open(initialize=False) as session:
        session.generation_store.reserve_attempt(
            AttemptRecord(
                effect_key="c" * 64,
                attempt_number=1,
                run_id=RUN_ID,
                stage="script_parse",
                variant="primary",
                request_sha256="d" * 64,
                reserved_input_tokens=10,
                reserved_output_tokens=10,
                started_at="2026-11-30T10:00:00+00:00",
            )
        )

    with pytest.raises(StorageError):
        service.status(RUN_ID)
    with pytest.raises(StorageError):
        service.resume(RUN_ID, ContinueRun())


def test_completed_structured_run_replays_without_provider_or_settings(tmp_path: Path) -> None:
    from nemu_graph.integrations.fixtures import FixtureLLMProvider
    from nemu_graph.transport.workflow_runtime import open_workflow_service

    harness = _Harness(tmp_path)
    provider = FixtureLLMProvider(factory=support.structured_reply_factory)
    service = open_workflow_service(
        harness.root, provider_factory=lambda: provider, provider_backend="fixture"
    )
    request = _structured_request(harness)
    assert service.start(request).status == "completed"

    def exploding():  # pragma: no cover - must not be called
        raise AssertionError("completed replay must not build a provider")

    replay = open_workflow_service(
        harness.root, provider_factory=exploding, provider_backend="fixture"
    )
    assert replay.status(RUN_ID).status == "completed"
    assert replay.start(request).status == "completed"
    assert replay.usage(RUN_ID).generation_mode == "structured"


def test_duplicate_structured_start_needs_no_settings_or_script(tmp_path: Path) -> None:
    from nemu_graph.integrations.fixtures import FixtureLLMProvider
    from nemu_graph.transport.workflow_runtime import open_workflow_service

    harness = _Harness(tmp_path)
    provider = FixtureLLMProvider(factory=support.structured_reply_factory)
    service = open_workflow_service(
        harness.root, provider_factory=lambda: provider, provider_backend="fixture"
    )
    request = _structured_request(harness)
    assert service.start(request).status == "completed"

    # No provider factory, no env file, and the provider is disabled by default.
    bare = open_workflow_service(harness.root)
    assert bare.start(request).status == "completed"
    assert provider.call_count == 3
