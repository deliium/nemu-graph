"""Revision publication, concurrency, and recovery tests."""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

import nemu_graph.repositories.sqlite as sqlite_module
from nemu_graph.domain.revisions import ArtifactRef, ProjectDescriptor
from nemu_graph.domain.storyboard import Storyboard
from nemu_graph.errors import (
    InvalidDataError,
    NotFoundError,
    RevisionConflictError,
    StorageError,
)
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.workspace import Workspace, encode_json

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "example-project"
REVISION_1 = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
REVISION_2 = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
REVISION_3 = UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")


def _descriptor() -> ProjectDescriptor:
    return ProjectDescriptor.model_validate_json((FIXTURES / "project.json").read_text())


def _storyboard() -> Storyboard:
    return Storyboard.model_validate_json((FIXTURES / "storyboard.json").read_text())


def _workspace(tmp_path: Path) -> Workspace:
    workspace = Workspace(tmp_path / "project")
    workspace.initialize(_descriptor())
    return workspace


def _open(tmp_path: Path) -> tuple[Workspace, FilesystemArtifactStore, SQLiteProjectStore]:
    workspace = _workspace(tmp_path)
    artifacts = FilesystemArtifactStore(workspace)
    store = SQLiteProjectStore.open(workspace, artifacts)
    return workspace, artifacts, store


def _different_storyboard(storyboard: Storyboard) -> Storyboard:
    return storyboard.model_copy(update={"title": "Changed title"})


def _orphan_ref() -> ArtifactRef:
    return ArtifactRef(
        artifact_id="dddddddd-dddd-4ddd-8ddd-dddddddddddd",
        kind="render",
        path="renders/dddddddd-dddd-4ddd-8ddd-dddddddddddd.png",
        sha256="a" * 64,
    )


class _FailingCommitConnection:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)

    def commit(self) -> None:
        raise StorageError("injected commit failure")


def test_open_empty_project_and_reopen(tmp_path: Path) -> None:
    workspace, artifacts, store = _open(tmp_path)

    assert store.descriptor() == _descriptor()
    assert store.head_revision_id() is None
    assert (workspace.root / ".nemu" / "state.sqlite3").is_file()

    reopened = SQLiteProjectStore.open(workspace, artifacts)
    assert reopened.head_revision_id() is None


def test_commit_first_then_child_reusing_artifact_and_reopen(tmp_path: Path) -> None:
    workspace, artifacts, store = _open(tmp_path)
    storyboard = _storyboard()
    ref = artifacts.put("render", ".png", b"render-bytes")

    first = store.revision_transaction(None).commit(REVISION_1, storyboard, [ref])

    assert first.parent_revision_id is None
    assert first.storyboard_sha256 == hashlib.sha256(encode_json(storyboard)).hexdigest()
    assert first.artifacts == [ref]
    assert store.head_revision_id() == REVISION_1

    child_storyboard = _different_storyboard(storyboard)
    second = store.revision_transaction(REVISION_1).commit(REVISION_2, child_storyboard, [ref])
    assert second.parent_revision_id == REVISION_1
    assert store.head_revision_id() == REVISION_2

    reopened = SQLiteProjectStore.open(workspace, artifacts)
    stored_first, loaded_first = reopened.load_revision(REVISION_1)
    stored_second, loaded_second = reopened.load_revision(REVISION_2)
    assert stored_first == first
    assert loaded_first == storyboard
    assert stored_second == second
    assert loaded_second == child_storyboard
    assert reopened.head_revision_id() == REVISION_2


def test_replay_of_original_id_after_advancement_is_reused(tmp_path: Path) -> None:
    _, artifacts, store = _open(tmp_path)
    storyboard = _storyboard()
    ref = artifacts.put("render", ".png", b"bytes")
    first = store.revision_transaction(None).commit(REVISION_1, storyboard, [ref])
    store.revision_transaction(REVISION_1).commit(
        REVISION_2, _different_storyboard(storyboard), [ref]
    )

    replayed = store.revision_transaction(REVISION_2).commit(REVISION_1, storyboard, [ref])

    assert replayed == first
    assert store.head_revision_id() == REVISION_2


def test_same_id_with_different_payload_is_rejected(tmp_path: Path) -> None:
    _, artifacts, store = _open(tmp_path)
    storyboard = _storyboard()
    ref = artifacts.put("render", ".png", b"bytes")
    first = store.revision_transaction(None).commit(REVISION_1, storyboard, [ref])

    with pytest.raises(RevisionConflictError):
        store.revision_transaction(REVISION_1).commit(
            REVISION_1, _different_storyboard(storyboard), [ref]
        )

    assert store.head_revision_id() == REVISION_1
    stored, loaded = store.load_revision(REVISION_1)
    assert stored == first
    assert loaded == storyboard


def test_stale_expected_head_is_rejected(tmp_path: Path) -> None:
    _, artifacts, store = _open(tmp_path)
    storyboard = _storyboard()
    ref = artifacts.put("render", ".png", b"bytes")
    store.revision_transaction(None).commit(REVISION_1, storyboard, [ref])

    with pytest.raises(RevisionConflictError):
        store.revision_transaction(None).commit(
            REVISION_2, _different_storyboard(storyboard), [ref]
        )

    assert store.head_revision_id() == REVISION_1
    with pytest.raises(NotFoundError):
        store.load_revision(REVISION_2)


def test_concurrent_writers_from_same_head(tmp_path: Path) -> None:
    workspace, artifacts, store = _open(tmp_path)
    other_store = SQLiteProjectStore.open(workspace, artifacts)
    storyboard = _storyboard()
    ref = artifacts.put("render", ".png", b"bytes")
    barrier = threading.Barrier(2)
    outcomes: list[object] = []

    def writer(target: SQLiteProjectStore, revision_id: UUID) -> None:
        barrier.wait(timeout=10)
        try:
            target.revision_transaction(None).commit(revision_id, storyboard, [ref])
        except BaseException as error:  # noqa: BLE001 - recorded for assertions
            outcomes.append(error)
        else:
            outcomes.append(revision_id)

    threads = [
        threading.Thread(target=writer, args=(store, REVISION_1)),
        threading.Thread(target=writer, args=(other_store, REVISION_2)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    winners = [outcome for outcome in outcomes if isinstance(outcome, UUID)]
    conflicts = [outcome for outcome in outcomes if isinstance(outcome, RevisionConflictError)]
    assert len(winners) == 1
    assert len(conflicts) == 1
    winner = winners[0]
    loser = REVISION_2 if winner == REVISION_1 else REVISION_1
    repaired = SQLiteProjectStore.open(workspace, artifacts)
    assert repaired.head_revision_id() == winner
    with pytest.raises(NotFoundError):
        repaired.load_revision(loser)
    assert not (workspace.root / "storyboard" / "revisions" / str(loser)).exists()


def test_failure_before_storyboard_publication_allows_identical_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, artifacts, store = _open(tmp_path)
    storyboard = _storyboard()
    ref = artifacts.put("render", ".png", b"bytes")
    real_publish: Callable[[Path, bytes], None] = sqlite_module.publish_exclusive

    def fail_on_storyboard(path: Path, data: bytes) -> None:
        if path.name == "storyboard.json":
            raise StorageError("injected storyboard failure")
        real_publish(path, data)

    monkeypatch.setattr(sqlite_module, "publish_exclusive", fail_on_storyboard)
    with pytest.raises(StorageError):
        store.revision_transaction(None).commit(REVISION_1, storyboard, [ref])

    revision_dir = workspace.root / "storyboard" / "revisions" / str(REVISION_1)
    assert (revision_dir / "manifest.json").is_file()
    assert not (revision_dir / "storyboard.json").exists()
    assert store.head_revision_id() is None
    with pytest.raises(NotFoundError):
        store.load_revision(REVISION_1)

    monkeypatch.setattr(sqlite_module, "publish_exclusive", real_publish)
    repaired = store.revision_transaction(None).commit(REVISION_1, storyboard, [ref])

    assert store.head_revision_id() == REVISION_1
    assert repaired.revision_id == REVISION_1


def test_interrupted_publish_rejects_different_payload_but_allows_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, artifacts, store = _open(tmp_path)
    storyboard = _storyboard()
    first_ref = artifacts.put("render", ".png", b"first")
    second_ref = artifacts.put("render", ".png", b"second")
    real_publish: Callable[[Path, bytes], None] = sqlite_module.publish_exclusive

    def fail_on_storyboard(path: Path, data: bytes) -> None:
        if path.name == "storyboard.json":
            raise StorageError("injected")
        real_publish(path, data)

    monkeypatch.setattr(sqlite_module, "publish_exclusive", fail_on_storyboard)
    with pytest.raises(StorageError):
        store.revision_transaction(None).commit(REVISION_1, storyboard, [first_ref])

    with pytest.raises(RevisionConflictError):
        store.revision_transaction(None).commit(REVISION_1, storyboard, [second_ref])

    monkeypatch.setattr(sqlite_module, "publish_exclusive", real_publish)
    store.revision_transaction(None).commit(REVISION_1, storyboard, [first_ref])
    assert store.head_revision_id() == REVISION_1


def test_interrupted_publish_cannot_finish_after_head_advances(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, artifacts, store = _open(tmp_path)
    storyboard = _storyboard()
    ref = artifacts.put("render", ".png", b"bytes")
    real_publish: Callable[[Path, bytes], None] = sqlite_module.publish_exclusive

    def fail_on_storyboard(path: Path, data: bytes) -> None:
        if path.name == "storyboard.json":
            raise StorageError("injected")
        real_publish(path, data)

    monkeypatch.setattr(sqlite_module, "publish_exclusive", fail_on_storyboard)
    with pytest.raises(StorageError):
        store.revision_transaction(None).commit(REVISION_1, storyboard, [ref])
    monkeypatch.setattr(sqlite_module, "publish_exclusive", real_publish)

    store.revision_transaction(None).commit(REVISION_2, _different_storyboard(storyboard), [ref])
    with pytest.raises(RevisionConflictError):
        store.revision_transaction(None).commit(REVISION_1, storyboard, [ref])

    assert store.head_revision_id() == REVISION_2


def test_failure_before_database_commit_leaves_head_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, artifacts, store = _open(tmp_path)
    storyboard = _storyboard()
    ref = artifacts.put("render", ".png", b"bytes")
    real_connect = store._connect

    monkeypatch.setattr(store, "_connect", lambda: _FailingCommitConnection(real_connect()))
    with pytest.raises(StorageError):
        store.revision_transaction(None).commit(REVISION_1, storyboard, [ref])
    monkeypatch.setattr(store, "_connect", real_connect)

    assert store.head_revision_id() is None
    with pytest.raises(NotFoundError):
        store.load_revision(REVISION_1)

    store.revision_transaction(None).commit(REVISION_1, storyboard, [ref])
    assert store.head_revision_id() == REVISION_1


def test_symlinked_revision_snapshot_is_rejected(tmp_path: Path) -> None:
    workspace, artifacts, store = _open(tmp_path)
    ref = artifacts.put("render", ".png", b"bytes")
    store.revision_transaction(None).commit(REVISION_1, _storyboard(), [ref])
    revision_dir = workspace.root / "storyboard" / "revisions" / str(REVISION_1)
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.move(str(revision_dir), str(outside / "revision"))
    revision_dir.symlink_to(outside / "revision", target_is_directory=True)

    with pytest.raises(InvalidDataError):
        store.load_revision(REVISION_1)


def test_symlinked_state_directory_is_rejected(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    artifacts = FilesystemArtifactStore(workspace)
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.rmtree(workspace.root / ".nemu")
    (workspace.root / ".nemu").symlink_to(outside, target_is_directory=True)

    with pytest.raises(InvalidDataError):
        SQLiteProjectStore.open(workspace, artifacts)

    assert list(outside.iterdir()) == []


def test_absent_artifact_is_rejected(tmp_path: Path) -> None:
    _, _, store = _open(tmp_path)

    with pytest.raises(NotFoundError):
        store.revision_transaction(None).commit(REVISION_1, _storyboard(), [_orphan_ref()])

    assert store.head_revision_id() is None


def test_corrupted_committed_storyboard_is_rejected(tmp_path: Path) -> None:
    workspace, artifacts, store = _open(tmp_path)
    storyboard = _storyboard()
    ref = artifacts.put("render", ".png", b"bytes")
    store.revision_transaction(None).commit(REVISION_1, storyboard, [ref])
    storyboard_path = (
        workspace.root / "storyboard" / "revisions" / str(REVISION_1) / "storyboard.json"
    )

    storyboard_path.write_text('{\n  "schema_version": 1\n}\n', encoding="utf-8")
    with pytest.raises(InvalidDataError):
        store.load_revision(REVISION_1)

    storyboard_path.write_bytes(encode_json(storyboard))
    storyboard_path.write_text("{not-json", encoding="utf-8")
    with pytest.raises(InvalidDataError):
        store.load_revision(REVISION_1)


def test_missing_database_with_existing_revisions_fails_closed(tmp_path: Path) -> None:
    workspace, artifacts, store = _open(tmp_path)
    ref = artifacts.put("render", ".png", b"bytes")
    store.revision_transaction(None).commit(REVISION_1, _storyboard(), [ref])

    (workspace.root / ".nemu" / "state.sqlite3").unlink()

    with pytest.raises(StorageError):
        SQLiteProjectStore.open(workspace, artifacts)


def test_unknown_database_version_is_rejected(tmp_path: Path) -> None:
    workspace, artifacts, _ = _open(tmp_path)
    database = workspace.root / ".nemu" / "state.sqlite3"
    connection = sqlite3.connect(database, isolation_level=None)
    try:
        connection.execute("PRAGMA user_version = 99")
    finally:
        connection.close()

    with pytest.raises(StorageError):
        SQLiteProjectStore.open(workspace, artifacts)


def test_database_project_id_must_match_descriptor(tmp_path: Path) -> None:
    workspace, artifacts, _ = _open(tmp_path)
    other = ProjectDescriptor(
        schema_version=1,
        project_id="99999999-9999-4999-8999-999999999999",
        title="Other",
    )
    (workspace.root / "project.json").write_text(
        encode_json(other).decode("utf-8"), encoding="utf-8"
    )

    with pytest.raises(InvalidDataError):
        SQLiteProjectStore.open(workspace, artifacts)


def test_missing_revision_is_not_found(tmp_path: Path) -> None:
    _, _, store = _open(tmp_path)

    with pytest.raises(NotFoundError):
        store.load_revision(REVISION_1)


def test_artist_krita_file_survives_publication(tmp_path: Path) -> None:
    workspace, artifacts, store = _open(tmp_path)
    working_file = workspace.root / "krita" / "page-001.kra"
    working_file.write_bytes(b"artist-owned")
    ref = artifacts.put("layered", ".ora", b"generated")

    store.revision_transaction(None).commit(REVISION_1, _storyboard(), [ref])

    assert working_file.read_bytes() == b"artist-owned"
