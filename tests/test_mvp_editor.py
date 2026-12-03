"""Editor projection and loopback contract tests for the v1-14 journey."""

from __future__ import annotations

import json
from pathlib import Path

import mvp_support

from nemu_graph.repositories.editor_bindings import EditorBindingsRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.transport.local_api import LocalApiApp

TOKEN = "1" * 64


def _headers() -> list[tuple[str, str]]:
    return [
        ("Host", "127.0.0.1:8765"),
        ("Authorization", f"Bearer {TOKEN}"),
    ]


def test_health_and_projected_pages_are_served(tmp_path: Path) -> None:
    result = mvp_support.full_journey(tmp_path)
    root = result["root"]
    app = LocalApiApp(
        root,
        token=TOKEN,
        port=8765,
        commands=False,
        bindings_path=result["editor"].bindings_path,
    )
    health = app.dispatch("GET", "/v1/health", _headers(), b"")
    assert health.status == 200
    assert json.loads(health.body) == {"status": "ready", "api_major": 1}

    revision_id = str(result["editor"].creative_revision_id)
    project_id = result["init"]["project_id"]
    pages = app.dispatch(
        "GET",
        f"/v1/projects/{project_id}/revisions/{revision_id}/pages",
        _headers(),
        b"",
    )
    assert pages.status == 200
    listed = json.loads(pages.body)["pages"]
    assert len(listed) >= 2
    assert all(item["bound"] for item in listed)
    assert all(item["structural_manifest_id"] == result["manifest_id"] for item in listed)

    page = listed[0]
    detail = app.dispatch(
        "GET",
        f"/v1/projects/{project_id}/revisions/{revision_id}/pages/{page['page_id']}",
        _headers(),
        b"",
    )
    assert detail.status == 200
    body = json.loads(detail.body)
    assert body["page_id"] == page["page_id"]
    assert body["initial_export_id"] == result["export_id"]


def test_unauthenticated_health_is_rejected(tmp_path: Path) -> None:
    result = mvp_support.full_journey(tmp_path)
    app = LocalApiApp(
        result["root"],
        token=TOKEN,
        port=8765,
        commands=False,
        bindings_path=result["editor"].bindings_path,
    )
    response = app.dispatch(
        "GET",
        "/v1/health",
        [("Host", "127.0.0.1:8765")],
        b"",
    )
    assert response.status == 401
    assert json.loads(response.body)["error"]["code"] == "unauthorized"


def test_prepared_bindings_validate_against_real_stores(tmp_path: Path) -> None:
    result = mvp_support.full_journey(tmp_path)
    repository = EditorBindingsRepository.load(
        Workspace(result["root"]), bindings_path=result["editor"].bindings_path
    )
    assert repository is not None
    for chapter in repository.bindings.chapters:
        assert chapter.structural_manifest_id == result["manifest_id"]
        for page in chapter.pages:
            assert page.creative_page_id == page.structural_page_id
            assert page.initial_export_id == result["export_id"]
