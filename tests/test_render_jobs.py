"""Durable render journal: idempotence, cancellation, head checks and recovery."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from uuid import UUID

import pytest
import support

from nemu_graph.domain.render_drafts import (
    ArtFrameV1,
    RenderParametersV1,
    RenderProvenanceV1,
)
from nemu_graph.errors import NotFoundError, StorageError, WorkflowConflictError
from nemu_graph.repositories.render_jobs import SQLiteRenderJobStore
from nemu_graph.repositories.workspace import Workspace


def _provenance() -> RenderProvenanceV1:
    return RenderProvenanceV1(
        target_kind="panel",
        project_id=support.PROJECT_ID,
        chapter_id=support.CHAPTER_ID,
        direction_id="a" * 64,
        page_sha256="b" * 64,
        seed_sha256="c" * 64,
        continuity_id="d" * 64,
        structural_manifest_id="e" * 64,
        layout_sha256="f" * 64,
        panel_art_frame=ArtFrameV1(x=0, y=0, width=64, height=64),
        source_sha256="1" * 64,
        prompt_sha256="2" * 64,
        logical_target=f"panel:{'a' * 64}:1:{support.PANEL_LEFT}",
    )


def _parameters() -> RenderParametersV1:
    return RenderParametersV1(
        recipe_id="baseline-v1",
        recipe_version=1,
        model="m.safetensors",
        model_version="v1",
        seed=5,
        width=64,
        height=64,
    )


def _reserve(store: SQLiteRenderJobStore, draft_id: UUID, selector: str = "3" * 64):
    return store.reserve(
        draft_id=draft_id,
        prompt_id=UUID("00000000-0000-4000-8000-000000000001"),
        parent_draft_id=None,
        selector_fingerprint=selector,
        request_fingerprint="4" * 64,
        provenance=_provenance(),
        parameters=_parameters(),
        references=(),
        endpoint_digest="5" * 64,
    )


def test_legacy_project_reads_without_creating_tables(tmp_path: Path) -> None:
    workspace, _revision = support.publish_example_project(tmp_path)
    store = SQLiteRenderJobStore(workspace)
    assert store.get(UUID("aaaaaaaa-0000-4000-8000-000000000001")) is None
    with sqlite3.connect(workspace.root / ".nemu" / "state.sqlite3") as connection:
        names = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    assert "render_jobs" not in names
    assert "render_schema" not in names


def test_duplicate_reserve_reuses_prompt_and_conflicts_on_new_selectors(
    tmp_path: Path,
) -> None:
    workspace, _revision = support.publish_example_project(tmp_path)
    store = SQLiteRenderJobStore(workspace)
    draft_id = UUID("aaaaaaaa-0000-4000-8000-000000000002")
    first, created = _reserve(store, draft_id)
    second, created_again = _reserve(store, draft_id)
    assert created is True
    assert created_again is False
    assert first.prompt_id == second.prompt_id
    with pytest.raises(WorkflowConflictError):
        _reserve(store, draft_id, selector="9" * 64)


def test_claim_is_compare_and_swap_and_survives_reload(tmp_path: Path) -> None:
    workspace, _revision = support.publish_example_project(tmp_path)
    draft_id = UUID("aaaaaaaa-0000-4000-8000-000000000003")
    job, _ = _reserve(SQLiteRenderJobStore(workspace), draft_id)
    reopened = SQLiteRenderJobStore(Workspace(workspace.root))
    claimed = reopened.claim_dispatch(
        draft_id, expected_revision=job.revision, workflow_sha256="6" * 64
    )
    assert claimed.state == "dispatching"
    assert claimed.workflow_sha256 == "6" * 64
    with pytest.raises(WorkflowConflictError):
        reopened.claim_dispatch(
            draft_id,
            expected_revision=job.revision,
            workflow_sha256="7" * 64,
        )


def test_only_one_caller_claims_dispatch(tmp_path: Path) -> None:
    workspace, _revision = support.publish_example_project(tmp_path)
    draft_id = UUID("aaaaaaaa-0000-4000-8000-00000000000a")
    store = SQLiteRenderJobStore(workspace)
    job, _ = _reserve(store, draft_id)
    first = store.claim_dispatch(draft_id, expected_revision=job.revision, workflow_sha256="6" * 64)
    assert first is not None
    assert first.state == "dispatching"
    second = store.claim_dispatch(
        draft_id, expected_revision=job.revision, workflow_sha256="6" * 64
    )
    assert second is None


def test_prepared_cancellation_seals_locally_without_a_prompt(tmp_path: Path) -> None:
    workspace, _revision = support.publish_example_project(tmp_path)
    draft_id = UUID("aaaaaaaa-0000-4000-8000-000000000004")
    store = SQLiteRenderJobStore(workspace)
    job, _ = _reserve(store, draft_id)
    cancelled = store.request_cancel(draft_id)
    assert cancelled.state == "cancelled"
    assert cancelled.cancel_requested is True
    still = store.claim_dispatch(
        draft_id, expected_revision=cancelled.revision, workflow_sha256="6" * 64
    )
    assert still.state == "cancelled"
    assert still.workflow_sha256 is None


def test_late_success_after_cancellation_never_publishes(tmp_path: Path) -> None:
    workspace, _revision = support.publish_example_project(tmp_path)
    draft_id = UUID("aaaaaaaa-0000-4000-8000-000000000005")
    store = SQLiteRenderJobStore(workspace)
    job, _ = _reserve(store, draft_id)
    job = store.claim_dispatch(draft_id, expected_revision=job.revision, workflow_sha256="6" * 64)
    job = store.record_observation(draft_id, expected_revision=job.revision, state="running")
    job = store.request_cancel(draft_id)
    job = store.record_observation(draft_id, expected_revision=job.revision, state="output_ready")
    stale = store.publish(
        draft_id,
        expected_revision=job.revision,
        manifest_id="9" * 64,
        media_sha256="8" * 64,
        expected_head=job.expected_head,
    )
    assert stale.state == "cancelled"
    assert stale.manifest_id is None


def test_cancellation_after_publication_is_a_no_op(tmp_path: Path) -> None:
    workspace, _revision = support.publish_example_project(tmp_path)
    draft_id = UUID("aaaaaaaa-0000-4000-8000-00000000000b")
    store = SQLiteRenderJobStore(workspace)
    job, _ = _reserve(store, draft_id)
    job = store.claim_dispatch(draft_id, expected_revision=job.revision, workflow_sha256="6" * 64)
    assert job is not None
    job = store.record_observation(draft_id, expected_revision=job.revision, state="output_ready")
    job = store.publish(
        draft_id,
        expected_revision=job.revision,
        manifest_id="9" * 64,
        media_sha256="8" * 64,
        expected_head=job.expected_head,
    )
    assert job.state == "published"
    still = store.request_cancel(draft_id)
    assert still.state == "published"
    assert still.cancel_requested is False


def test_publish_at_a_changed_head_becomes_stale(tmp_path: Path) -> None:
    workspace, _revision = support.publish_example_project(tmp_path)
    draft_id = UUID("aaaaaaaa-0000-4000-8000-000000000006")
    store = SQLiteRenderJobStore(workspace)
    job, _ = _reserve(store, draft_id)
    job = store.claim_dispatch(draft_id, expected_revision=job.revision, workflow_sha256="6" * 64)
    job = store.record_observation(draft_id, expected_revision=job.revision, state="output_ready")
    from nemu_graph.repositories.filesystem import FilesystemArtifactStore
    from nemu_graph.repositories.sqlite import SQLiteProjectStore

    artifacts = FilesystemArtifactStore(workspace)
    project_store = SQLiteProjectStore.open(workspace, artifacts)
    parent = project_store.load_project_revision(support.REVISION_ID)
    support.publish_fixture_revision(
        project_store,
        artifacts,
        parent.project,
        parent.assets.model_copy(update={"revision_id": support.REVISION_2}),
        parent.editor_map.model_copy(update={"revision_id": support.REVISION_2}),
        support.REVISION_2,
        support.REVISION_ID,
    )
    stale = store.publish(
        draft_id,
        expected_revision=job.revision,
        manifest_id="9" * 64,
        media_sha256="8" * 64,
        expected_head=job.expected_head,
    )
    assert stale.state == "stale"


def test_partial_ledger_fails_closed(tmp_path: Path) -> None:
    workspace, _revision = support.publish_example_project(tmp_path)
    with sqlite3.connect(workspace.root / ".nemu" / "state.sqlite3") as connection:
        connection.execute("CREATE TABLE render_jobs (draft_id TEXT NOT NULL PRIMARY KEY)")
    store = SQLiteRenderJobStore(workspace)
    with pytest.raises(StorageError):
        store.get(UUID("aaaaaaaa-0000-4000-8000-000000000007"))


def test_missing_database_is_not_found(tmp_path: Path) -> None:
    from nemu_graph.repositories.workspace import Workspace as RootWorkspace

    workspace = support.fixture_workspace(tmp_path)
    store = SQLiteRenderJobStore(RootWorkspace(workspace.root))
    with pytest.raises(NotFoundError):
        store.get(UUID("aaaaaaaa-0000-4000-8000-000000000008"))


def test_journal_never_stores_prompt_or_payload_text(tmp_path: Path) -> None:
    workspace, _revision = support.publish_example_project(tmp_path)
    draft_id = UUID("aaaaaaaa-0000-4000-8000-000000000009")
    _reserve(SQLiteRenderJobStore(workspace), draft_id)
    raw = (workspace.root / ".nemu" / "state.sqlite3").read_bytes()
    assert b"rainy bus stop" not in raw
    assert b"http://" not in raw
