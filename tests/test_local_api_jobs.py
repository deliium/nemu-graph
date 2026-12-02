"""Durable command reservation and execution tests over the real export path."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import pytest
from local_api_support import auth_headers, publish_api_fixture

from nemu_graph.transport.local_api import LocalApiApp

TOKEN = "job-token"
COMMAND_ID = UUID("aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa")


@pytest.fixture()
def app(tmp_path: Path) -> tuple[LocalApiApp, object]:
    fixture = publish_api_fixture(tmp_path)
    app = LocalApiApp(
        fixture.workspace.root,
        token=TOKEN,
        port=8765,
        commands=True,
        actor_id=UUID("cccccccc-1111-4111-8111-cccccccccccc"),
        bindings_path=fixture.bindings_path,
    )
    return app, fixture


def _post(app: LocalApiApp, path: str, payload: dict[str, object]) -> object:
    body = json.dumps(payload).encode("utf-8")
    headers = auth_headers(TOKEN) + [("Content-Length", str(len(body)))]
    return app.dispatch("POST", path, headers, body)


def _command(fixture, *, command_id: UUID = COMMAND_ID, page_id=None) -> dict[str, object]:
    return {
        "kind": "page_export",
        "command_id": str(command_id),
        "expected_head": str(fixture.revision_id),
        "chapter_id": str(fixture.chapter_id),
        "page_id": str(page_id or fixture.creative_page_id),
        "drafts": [],
    }


def test_reserve_execute_replay_and_conflict(app) -> None:
    api, fixture = app
    base = f"/v1/projects/{fixture.project_id}/editor-commands"
    reserved = _post(api, f"{base}/jobs", _command(fixture))
    assert reserved.status == 202
    assert json.loads(reserved.body)["phase"] == "reserved"

    executed = _post(api, f"{base}/jobs/{COMMAND_ID}/execute", _command(fixture))
    assert executed.status == 200, executed.body
    payload = json.loads(executed.body)
    assert payload["phase"] == "succeeded"
    export_id = payload["result"]["export_id"]
    assert len(export_id) == 64

    replay = _post(api, f"{base}/jobs/{COMMAND_ID}/execute", _command(fixture))
    assert replay.status == 200
    assert json.loads(replay.body)["result"]["export_id"] == export_id

    conflicting = _post(
        api,
        f"{base}/jobs/{COMMAND_ID}/execute",
        _command(
            fixture,
            page_id=UUID("99999999-0000-4000-8000-000000000000"),
        ),
    )
    assert conflicting.status == 409


def test_status_and_listing_are_read_only(app) -> None:
    api, fixture = app
    base = f"/v1/projects/{fixture.project_id}/editor-commands"
    _post(api, f"{base}/jobs", _command(fixture))
    status = api.dispatch("GET", f"{base}/jobs/{COMMAND_ID}", auth_headers(TOKEN))
    assert status.status == 200
    assert json.loads(status.body)["phase"] == "reserved"
    listing = api.dispatch("GET", f"{base}/jobs?limit=10", auth_headers(TOKEN))
    assert listing.status == 200
    assert len(json.loads(listing.body)["jobs"]) == 1


def test_command_routes_are_absent_in_read_only_mode(tmp_path: Path) -> None:
    fixture = publish_api_fixture(tmp_path)
    api = LocalApiApp(
        fixture.workspace.root,
        token=TOKEN,
        port=8765,
        commands=False,
        bindings_path=fixture.bindings_path,
    )
    base = f"/v1/projects/{fixture.project_id}/editor-commands"
    response = _post(api, f"{base}/jobs", _command(fixture))
    assert response.status in {404, 400}
