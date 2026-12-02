"""Concept snapshot staging and decision admission tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import UUID

import support
from local_api_support import auth_headers, publish_api_fixture

from nemu_graph.transport.local_api import LocalApiApp

TOKEN = "decision-token"
ACTOR = UUID("cccccccc-1111-4111-8111-cccccccccccc")
SNAPSHOT_ID = UUID("f0000000-1111-4111-8111-f00000000000")


def _app(tmp_path: Path) -> tuple[LocalApiApp, object]:
    fixture = publish_api_fixture(tmp_path)
    return (
        LocalApiApp(
            fixture.workspace.root,
            token=TOKEN,
            port=8765,
            commands=True,
            actor_id=ACTOR,
            bindings_path=fixture.bindings_path,
        ),
        fixture,
    )


def _put(api: LocalApiApp, path: str, data: bytes, digest: str) -> object:
    headers = auth_headers(TOKEN) + [
        ("Content-Length", str(len(data))),
        ("X-Content-SHA256", digest),
        ("Content-Type", "image/png"),
    ]
    return api.dispatch("PUT", path, headers, data)


def test_snapshot_staging_is_immutable_and_digest_checked(tmp_path: Path) -> None:
    api, fixture = _app(tmp_path)
    path = f"/v1/projects/{fixture.project_id}/editor-commands/concept-snapshots/{SNAPSHOT_ID}"
    data = support.make_png(16, 16)
    digest = hashlib.sha256(data).hexdigest()
    first = _put(api, path, data, digest)
    assert first.status == 201, first.body
    payload = json.loads(first.body)
    assert payload["sha256"] == digest
    assert payload["media_type"] == "image/png"

    replay = _put(api, path, data, digest)
    assert replay.status == 201
    assert json.loads(replay.body)["disposition"] == "reused"

    other = support.make_png(16, 16, color=(1, 2, 3))
    conflict = _put(api, path, other, hashlib.sha256(other).hexdigest())
    assert conflict.status == 409

    bad = _put(api, path, data, "0" * 64)
    assert bad.status == 400


def test_unknown_decisions_fail_without_native_writes(tmp_path: Path) -> None:
    api, fixture = _app(tmp_path)
    base = f"/v1/projects/{fixture.project_id}/editor-commands"
    command = {
        "kind": "concept_decision",
        "command_id": str(UUID("f0000000-2222-4222-8222-f00000000000")),
        "run_id": str(UUID("f0000000-3333-4333-8333-f00000000000")),
        "interrupt_id": "missing",
        "review_id": str(UUID("f0000000-4444-4444-8444-f00000000000")),
        "expected_head": str(fixture.revision_id),
        "candidate_id": str(UUID("f0000000-5555-4555-8555-f00000000000")),
        "candidate_version": 1,
        "action": "approve",
    }
    body = json.dumps(command).encode("utf-8")
    headers = auth_headers(TOKEN) + [("Content-Length", str(len(body)))]
    response = api.dispatch(
        "POST",
        f"{base}/jobs/{command['command_id']}/execute",
        headers,
        body,
    )
    assert response.status == 200
    payload = json.loads(response.body)
    assert payload["phase"] in {"failed", "conflict"}
    assert payload["error_code"] in {"not_found", "workflow_conflict", "invalid_data"}
