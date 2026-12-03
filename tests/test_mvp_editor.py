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


def test_edited_sheet_rebind_keeps_page_mappings_and_uses_new_preset(
    tmp_path: Path, monkeypatch
) -> None:
    import hashlib
    from types import SimpleNamespace
    from uuid import uuid4

    import support
    from local_api_support import auth_headers

    from nemu_graph.transport import workflow_runtime as transport_runtime

    result = mvp_support.full_journey(tmp_path)
    root = result["root"]
    original = json.loads((root / result["editor"].bindings_path).read_text(encoding="utf-8"))
    new_story_plan = "b" * 64
    rebound = dict(original)
    rebound["concept_preset"] = {
        "id": "concept",
        "concept_input_path": "visual_bible/inputs/costume.json",
        "story_plan_id": new_story_plan,
        "planner": "fixture",
        "fixture_replies_path": "visual_bible/inputs/costume-replies.json",
        "retry_budget": 1,
    }
    rebound_path = "scripts/bindings-rebound.json"
    (root / rebound_path).write_text(json.dumps(rebound), encoding="utf-8")

    app = LocalApiApp(
        root,
        token=TOKEN,
        port=8765,
        commands=True,
        actor_id=uuid4(),
        bindings_path=rebound_path,
    )
    bindings = app.reads.bindings.bindings
    assert bindings.concept_preset is not None
    assert bindings.concept_preset.story_plan_id == new_story_plan
    assert bindings.creative_revision_id == result["editor"].creative_revision_id
    assert [
        panel.model_dump(mode="json") for panel in bindings.chapters[0].pages[0].panels
    ] == original["chapters"][0]["pages"][0]["panels"]

    png = support.make_png(32, 32)
    snapshot_id = uuid4()
    staged = app.dispatch(
        "PUT",
        f"/v1/projects/{result['init']['project_id']}/editor-commands/"
        f"concept-snapshots/{snapshot_id}",
        auth_headers(TOKEN)
        + [
            ("Content-Length", str(len(png))),
            ("Content-Type", "image/png"),
            ("X-Content-SHA256", hashlib.sha256(png).hexdigest()),
        ],
        png,
    )
    assert staged.status == 201, staged.body

    captured = {}

    def fake_start(project_root, options, service):
        del project_root, service
        captured["options"] = options
        return SimpleNamespace(status="interrupted")

    monkeypatch.setattr(transport_runtime, "start_concept_workflow", fake_start)
    monkeypatch.setattr(transport_runtime, "open_workflow_service", lambda root: SimpleNamespace())
    command_id = uuid4()
    command = {
        "kind": "concept_snapshot",
        "command_id": str(command_id),
        "expected_head": str(result["editor"].creative_revision_id),
        "chapter_id": result["init"]["chapter_id"],
        "run_id": str(uuid4()),
        "round": 0,
        "snapshot_id": str(snapshot_id),
        "sheets": [
            {
                "alternative_key": "90000000-0000-4000-8000-000000000010",
                "sheet_kind": "costume",
                "asset_id": str(uuid4()),
                "asset_version": 1,
                "snapshot_id": str(snapshot_id),
            }
        ],
    }
    body = json.dumps(command).encode()
    response = app.dispatch(
        "POST",
        f"/v1/projects/{result['init']['project_id']}/editor-commands/jobs/{command_id}/execute",
        auth_headers(TOKEN) + [("Content-Length", str(len(body)))],
        body,
    )
    assert response.status == 200, response.body
    payload = json.loads(response.body)
    assert payload["phase"] == "succeeded", payload
    assert captured["options"].story_plan_id == new_story_plan
    assert captured["options"].concept_input == "visual_bible/inputs/costume.json"
