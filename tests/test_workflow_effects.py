"""Effect identity, durability, and runtime-storage bootstrap coverage."""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest

from nemu_graph.errors import NotFoundError, StorageError, WorkflowBusyError
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
from nemu_graph.services.workflow_effects import (
    EffectReceipt,
    UpstreamRef,
    canonical_json_bytes,
    compute_effect_key,
    derive_artifact_id,
)
from nemu_graph.services.workflow_runs import StartWorkflow

RUN_ID = UUID("d0000000-0000-4000-8000-000000000001")
PROJECT_ID = UUID("11111111-1111-4111-8111-111111111111")
CHAPTER_ID = UUID("10000000-0000-4000-8000-000000000001")
REVISION_ID = UUID("b0000000-0000-4000-8000-000000000001")
DIGEST = "a" * 64


def _request(**overrides: object) -> StartWorkflow:
    values: dict[str, object] = {
        "run_id": RUN_ID,
        "project_id": PROJECT_ID,
        "chapter_id": CHAPTER_ID,
        "revision_id": REVISION_ID,
        "mode": "structural",
        "develop_concept": True,
        "require_concept_approval": True,
        "retry_budget": 1,
    }
    values.update(overrides)
    return StartWorkflow(**values)  # type: ignore[arg-type]


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    return root


def _receipt(
    request: StartWorkflow,
    stage: str = "concept",
    upstream: tuple[UpstreamRef, ...] = (),
    payload: dict[str, object] | None = None,
) -> EffectReceipt:
    key = compute_effect_key(
        request,
        stage,  # type: ignore[arg-type]
        storyboard_sha256=DIGEST,
        upstream=upstream,
    )
    body = canonical_json_bytes(payload or {"stage": stage, "schema_version": 1})
    return EffectReceipt(
        effect_key=key,
        artifact_id=derive_artifact_id(key),
        run_id=request.run_id,
        revision_id=request.revision_id,
        stage=stage,  # type: ignore[arg-type]
        payload_sha256=hashlib.sha256(body).hexdigest(),
        payload=body,
    )


def test_effect_key_matches_a_golden_v1_digest() -> None:
    """A literal digest proves replay is not just re-running the live builder."""

    request = StartWorkflow(
        run_id=RUN_ID,
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        revision_id=REVISION_ID,
    )
    assert (
        compute_effect_key(
            request,
            "script_parse",
            storyboard_sha256=DIGEST,
            upstream=(),
        )
        == "949fc25a001ec736eccbc3a8e5953bc8a2539c26ca713285eb82d1ab7ba0d91e"
    )


def test_effect_key_is_stable_across_attempts_and_reopen(tmp_path: Path) -> None:
    request = _request()
    upstream = (
        UpstreamRef(
            artifact_id="00000000-0000-4000-8000-000000000010",
            revision_id=str(REVISION_ID),
            payload_sha256="b" * 64,
        ),
    )
    first = _receipt(request, upstream=upstream)
    second = _receipt(request, upstream=upstream)
    assert first.effect_key == second.effect_key

    repository = WorkflowRuntimeRepository(_root(tmp_path))
    with repository.open(initialize=True) as session:
        session.run_store.register(request)
        stored = session.effect_store.put(first)
        assert stored == first
    with repository.open(initialize=False) as session:
        assert session.effect_store.get_by_key(first.effect_key) == first
        assert session.effect_store.get_by_artifact(RUN_ID, REVISION_ID, first.artifact_id) == first


def test_effect_key_changes_with_run_and_inputs() -> None:
    base = _request()
    other_run = _request(run_id=UUID("d0000000-0000-4000-8000-000000000002"))
    other_revision = _request(revision_id=UUID("b0000000-0000-4000-8000-000000000002"))
    visual = _request(mode="comfyui")

    keys = {
        compute_effect_key(base, "concept", storyboard_sha256=DIGEST, upstream=()),
        compute_effect_key(other_run, "concept", storyboard_sha256=DIGEST, upstream=()),
        compute_effect_key(other_revision, "concept", storyboard_sha256=DIGEST, upstream=()),
        compute_effect_key(visual, "concept", storyboard_sha256=DIGEST, upstream=()),
        compute_effect_key(base, "layout", storyboard_sha256=DIGEST, upstream=()),
        compute_effect_key(base, "concept", storyboard_sha256="c" * 64, upstream=()),
    }
    assert len(keys) == 6


def test_duplicate_and_conflicting_receipts_are_rejected(tmp_path: Path) -> None:
    request = _request()
    repository = WorkflowRuntimeRepository(_root(tmp_path))
    receipt = _receipt(request)
    with repository.open(initialize=True) as session:
        session.run_store.register(request)
        session.effect_store.put(receipt)
        assert session.effect_store.put(receipt) == receipt

        conflicting_payload = canonical_json_bytes({"stage": "concept", "schema_version": 2})
        conflicting = EffectReceipt(
            effect_key=receipt.effect_key,
            artifact_id=receipt.artifact_id,
            run_id=receipt.run_id,
            revision_id=receipt.revision_id,
            stage=receipt.stage,
            payload_sha256=hashlib.sha256(conflicting_payload).hexdigest(),
            payload=conflicting_payload,
        )
        with pytest.raises(StorageError):
            session.effect_store.put(conflicting)


def test_corrupt_payload_is_refused_on_read(tmp_path: Path) -> None:
    request = _request()
    root = _root(tmp_path)
    repository = WorkflowRuntimeRepository(root)
    receipt = _receipt(request)
    with repository.open(initialize=True) as session:
        session.run_store.register(request)
        session.effect_store.put(receipt)

    connection = sqlite3.connect(root / ".nemu" / "workflow-effects.sqlite3")
    try:
        connection.execute(
            "UPDATE workflow_effect SET payload = ? WHERE effect_key = ?",
            (b'{"tampered":true}\n', receipt.effect_key),
        )
        connection.commit()
    finally:
        connection.close()

    with repository.open(initialize=False) as session:
        with pytest.raises(StorageError):
            session.effect_store.get_by_key(receipt.effect_key)


def test_runtime_bootstrap_branches(tmp_path: Path) -> None:
    root = _root(tmp_path)
    repository = WorkflowRuntimeRepository(root)

    with pytest.raises(NotFoundError):
        with repository.open(initialize=False):
            pass

    with repository.open(initialize=True) as session:
        session.run_store.register(_request())

    paths = repository.paths
    assert paths.gate.is_file()
    assert paths.effects.is_file()
    assert paths.checkpoints.is_file()
    assert not (root / ".nemu" / "state.sqlite3").exists()

    connection = sqlite3.connect(paths.effects)
    try:
        assert int(connection.execute("PRAGMA user_version").fetchone()[0]) == 2
    finally:
        connection.close()
    connection = sqlite3.connect(paths.checkpoints)
    try:
        assert int(connection.execute("PRAGMA application_id").fetchone()[0]) == 0x4E475743
    finally:
        connection.close()


def test_status_never_bootstraps_an_empty_project(tmp_path: Path) -> None:
    root = _root(tmp_path)
    repository = WorkflowRuntimeRepository(root)
    with pytest.raises(NotFoundError):
        with repository.open(initialize=False):
            pass
    assert not (root / ".nemu").exists()


def test_storage_layout_refusals(tmp_path: Path) -> None:
    root = _root(tmp_path)
    repository = WorkflowRuntimeRepository(root)
    paths = repository.paths
    paths.gate.parent.mkdir(parents=True, exist_ok=True)

    # Checkpoints without effects.
    sqlite3.connect(paths.checkpoints).close()
    with pytest.raises(StorageError):
        with repository.open(initialize=False):
            pass
    paths.checkpoints.unlink()

    # Effects and checkpoints without the gate.
    sqlite3.connect(paths.effects).close()
    with pytest.raises(StorageError):
        with repository.open(initialize=True):
            pass
    paths.effects.unlink()

    # Unsupported effects schema.
    connection = sqlite3.connect(paths.effects)
    connection.execute("PRAGMA user_version = 99")
    connection.close()
    with pytest.raises(StorageError):
        with repository.open(initialize=True):
            pass
    paths.effects.unlink()

    # Wrong checkpoint identity.
    connection = sqlite3.connect(paths.gate)
    connection.execute("BEGIN IMMEDIATE")
    connection.execute("ROLLBACK")
    connection.close()
    connection = sqlite3.connect(paths.checkpoints)
    connection.execute("PRAGMA application_id = 7")
    connection.close()
    with pytest.raises(StorageError):
        with repository.open(initialize=True):
            pass


def test_gate_contention_is_typed_and_released(tmp_path: Path) -> None:
    repository = WorkflowRuntimeRepository(_root(tmp_path))
    with repository.open(initialize=True) as session:
        session.run_store.register(_request())
        with pytest.raises(WorkflowBusyError):
            with repository.open(initialize=False):
                pass

    with repository.open(initialize=False) as session:
        assert session.run_store.get(RUN_ID) == _request()


def _binding(**overrides: object):
    from nemu_graph.services.workflow_effects import GenerationBinding

    values: dict[str, object] = {
        "run_id": RUN_ID,
        "generation_mode": "structured",
        "source_kind": "revision",
        "source_sha256": DIGEST,
        "policy_fingerprint": "b" * 64,
        "policy_json": '{"backend":"fixture"}',
    }
    values.update(overrides)
    return GenerationBinding(**values)  # type: ignore[arg-type]


def _attempt(**overrides: object):
    from nemu_graph.services.workflow_effects import AttemptRecord

    values: dict[str, object] = {
        "effect_key": "c" * 64,
        "attempt_number": 1,
        "run_id": RUN_ID,
        "stage": "script_parse",
        "variant": "primary",
        "request_sha256": "d" * 64,
        "reserved_input_tokens": 100,
        "reserved_output_tokens": 50,
        "started_at": "2026-11-30T10:00:00+00:00",
        "input_token_ceiling": 4096,
    }
    values.update(overrides)
    return AttemptRecord(**values)  # type: ignore[arg-type]


def test_generation_ledger_round_trips_and_is_immutable(tmp_path: Path) -> None:
    request = _request()
    repository = WorkflowRuntimeRepository(_root(tmp_path))
    with repository.open(initialize=True) as session:
        session.run_store.register(request)
        binding = session.generation_store.bind(_binding())
        assert session.generation_store.bind(binding) == binding
        with pytest.raises(StorageError):
            session.generation_store.bind(_binding(policy_fingerprint="e" * 64))

        reserved = session.generation_store.reserve_attempt(_attempt())
        assert session.generation_store.get_attempt("c" * 64, 1) == reserved
        assert session.generation_store.open_attempt("c" * 64) == reserved
        finished = session.generation_store.finish_attempt(
            _attempt(outcome="completed", latency_ms=12, input_tokens=10)
        )
        assert session.generation_store.get_attempt("c" * 64, 1) == finished
        assert session.generation_store.open_attempt("c" * 64) is None
        with pytest.raises(StorageError):
            session.generation_store.reserve_attempt(_attempt())

        payload = canonical_json_bytes({"schema_version": 1, "ok": True})
        cache = session.generation_store.put_cache(_cache(payload))
        assert session.generation_store.get_cache(cache.cache_key) == cache
        assert session.generation_store.put_cache(cache) == cache

        result = session.generation_store.put_result(_result())
        assert session.generation_store.get_result(result.effect_key) == result
        assert session.generation_store.put_result(result) == result
        assert session.generation_store.has_generation_progress(RUN_ID)
        progress = {row.stage: row for row in session.generation_store.progress(RUN_ID)}
        assert progress["script_parse"].attempts == 1
        assert progress["script_parse"].results == 1


def _cache(payload: bytes):
    import hashlib

    from nemu_graph.services.workflow_effects import GenerationCache

    return GenerationCache(
        cache_key="f" * 64,
        schema_version=1,
        contract_version=1,
        output_sha256=hashlib.sha256(payload).hexdigest(),
        payload=payload,
    )


def _result():
    from nemu_graph.services.workflow_effects import GenerationResult

    return GenerationResult(
        effect_key="c" * 64,
        run_id=RUN_ID,
        stage="script_parse",
        cache_key="f" * 64,
        output_sha256=hashlib.sha256(
            canonical_json_bytes({"schema_version": 1, "ok": True})
        ).hexdigest(),
    )


def test_corrupt_generation_cache_is_refused(tmp_path: Path) -> None:
    request = _request()
    root = _root(tmp_path)
    repository = WorkflowRuntimeRepository(root)
    with repository.open(initialize=True) as session:
        session.run_store.register(request)
        payload = canonical_json_bytes({"schema_version": 1, "ok": True})
        cache = session.generation_store.put_cache(_cache(payload))
        key = cache.cache_key

    connection = sqlite3.connect(root / ".nemu" / "workflow-effects.sqlite3")
    try:
        connection.execute(
            "UPDATE workflow_generation_cache SET payload = ? WHERE cache_key = ?",
            (b'{"tampered":true}\n', key),
        )
        connection.commit()
    finally:
        connection.close()

    with repository.open(initialize=False) as session:
        with pytest.raises(StorageError):
            session.generation_store.get_cache(key)


def test_v1_database_migrates_on_write_and_not_on_read(tmp_path: Path) -> None:
    root = _root(tmp_path)
    repository = WorkflowRuntimeRepository(root)
    with repository.open(initialize=True) as session:
        session.run_store.register(_request())

    effects = root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects)
    try:
        for table in (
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

    with repository.open(initialize=False, migrate=False) as session:
        assert session.state.effects_schema_version == 1
        assert session.generation_store.get_binding(RUN_ID) is None
        with pytest.raises(StorageError):
            session.generation_store.bind(_binding())

    with repository.open(initialize=False, migrate=True) as session:
        assert session.state.effects_schema_version == 2
        session.generation_store.bind(_binding())

    connection = sqlite3.connect(effects)
    try:
        assert int(connection.execute("PRAGMA user_version").fetchone()[0]) == 2
    finally:
        connection.close()


def test_structured_result_survives_reconnect_without_redispatch(tmp_path: Path) -> None:
    import support

    from nemu_graph.domain.execution import ExecutionControl
    from nemu_graph.generation.models import ChatMessage
    from nemu_graph.generation.stages import SCRIPT_PARSE_SPEC, StageInput
    from nemu_graph.generation.stages import canonical_json_bytes as _canon
    from nemu_graph.integrations.fixtures import FixtureLLMProvider
    from nemu_graph.services.generation_gateway import (
        GenerationContext,
        GenerationPolicy,
        StructuredGenerationGateway,
    )
    from nemu_graph.services.workflow_effects import GenerationBinding
    from nemu_graph.services.workflow_runs import StartWorkflow

    workspace, revision_id = support.publish_example_project(tmp_path)
    request = StartWorkflow(
        run_id=RUN_ID,
        project_id=support.PROJECT_ID,
        chapter_id=support.CHAPTER_ID,
        revision_id=revision_id,
        generation_mode="structured",
    )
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
    stage_input = StageInput(
        payload={"locale": "ja-JP"},
        messages=(
            ChatMessage(role="system", content="system"),
            ChatMessage(role="user", content="user"),
        ),
        digest="c" * 64,
        estimated_input_tokens=10,
    )
    context = GenerationContext(
        request=request,
        stage="script_parse",  # type: ignore[arg-type]
        spec=SCRIPT_PARSE_SPEC,
        effect_key="e" * 64,
        storyboard_sha256="d" * 64,
        upstream=(),
        binding=binding,
        policy=policy,
        stage_input=stage_input,
    )
    reply_text = _canon({"schema_version": 1, "scenes": []}).decode("utf-8")
    from nemu_graph.generation.models import StructuredLLMResult, TokenUsage

    provider = FixtureLLMProvider(
        [StructuredLLMResult(text=reply_text, finish_reason="stop", usage=TokenUsage(1, 1, 2))]
    )
    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open(initialize=True) as session:
        session.run_store.register(request)
        session.generation_store.bind(binding)
        gateway = StructuredGenerationGateway(session.generation_store, provider, policy)
        first = gateway.generate(context, ExecutionControl())
        assert first.disposition == "completed"
        assert provider.call_count == 1

    def exploding_factory():  # pragma: no cover - must not run
        raise AssertionError("recovery must not dispatch")

    with repository.open(initialize=False) as session:
        gateway = StructuredGenerationGateway(
            session.generation_store,
            object(),
            policy,  # type: ignore[arg-type]
        )
        recovered = gateway.recover(replace_context(context))
        assert recovered is not None
        assert recovered.disposition == "recovered"
        assert recovered.output == first.output
    assert provider.call_count == 1


def replace_context(context: object):
    return replace(context, stage_input=None)  # type: ignore[arg-type]
