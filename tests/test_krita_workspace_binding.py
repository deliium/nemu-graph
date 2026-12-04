"""Host-local workspace binding and canonical Krita path resolution."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "krita"))

from nemugraph.workspace_binding import (  # noqa: E402
    WorkspaceBindingError,
    bind_workspace,
    krita_relative_path,
    krita_save_directory,
    new_krita_save_path,
)


def _project(tmp_path: Path) -> tuple[Path, str]:
    project_id = str(uuid4())
    root = tmp_path / "project"
    root.mkdir()
    (root / "project.json").write_text(
        json.dumps({"schema_version": 1, "project_id": project_id, "title": "Test"}),
        encoding="utf-8",
    )
    (root / "krita").mkdir()
    return root, project_id


def test_bind_workspace_matches_the_local_descriptor(tmp_path: Path) -> None:
    root, project_id = _project(tmp_path)
    binding = bind_workspace(str(root), project_id)
    assert binding.root == root.resolve()
    assert binding.project_id == project_id.lower()


def test_bind_workspace_rejects_missing_or_mismatched_descriptor(tmp_path: Path) -> None:
    root, project_id = _project(tmp_path)
    with pytest.raises(WorkspaceBindingError) as mismatch:
        bind_workspace(str(root), str(uuid4()))
    assert mismatch.value.code == "workspace_project_mismatch"

    missing = tmp_path / "empty"
    missing.mkdir()
    with pytest.raises(WorkspaceBindingError) as absent:
        bind_workspace(str(missing), project_id)
    assert absent.value.code == "workspace_not_project"


def test_relative_path_accepts_only_workspace_krita_files(tmp_path: Path) -> None:
    root, project_id = _project(tmp_path)
    binding = bind_workspace(str(root), project_id)
    page = root / "krita" / "page-001.kra"
    page.write_bytes(b"artist")

    assert krita_relative_path(binding, str(page)) == "krita/page-001.kra"
    assert krita_relative_path(binding, "krita/page-001.kra") == "krita/page-001.kra"

    outside = root / "scripts" / "page.kra"
    outside.parent.mkdir()
    outside.write_bytes(b"outside")
    with pytest.raises(WorkspaceBindingError) as not_krita:
        krita_relative_path(binding, str(outside))
    assert not_krita.value.code == "working_path_not_krita"

    with pytest.raises(WorkspaceBindingError) as missing:
        krita_relative_path(binding, str(root / "krita" / "missing.kra"))
    assert missing.value.code == "working_file_missing"

    link = root / "krita" / "link.kra"
    link.symlink_to(page)
    with pytest.raises(WorkspaceBindingError) as symlinked:
        krita_relative_path(binding, str(link))
    assert symlinked.value.code == "working_path_symlink"


def test_new_save_path_rejects_overwrite_and_outside_paths(tmp_path: Path) -> None:
    root, project_id = _project(tmp_path)
    binding = bind_workspace(str(root), project_id)
    target = root / "krita" / "new-page.kra"
    assert new_krita_save_path(binding, str(target)) == "krita/new-page.kra"

    target.write_bytes(b"existing")
    with pytest.raises(WorkspaceBindingError) as existing:
        new_krita_save_path(binding, str(target))
    assert existing.value.code == "save_exists"

    with pytest.raises(WorkspaceBindingError) as outside:
        new_krita_save_path(binding, str(root / "outside.kra"))
    assert outside.value.code == "working_path_not_krita"

    assert krita_save_directory(binding).is_dir()


def test_docker_pending_sync_and_receipt_update_are_explicit() -> None:
    from types import SimpleNamespace

    from nemugraph.docker import NemuGraphDocker
    from nemugraph.working_map import WorkingMapV1

    pending = "dddddddd-1111-4111-8111-dddddddddddd"
    docker = object.__new__(NemuGraphDocker)
    docker._working_map = WorkingMapV1(
        document_id="a0000000-0000-4000-8000-000000000001",
        project_id="a0000000-0000-4000-8000-000000000002",
        page_id="a0000000-0000-4000-8000-000000000003",
        creative_revision_id="a0000000-0000-4000-8000-000000000004",
        structural_manifest_id=None,
        structural_page_id=None,
        export_id=None,
        canvas_width=100,
        canvas_height=100,
        pending_command_id=pending,
    )
    docker._controller = SimpleNamespace(
        state=SimpleNamespace(jobs={pending: {"phase": "running"}})
    )
    assert docker._pending_sync_unresolved() is True

    docker._controller.state.jobs[pending] = {
        "phase": "succeeded",
        "result": {
            "committed_revision_id": "a0000000-0000-4000-8000-000000000005",
            "artist_revision_id": "a0000000-0000-4000-8000-000000000006",
        },
    }
    assert docker._pending_sync_unresolved() is False
    docker._document = object()
    docker._sync_applied = set()
    docker._status = SimpleNamespace(setText=lambda _text: None)
    docker._apply_sync_result()
    assert docker._working_map.pending_command_id is None
    assert docker._working_map.creative_revision_id == "a0000000-0000-4000-8000-000000000005"
    assert docker._working_map.artist_save_id == "a0000000-0000-4000-8000-000000000006"


def test_docker_open_page_uses_the_adapter_and_exact_panel_bindings() -> None:
    from types import SimpleNamespace

    from nemugraph.docker import NemuGraphDocker

    page_id = "a0000000-0000-4000-8000-000000000003"
    export_id = "e" * 64
    docker = object.__new__(NemuGraphDocker)
    docker._host = None
    docker._document = None
    docker._working_map = None
    docker._board = None
    docker._working_path = None
    docker._sync_applied = set()
    docker._status = SimpleNamespace(setText=lambda _text: None)
    docker._controller = SimpleNamespace(
        state=SimpleNamespace(
            epoch=4,
            project_id="a0000000-0000-4000-8000-000000000002",
            selected_page_id=page_id,
            pages=[
                {
                    "page_id": page_id,
                    "chapter_id": "a0000000-0000-4000-8000-000000000004",
                    "current_head_revision_id": "a0000000-0000-4000-8000-000000000005",
                    "structural_manifest_id": "1" * 64,
                    "structural_page_id": "a0000000-0000-4000-8000-000000000006",
                    "initial_export_id": export_id,
                }
            ],
            panels=[
                {
                    "panel_id": "a0000000-0000-4000-8000-000000000007",
                    "structural_panel_id": "a0000000-0000-4000-8000-000000000008",
                }
            ],
        )
    )

    class Client:
        def export_manifest(self, project_id, requested_export, callback):
            callback(
                {
                    "pages": [
                        {
                            "page_id": "a0000000-0000-4000-8000-000000000006",
                            "members": [
                                {"kind": "layers", "sha256": "2" * 64},
                                {"kind": "ora", "sha256": "3" * 64},
                            ],
                        }
                    ]
                },
                None,
            )

        def download(self, path, callback, expected_sha256=None):
            callback((b"bytes", {}), None)

    docker._client = Client()
    docker._adapter = lambda: object()
    captured = {}

    def _capture(*args):
        captured["args"] = args

    docker._import_downloaded = _capture
    docker._open_page()
    assert captured
    panel_bindings = captured["args"][7]
    assert panel_bindings == {
        "a0000000-0000-4000-8000-000000000008": "a0000000-0000-4000-8000-000000000007"
    }
