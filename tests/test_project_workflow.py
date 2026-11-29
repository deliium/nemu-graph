"""LangGraph workflow and project-status service tests."""

from __future__ import annotations

import hashlib
from pathlib import Path
from uuid import UUID

import pytest
from support import asset_manifest, two_page_project

from nemu_graph.domain.editor_map import EditorMap
from nemu_graph.domain.project import Project
from nemu_graph.domain.revisions import ProjectDescriptor, RevisionManifest
from nemu_graph.domain.storyboard import Storyboard
from nemu_graph.errors import StorageError
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.workspace import Workspace, encode_json
from nemu_graph.services.ports import RevisionTransaction
from nemu_graph.services.projects import ProjectStatus, inspect_project
from nemu_graph.workflows.project_status import run_project_status

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "example-project"
REVISION_1 = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
REVISION_2 = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")


def _descriptor() -> ProjectDescriptor:
    return ProjectDescriptor.model_validate_json((FIXTURES / "project.json").read_text())


def _storyboard() -> Storyboard:
    return Storyboard.model_validate_json((FIXTURES / "storyboard.json").read_text())


class _FakeStore:
    def __init__(
        self,
        heads: list[UUID | None],
        storyboard: Storyboard | None = None,
        load_error: Exception | None = None,
    ) -> None:
        self._descriptor = _descriptor()
        self._heads = list(heads)
        self._storyboard = storyboard or _storyboard()
        self._load_error = load_error
        self.head_calls = 0
        self.loaded: list[UUID] = []

    def descriptor(self) -> ProjectDescriptor:
        return self._descriptor

    def head_revision_id(self) -> UUID | None:
        self.head_calls += 1
        if not self._heads:
            return None
        return self._heads.pop(0)

    def load_revision(self, revision_id: UUID) -> tuple[RevisionManifest, Storyboard]:
        self.loaded.append(revision_id)
        if self._load_error is not None:
            raise self._load_error
        canonical = encode_json(self._storyboard)
        manifest = RevisionManifest(
            schema_version=1,
            project_id=self._descriptor.project_id,
            revision_id=revision_id,
            parent_revision_id=None,
            storyboard_sha256=hashlib.sha256(canonical).hexdigest(),
            artifacts=[],
        )
        return manifest, self._storyboard

    def revision_transaction(self, expected_head: UUID | None) -> RevisionTransaction:
        raise NotImplementedError


def _real_store(tmp_path: Path) -> tuple[Workspace, SQLiteProjectStore]:
    workspace = Workspace(tmp_path / "project")
    workspace.initialize(_descriptor())
    artifacts = FilesystemArtifactStore(workspace)
    return workspace, SQLiteProjectStore.open(workspace, artifacts)


def test_empty_project_does_not_load_a_revision() -> None:
    store = _FakeStore(heads=[None])

    status = inspect_project(store)

    assert status == ProjectStatus(
        project_id=_descriptor().project_id,
        head_revision_id=None,
        page_count=0,
    )
    assert store.head_calls == 1
    assert store.loaded == []


def test_captured_head_is_used_once_even_if_it_changes() -> None:
    store = _FakeStore(heads=[REVISION_1, REVISION_2])

    status = inspect_project(store)

    assert status.head_revision_id == REVISION_1
    assert status.page_count == 1
    assert store.head_calls == 1
    assert store.loaded == [REVISION_1]


def test_storage_errors_propagate_through_the_graph() -> None:
    store = _FakeStore(heads=[REVISION_1], load_error=StorageError("broken"))

    with pytest.raises(StorageError):
        run_project_status(store)


def test_graph_returns_empty_status_for_a_real_empty_store(tmp_path: Path) -> None:
    _, store = _real_store(tmp_path)

    status = run_project_status(store)

    assert status.project_id == _descriptor().project_id
    assert status.head_revision_id is None
    assert status.page_count == 0


def test_graph_reads_a_real_published_revision_without_writing(tmp_path: Path) -> None:
    _, store = _real_store(tmp_path)
    store.revision_transaction(None).commit(REVISION_1, _storyboard(), [])
    head_before = store.head_revision_id()

    status = run_project_status(store)

    assert status == ProjectStatus(
        project_id=_descriptor().project_id,
        head_revision_id=REVISION_1,
        page_count=1,
    )
    assert store.head_revision_id() == head_before == REVISION_1


class _PassingVerifier:
    def verify(self, ref: object) -> None:
        del ref

    def verify_catalog_blob(self, ref: object) -> None:
        del ref


def test_graph_counts_pages_for_a_published_v2_revision(tmp_path: Path) -> None:
    workspace, store = _real_store(tmp_path)
    project = two_page_project()
    assets = asset_manifest(project, revision_id=REVISION_1)
    editor = EditorMap(schema_version=1, project_id=project.id, revision_id=REVISION_1)

    store.project_revision_transaction(None, _PassingVerifier()).commit(
        REVISION_1,
        project,
        assets,
        editor,
        origin="artist",
    )
    status = run_project_status(store)

    assert status == ProjectStatus(
        project_id=_descriptor().project_id,
        head_revision_id=REVISION_1,
        page_count=2,
    )
    assert isinstance(store.load_revision(REVISION_1)[1], Project)
    assert workspace.root.joinpath(".nemu", "state.sqlite3").is_file()
