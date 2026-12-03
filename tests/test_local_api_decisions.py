"""Concept snapshot staging and decision admission tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import support
from local_api_support import auth_headers, publish_api_fixture
from test_concept_acceptance import sample_project

from nemu_graph.errors import WorkflowConflictError
from nemu_graph.repositories.revision_reviews import RevisionReviewRepository
from nemu_graph.transport import workflow_runtime as transport_runtime
from nemu_graph.transport.local_api import LocalApiApp
from nemu_graph.transport.local_api_commands import LocalApiCommands
from nemu_graph.transport.local_api_models import ReviewDecisionCommandV1
from nemu_graph.transport.local_api_reads import LocalApiReads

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


def _post(api: LocalApiApp, path: str, payload: object) -> object:
    body = json.dumps(payload).encode("utf-8")
    headers = auth_headers(TOKEN) + [("Content-Length", str(len(body)))]
    return api.dispatch("POST", path, headers, body)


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


def test_concept_snapshot_registers_a_fresh_artist_round(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, projects, revision, story = sample_project.__wrapped__(tmp_path)
    bindings = {
        "schema_version": 1,
        "project_id": str(workspace.descriptor().project_id),
        "creative_revision_id": str(revision),
        "chapters": [],
        "concept_preset": {
            "id": "concept",
            "concept_input_path": "visual_bible/inputs/costume.json",
            "story_plan_id": story.plan_id,
            "planner": "fixture",
            "fixture_replies_path": "visual_bible/inputs/artist-replies.json",
            "retry_budget": 1,
        },
    }
    (workspace.root / "editor-bindings.json").write_text(json.dumps(bindings))
    app = LocalApiApp(
        workspace.root,
        token=TOKEN,
        port=8765,
        commands=True,
        actor_id=ACTOR,
        bindings_path="editor-bindings.json",
    )
    fixtures = Path(__file__).parent / "fixtures/visual_bible/v1/media"
    snapshots = {}
    for name, identifier in (
        ("costume-a.png", UUID("f0000000-6666-4666-8666-f00000000001")),
        ("costume-b.png", UUID("f0000000-6666-4666-8666-f00000000002")),
    ):
        data = (fixtures / name).read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        response = _put(
            app,
            (
                f"/v1/projects/{workspace.descriptor().project_id}/editor-commands/"
                f"concept-snapshots/{identifier}"
            ),
            data,
            digest,
        )
        assert response.status == 201, response.body
        snapshots[name] = identifier

    captured = {}

    def fake_start(root, options, service):
        captured["options"] = options
        path = Path(root) / options.media_input
        captured["manifest"] = path.read_bytes()
        return SimpleNamespace(status="interrupted")

    monkeypatch.setattr(transport_runtime, "start_concept_workflow", fake_start)
    monkeypatch.setattr(transport_runtime, "open_workflow_service", lambda root: SimpleNamespace())
    command = {
        "kind": "concept_snapshot",
        "command_id": str(uuid4()),
        "expected_head": str(revision),
        "chapter_id": str(story.plan.chapter_id),
        "run_id": str(uuid4()),
        "round": 0,
        "snapshot_id": str(snapshots["costume-a.png"]),
        "sheets": [
            {
                "alternative_key": "90000000-0000-4000-8000-000000000001",
                "sheet_kind": "costume",
                "asset_id": str(uuid4()),
                "asset_version": 1,
                "snapshot_id": str(snapshots["costume-a.png"]),
            },
            {
                "alternative_key": "90000000-0000-4000-8000-000000000002",
                "sheet_kind": "costume",
                "asset_id": str(uuid4()),
                "asset_version": 1,
                "snapshot_id": str(snapshots["costume-b.png"]),
            },
        ],
    }
    response = _post(
        app,
        f"/v1/projects/{workspace.descriptor().project_id}/editor-commands/jobs/"
        f"{command['command_id']}/execute",
        command,
    )
    assert response.status == 200, response.body
    payload = json.loads(response.body)
    assert payload["phase"] == "succeeded", payload
    assert payload["result"]["status"] == "interrupted"
    assert captured["options"].media == "artist"
    assert captured["options"].planner == "fixture"
    assert captured["options"].media_input.startswith("visual_bible/inputs/")
    manifest = json.loads(captured["manifest"])
    assert manifest["rounds"][0]["round"] == 0
    assert len(manifest["rounds"][0]["alternatives"]) == 2
    assert all(
        sheet["path"].startswith(".nemu/assets/")
        for alternative in manifest["rounds"][0]["alternatives"]
        for sheet in alternative["sheets"]
    )
    media_path = workspace.root / captured["options"].media_input
    assert media_path.read_bytes() == captured["manifest"]
    assert payload["result"]["media_sha256"] == hashlib.sha256(captured["manifest"]).hexdigest()
    assert payload["result"]["media_input_reused"] is False


def test_review_replay_with_a_different_identity_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = publish_api_fixture(tmp_path)
    reads = LocalApiReads.open(fixture.workspace.root, bindings_path=fixture.bindings_path)
    commands = LocalApiCommands(
        fixture.workspace.root,
        reads,
        actor_id=ACTOR,
        enabled=True,
    )
    run_id = UUID("f0000000-7777-4777-8777-f00000000000")
    prior = SimpleNamespace(
        run_id=run_id,
        round=0,
        interrupt_id="a-different-interrupt",
    )
    monkeypatch.setattr(
        RevisionReviewRepository,
        "get_round",
        lambda self, run, round_number: SimpleNamespace(review_id=uuid4()),
    )
    monkeypatch.setattr(
        RevisionReviewRepository,
        "get_decision",
        lambda self, decision_id: prior,
    )
    command = ReviewDecisionCommandV1(
        kind="review_decision",
        command_id=UUID("f0000000-8888-4888-8888-f00000000000"),
        run_id=run_id,
        interrupt_id="the-requested-interrupt",
        round=0,
        expected_creative_head=fixture.revision_id,
        expected_incremental_revision_id=None,
        candidate_id=UUID("f0000000-9999-4999-8999-f00000000000"),
        candidate_digest="a" * 64,
        action="approve",
    )
    with pytest.raises(WorkflowConflictError):
        commands._review_decision(command)
