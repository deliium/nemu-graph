"""Effect identity, durability, and runtime-storage bootstrap coverage."""

from __future__ import annotations

import hashlib
import sqlite3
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
        assert (
            session.effect_store.get_by_artifact(
                RUN_ID, REVISION_ID, first.artifact_id
            )
            == first
        )


def test_effect_key_changes_with_run_and_inputs() -> None:
    base = _request()
    other_run = _request(run_id=UUID("d0000000-0000-4000-8000-000000000002"))
    other_revision = _request(
        revision_id=UUID("b0000000-0000-4000-8000-000000000002")
    )
    visual = _request(mode="comfyui")

    keys = {
        compute_effect_key(base, "concept", storyboard_sha256=DIGEST, upstream=()),
        compute_effect_key(other_run, "concept", storyboard_sha256=DIGEST, upstream=()),
        compute_effect_key(
            other_revision, "concept", storyboard_sha256=DIGEST, upstream=()
        ),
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

        conflicting_payload = canonical_json_bytes(
            {"stage": "concept", "schema_version": 2}
        )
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
        assert int(connection.execute("PRAGMA user_version").fetchone()[0]) == 1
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
