"""Workflow service admission, projection, and offline assembly coverage."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from uuid import UUID

import pytest
import support

from nemu_graph.errors import (
    InvalidDataError,
    NotFoundError,
    StorageError,
    WorkflowBusyError,
    WorkflowConflictError,
)
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
from nemu_graph.services.workflow_runs import (
    ApprovalResume,
    ContinueRun,
    StartWorkflow,
)
from nemu_graph.transport.workflow_runtime import open_workflow_service

RUN_ID = UUID("d0000000-0000-4000-8000-000000000001")
OTHER_RUN = UUID("d0000000-0000-4000-8000-000000000002")


def _request(revision_id: UUID, **overrides: object) -> StartWorkflow:
    values: dict[str, object] = {
        "run_id": RUN_ID,
        "project_id": support.PROJECT_ID,
        "chapter_id": support.CHAPTER_ID,
        "revision_id": revision_id,
        "mode": "structural",
        "develop_concept": False,
        "require_concept_approval": False,
        "retry_budget": 1,
    }
    values.update(overrides)
    return StartWorkflow(**values)  # type: ignore[arg-type]


def _published(tmp_path: Path) -> tuple[Path, UUID]:
    workspace, revision_id = support.publish_example_project(tmp_path)
    return workspace.root, revision_id


def test_start_is_idempotent_and_conflicts_on_changed_inputs(tmp_path: Path) -> None:
    root, revision_id = _published(tmp_path)
    service = open_workflow_service(root)
    request = _request(revision_id)

    first = service.start(request)
    second = service.start(request)
    assert first.status == second.status == "completed"
    assert first.artifact_refs == second.artifact_refs

    changed = _request(revision_id, retry_budget=2)
    with pytest.raises(WorkflowConflictError):
        service.start(changed)


def test_unknown_and_foreign_runs_are_not_found(tmp_path: Path) -> None:
    root, revision_id = _published(tmp_path)
    service = open_workflow_service(root)
    with pytest.raises(NotFoundError):
        service.status(OTHER_RUN)
    with pytest.raises(NotFoundError):
        service.resume(OTHER_RUN, ContinueRun())

    other_root, other_revision = _published(tmp_path / "other")
    other = open_workflow_service(other_root)
    other.start(_request(other_revision))
    with pytest.raises(NotFoundError):
        service.status(RUN_ID)


def test_registered_without_checkpoint_is_ready_and_continues(tmp_path: Path) -> None:
    root, revision_id = _published(tmp_path)
    request = _request(revision_id)
    repository = WorkflowRuntimeRepository(root)
    with repository.open(initialize=True) as session:
        session.run_store.register(request)

    service = open_workflow_service(root)
    ready = service.status(RUN_ID)
    assert ready.status == "ready"
    assert ready.next_stages == ()
    assert ready.stage_statuses["load"] == "pending"

    completed = service.resume(RUN_ID, ContinueRun())
    assert completed.status == "completed"


def test_receipts_without_checkpoint_fail_closed(tmp_path: Path) -> None:
    root, revision_id = _published(tmp_path)
    request = _request(revision_id)
    repository = WorkflowRuntimeRepository(root)
    with repository.open(initialize=True) as session:
        session.run_store.register(request)
        import hashlib

        from nemu_graph.services.workflow_effects import (
            EffectReceipt,
            canonical_json_bytes,
            compute_effect_key,
            derive_artifact_id,
        )

        key = compute_effect_key(
            request,
            "script_parse",
            storyboard_sha256="a" * 64,
            upstream=(),
        )
        payload = canonical_json_bytes({"stage": "script_parse", "schema_version": 1})
        session.effect_store.put(
            EffectReceipt(
                effect_key=key,
                artifact_id=derive_artifact_id(key),
                run_id=RUN_ID,
                revision_id=revision_id,
                stage="script_parse",
                payload_sha256=hashlib.sha256(payload).hexdigest(),
                payload=payload,
            )
        )

    service = open_workflow_service(root)
    with pytest.raises(StorageError):
        service.status(RUN_ID)
    with pytest.raises(StorageError):
        service.resume(RUN_ID, ContinueRun())


def test_approval_admission_is_exact_and_single_use(tmp_path: Path) -> None:
    root, revision_id = _published(tmp_path)
    service = open_workflow_service(root)
    request = _request(
        revision_id,
        mode="comfyui",
        develop_concept=True,
        require_concept_approval=True,
    )
    paused = service.start(request)
    assert paused.status == "interrupted"
    assert paused.approval is not None
    interrupt_id = paused.approval.interrupt_id

    with pytest.raises(WorkflowConflictError):
        service.resume(RUN_ID, ContinueRun())
    with pytest.raises(WorkflowConflictError):
        service.resume(RUN_ID, ApprovalResume("wrong-id", "approve"))
    with pytest.raises(InvalidDataError):
        ApprovalResume(interrupt_id, "maybe")  # type: ignore[arg-type]

    completed = service.resume(RUN_ID, ApprovalResume(interrupt_id, "approve"))
    assert completed.status == "completed"
    with pytest.raises(WorkflowConflictError):
        service.resume(RUN_ID, ApprovalResume(interrupt_id, "approve"))
    with pytest.raises(WorkflowConflictError):
        service.resume(RUN_ID, ContinueRun())


def test_status_history_is_bounded_and_latest_first(tmp_path: Path) -> None:
    root, revision_id = _published(tmp_path)
    service = open_workflow_service(root)
    request = _request(revision_id)
    service.start(request)

    status = service.status(RUN_ID, history_limit=3)
    assert 0 < len(status.history) <= 3
    assert status.history[0].checkpoint_id
    assert all(entry.next_stages or entry.status for entry in status.history)

    with pytest.raises(InvalidDataError):
        service.status(RUN_ID, history_limit=21)
    with pytest.raises(InvalidDataError):
        service.status(RUN_ID, history_limit=True)  # type: ignore[arg-type]


def test_gate_contention_surfaces_as_busy(tmp_path: Path) -> None:
    root, revision_id = _published(tmp_path)
    service = open_workflow_service(root)
    service.start(_request(revision_id))
    repository = WorkflowRuntimeRepository(root)
    with repository.open(initialize=False):
        with pytest.raises(WorkflowBusyError):
            service.status(RUN_ID)


def test_project_binding_is_validated_before_storage(tmp_path: Path) -> None:
    root, revision_id = _published(tmp_path)
    service = open_workflow_service(root)
    wrong = _request(revision_id, project_id=UUID("99999999-9999-4999-8999-999999999999"))
    with pytest.raises(InvalidDataError):
        service.start(wrong)
    assert not (root / ".nemu" / "workflow-gate.sqlite3").exists()


def test_inherited_tracing_is_suppressed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, revision_id = _published(tmp_path)
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "sk-synthetic-test")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")

    import langchain_core.tracers.langchain as tracer_module

    def tripwire(*args: object, **kwargs: object) -> None:
        raise AssertionError("workflow runs must not attach a remote tracer")

    monkeypatch.setattr(tracer_module.LangChainTracer, "__init__", tripwire)
    service = open_workflow_service(root)
    paused = service.start(
        _request(
            revision_id,
            mode="comfyui",
            develop_concept=True,
            require_concept_approval=True,
        )
    )
    assert paused.status == "interrupted"
    assert paused.approval is not None
    resumed = service.resume(
        RUN_ID,
        ApprovalResume(interrupt_id=paused.approval.interrupt_id, decision="approve"),
    )
    assert resumed.status == "completed"
    assert service.status(RUN_ID).status == "completed"


def test_structured_start_suppresses_inherited_remote_tracing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nemu_graph.integrations.fixtures import FixtureLLMProvider

    root, revision_id = _published(tmp_path)
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "sk-synthetic-test")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")

    import langchain_core.tracers.langchain as tracer_module

    def tripwire(*args: object, **kwargs: object) -> None:
        raise AssertionError("structured runs must not attach a remote tracer")

    monkeypatch.setattr(tracer_module.LangChainTracer, "__init__", tripwire)
    provider = FixtureLLMProvider(factory=support.structured_reply_factory)
    service = open_workflow_service(
        root, provider_factory=lambda: provider, provider_backend="fixture"
    )
    request = _request(
        revision_id,
        mode="comfyui",
        develop_concept=True,
        require_concept_approval=True,
        generation_mode="structured",
    )
    paused = service.start(request)
    assert paused.status == "interrupted"
    assert paused.approval is not None
    assert provider.call_count == 3
    resumed = service.resume(
        RUN_ID,
        ApprovalResume(interrupt_id=paused.approval.interrupt_id, decision="approve"),
    )
    assert resumed.status == "completed"
    assert provider.call_count == 3
    assert service.usage(RUN_ID).generation_mode == "structured"


def test_checkpoint_database_carries_no_effect_payloads(tmp_path: Path) -> None:
    root, revision_id = _published(tmp_path)
    service = open_workflow_service(root)
    service.start(_request(revision_id, mode="comfyui"))

    effects = sqlite3.connect(root / ".nemu" / "workflow-effects.sqlite3")
    try:
        payload = bytes(
            effects.execute("SELECT payload FROM workflow_effect LIMIT 1").fetchone()[0]
        )
    finally:
        effects.close()
    checkpoint_bytes = (root / ".nemu" / "workflow-checkpoints.sqlite3").read_bytes()
    assert b'"marker"' not in checkpoint_bytes
    assert b"chapter_title" not in checkpoint_bytes
    assert payload


def test_v1_runtime_database_remains_readable_and_resumable(tmp_path: Path) -> None:
    root, revision_id = _published(tmp_path)
    request = _request(revision_id)
    service = open_workflow_service(root)
    assert service.start(request).status == "completed"

    effects_path = root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects_path)
    try:
        for table in (
            "workflow_generation_stage_start",
            "workflow_generation_attempt",
            "workflow_generation_result",
            "workflow_generation_cache",
            "workflow_generation_binding",
        ):
            connection.execute(f"DROP TABLE {table}")
        connection.execute("PRAGMA user_version = 1")
        connection.commit()
    finally:
        connection.close()

    reopened = open_workflow_service(root)
    assert reopened.status(RUN_ID).status == "completed"
    assert reopened.usage(RUN_ID).generation_mode is None
    assert reopened.start(request).status == "completed"
    assert reopened.status(RUN_ID).status == "completed"
    assert reopened.usage(RUN_ID).generation_mode is None


def test_v2_prior_layout_database_resumes_without_rewriting_artifacts(tmp_path: Path) -> None:
    root, revision_id = _published(tmp_path)
    service = open_workflow_service(root)
    request = _request(revision_id)
    assert service.start(request).status == "completed"
    before = {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in (root / "storyboard").rglob("*")
        if path.is_file()
    }

    effects_path = root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects_path)
    try:
        connection.execute("DROP TABLE workflow_generation_stage_start")
        connection.execute("ALTER TABLE workflow_generation_result DROP COLUMN cache_lookup_ms")
        connection.execute("ALTER TABLE workflow_generation_result DROP COLUMN elapsed_ms")
        connection.execute("PRAGMA user_version = 2")
        connection.commit()
    finally:
        connection.close()

    reopened = open_workflow_service(root)
    assert reopened.status(RUN_ID).status == "completed"
    assert reopened.usage(RUN_ID).generation_mode == "offline"
    assert reopened.start(request).status == "completed"

    after = {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in (root / "storyboard").rglob("*")
        if path.is_file()
    }
    assert before == after


def test_pending_v1_layout_resumes_after_approval_pause(tmp_path: Path) -> None:
    root, revision_id = _published(tmp_path)
    request = _request(revision_id, develop_concept=True, require_concept_approval=True)
    service = open_workflow_service(root)
    paused = service.start(request)
    assert paused.status == "interrupted"
    assert paused.approval is not None

    effects_path = root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects_path)
    try:
        for table in (
            "workflow_generation_stage_start",
            "workflow_generation_attempt",
            "workflow_generation_result",
            "workflow_generation_cache",
            "workflow_generation_binding",
        ):
            connection.execute(f"DROP TABLE {table}")
        connection.execute("PRAGMA user_version = 1")
        connection.commit()
    finally:
        connection.close()

    reopened = open_workflow_service(root)
    assert reopened.status(RUN_ID).status == "interrupted"
    assert reopened.usage(RUN_ID).generation_mode is None

    completed = reopened.resume(
        RUN_ID,
        ApprovalResume(
            interrupt_id=paused.approval.interrupt_id,
            decision="approve",
        ),
    )
    assert completed.status == "completed"
    assert reopened.usage(RUN_ID).generation_mode is None


def test_cold_resume_rejects_provider_policy_drift_before_dispatch(tmp_path: Path) -> None:
    from nemu_graph.domain.execution import ExecutionControl
    from nemu_graph.errors import GenerationConfigError
    from nemu_graph.generation.models import ChatMessage, StructuredLLMRequest
    from nemu_graph.settings import load_settings
    from nemu_graph.transport.workflow_runtime import _LazyProvider, policy_from_settings

    env_file = tmp_path / "provider.env"
    env_file.write_text(
        "NEMU_LLM_PROVIDER=deepseek\n"
        "NEMU_DEEPSEEK_API_KEY=sk-synthetic-test\n"
        "NEMU_DEEPSEEK_BASE_URL=https://api.example.invalid/v1\n"
        "NEMU_DEEPSEEK_MODEL=other-model\n",
        encoding="utf-8",
    )
    stored = policy_from_settings(load_settings(), backend="deepseek")
    request = StructuredLLMRequest(
        messages=(ChatMessage(role="user", content="bounded"),),
        model="deepseek-flash",
        max_output_tokens=64,
    )
    provider = _LazyProvider(env_file, None, "deepseek", stored)
    with pytest.raises(GenerationConfigError):
        provider.generate_structured(request, ExecutionControl())


def test_policy_from_settings_binds_thinking_and_stage_output_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nemu_graph.settings import load_settings
    from nemu_graph.transport.workflow_runtime import policy_from_settings

    monkeypatch.setenv("NEMU_DEEPSEEK_THINKING_MODE", "enabled")
    monkeypatch.setenv(
        "NEMU_GENERATION_STAGE_OUTPUT_TOKEN_CEILINGS",
        '{"narrative_plan":8192,"continuity":512}',
    )

    policy = policy_from_settings(load_settings(), backend="deepseek")

    assert policy.thinking_mode == "enabled"
    assert policy.output_token_limit("narrative_plan") == 8192
    assert policy.output_token_limit("continuity") == 512
    assert policy.output_token_limit("unknown") == policy.output_token_ceiling
