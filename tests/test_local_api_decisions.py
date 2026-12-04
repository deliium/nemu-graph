"""Concept snapshot staging and decision admission tests."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import support
from conftest import clean_environment
from local_api_support import auth_headers, publish_api_fixture
from review_support import (
    make_published_review_fixture,
    open_service,
    published_start_request,
    write_decision,
)
from test_concept_acceptance import sample_project

from nemu_graph.cli import main as cli_main
from nemu_graph.domain.incremental_review import (
    PageReviewTargetV1,
    PublishedBaselineV1,
    RevisionDecisionV1,
)
from nemu_graph.errors import NotFoundError, WorkflowConflictError
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.revision_reviews import RevisionReviewRepository
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.transport import workflow_runtime as transport_runtime
from nemu_graph.transport.local_api import LocalApiApp
from nemu_graph.transport.local_api_commands import LocalApiCommands
from nemu_graph.transport.local_api_models import ReviewDecisionCommandV1
from nemu_graph.transport.local_api_reads import LocalApiReads
from nemu_graph.transport.review_baseline import build_published_review_baseline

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


# -- durable terminal review identity, replay and concurrency -----------------


def _pending_review(tmp_path: Path):
    fixture = make_published_review_fixture(tmp_path)
    request = published_start_request(fixture, PageReviewTargetV1(page_id=fixture.page_ids[1]))
    baseline = build_published_review_baseline(
        fixture.workspace.root,
        PublishedBaselineV1(
            direction_id=fixture.direction_id,
            layout_id=fixture.layout_id,
            export_id=fixture.export_id,
            preset="compact",
        ),
    )
    service, repository = open_service(fixture.workspace)
    status = service.start(request, baseline)
    assert status.active_interrupt_id is not None
    assert status.candidate_id is not None
    return fixture, repository, request, status


def _approval(status, head: UUID, *, decision_id: UUID | None = None) -> RevisionDecisionV1:
    return RevisionDecisionV1(
        decision_id=decision_id or uuid4(),
        review_id=status.review_id,
        round=status.round,
        expected_creative_head=head,
        expected_incremental_revision_id=None,
        candidate_id=status.candidate_id,
        candidate_digest=status.candidate_digest,
        actor_id=ACTOR,
        action="approve",
    )


def _cli_decide(fixture, run_id: UUID, interrupt_id: str, decision: RevisionDecisionV1) -> int:
    relative = write_decision(fixture, decision)
    return cli_main(
        [
            "review",
            "decide",
            "--project-root",
            str(fixture.workspace.root),
            "--run-id",
            str(run_id),
            "--interrupt-id",
            interrupt_id,
            "--decision-file",
            relative,
        ]
    )


def _review_app(fixture, *, actor: UUID = ACTOR) -> LocalApiApp:
    return LocalApiApp(
        fixture.workspace.root,
        token=TOKEN,
        port=8765,
        commands=True,
        actor_id=actor,
    )


def _command_payload(decision: RevisionDecisionV1, run_id: UUID, interrupt_id: str) -> dict:
    return {
        "kind": "review_decision",
        "command_id": str(decision.decision_id),
        "run_id": str(run_id),
        "interrupt_id": interrupt_id,
        "round": decision.round,
        "expected_creative_head": str(decision.expected_creative_head),
        "expected_incremental_revision_id": (
            None
            if decision.expected_incremental_revision_id is None
            else str(decision.expected_incremental_revision_id)
        ),
        "candidate_id": str(decision.candidate_id),
        "candidate_digest": decision.candidate_digest,
        "action": decision.action,
        "edit": None if decision.edit is None else decision.edit.model_dump(mode="json"),
    }


def _execute_path(fixture, command_id: UUID) -> str:
    project_id = fixture.workspace.descriptor().project_id
    return f"/v1/projects/{project_id}/editor-commands/jobs/{command_id}/execute"


def _decided_review(tmp_path: Path):
    fixture, repository, request, pending = _pending_review(tmp_path)
    decision = _approval(pending, fixture.head)
    assert _cli_decide(fixture, request.run_id, str(pending.active_interrupt_id), decision) == 0
    recorded = repository.find_round_decision(request.run_id, pending.round)
    assert recorded is not None and recorded.decision_id == decision.decision_id
    accepted = repository.accepted(fixture.chapter_id)
    assert accepted is not None
    return fixture, repository, request, pending, decision, recorded, accepted


def test_terminal_cli_decision_replays_through_a_fresh_api_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture, repository, request, pending, decision, recorded, accepted = _decided_review(tmp_path)

    def _forbidden(self, edit):  # pragma: no cover - only reached on regression
        raise AssertionError("terminal replay must not read overlay bytes")

    monkeypatch.setattr(
        "nemu_graph.services.revision_review_runs.RevisionReviewService._overlay_bytes",
        _forbidden,
    )
    app = _review_app(fixture)
    payload = _command_payload(decision, request.run_id, str(pending.active_interrupt_id))
    path = _execute_path(fixture, decision.decision_id)

    first = _post(app, path, payload)
    assert first.status == 200, first.body
    body = json.loads(first.body)
    assert body["phase"] == "succeeded", body
    assert body["result"]["status"] == "completed"

    replay = _post(app, path, payload)
    assert replay.status == 200, replay.body
    assert json.loads(replay.body)["phase"] == "succeeded"

    reopened = RevisionReviewRepository(Workspace(fixture.workspace.root))
    stored = reopened.find_round_decision(request.run_id, pending.round)
    assert stored is not None and stored.decision_id == recorded.decision_id
    pointer = reopened.accepted(fixture.chapter_id)
    assert pointer is not None and pointer.revision_id == accepted.revision_id


def test_persisted_decision_mismatches_are_rejected_without_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture, _repository, request, pending, decision, recorded, accepted = _decided_review(tmp_path)
    second_request = published_start_request(
        fixture, PageReviewTargetV1(page_id=fixture.page_ids[2]), run_id=uuid4()
    )
    baseline = build_published_review_baseline(
        fixture.workspace.root,
        PublishedBaselineV1(
            direction_id=fixture.direction_id,
            layout_id=fixture.layout_id,
            export_id=fixture.export_id,
            preset="compact",
        ),
    )
    service, _ = open_service(fixture.workspace)
    second = service.start(second_request, baseline)
    assert second.active_interrupt_id is not None

    def _forbidden(self, edit):  # pragma: no cover - only reached on regression
        raise AssertionError("persisted decision validation must precede overlay reads")

    monkeypatch.setattr(
        "nemu_graph.services.revision_review_runs.RevisionReviewService._overlay_bytes",
        _forbidden,
    )

    cases = {
        "actor": (
            request.run_id,
            str(pending.active_interrupt_id),
            decision.model_copy(update={"actor_id": uuid4()}),
        ),
        "body": (
            request.run_id,
            str(pending.active_interrupt_id),
            decision.model_copy(update={"candidate_digest": "b" * 64}),
        ),
        "interrupt": (request.run_id, "another-interrupt", decision),
        "run": (
            second_request.run_id,
            str(second.active_interrupt_id),
            decision,
        ),
    }
    for name, (run_id, interrupt_id, mutated) in cases.items():
        copy_root = tmp_path / f"copy-{name}"
        shutil.copytree(fixture.workspace.root, copy_root)
        with pytest.raises((WorkflowConflictError, NotFoundError)):
            transport_runtime.review_decide_command(copy_root, run_id, interrupt_id, mutated)
        reopened = RevisionReviewRepository(Workspace(copy_root))
        stored = reopened.find_round_decision(request.run_id, pending.round)
        assert stored is not None and stored.decision_id == recorded.decision_id
        pointer = reopened.accepted(fixture.chapter_id)
        assert pointer is not None and pointer.revision_id == accepted.revision_id
        if name == "run":
            assert reopened.find_round_decision(second_request.run_id, second.round) is None


_RACE_SITECUSTOMIZE = """
import os
import time
from contextlib import contextmanager
from pathlib import Path

import nemu_graph.transport.workflow_runtime as runtime

_real = runtime.review_invocation_gate
_marker = Path(os.environ["RACE_MARKER"])
_release = Path(os.environ["RACE_RELEASE"])


@contextmanager
def _gate(root):
    _marker.write_text("arrived", encoding="utf-8")
    deadline = time.monotonic() + 30
    while not _release.exists():
        if time.monotonic() > deadline:
            raise SystemExit(97)
        time.sleep(0.005)
    with _real(root):
        yield


runtime.review_invocation_gate = _gate
"""


def _wait_for(path: Path, process: subprocess.Popen[str]) -> None:
    deadline = time.monotonic() + 30
    while not path.exists():
        if process.poll() is not None:
            stdout, stderr = process.communicate()
            raise AssertionError(f"cli exited early: {stdout!r} {stderr!r}")
        if time.monotonic() > deadline:
            process.kill()
            raise AssertionError("cli did not reach the invocation boundary")
        time.sleep(0.005)


def test_cli_and_api_review_decisions_serialize_on_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture, repository, request, pending = _pending_review(tmp_path)
    cli_decision = _approval(pending, fixture.head)
    api_decision = _approval(pending, fixture.head)
    relative = write_decision(fixture, cli_decision)

    app = _review_app(fixture)
    api_payload = _command_payload(api_decision, request.run_id, str(pending.active_interrupt_id))
    reserved = app.commands.reserve(ReviewDecisionCommandV1.model_validate(api_payload))
    assert reserved.phase == "reserved"

    site_dir = tmp_path / "race-site"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(_RACE_SITECUSTOMIZE, encoding="utf-8")
    marker = tmp_path / "race-arrived"
    release = tmp_path / "race-release"
    env = clean_environment()
    env["PYTHONPATH"] = str(site_dir) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    env["RACE_MARKER"] = str(marker)
    env["RACE_RELEASE"] = str(release)
    nemu_script = Path(sys.executable).with_name("nemu")
    process = subprocess.Popen(
        [
            str(nemu_script),
            "review",
            "decide",
            "--project-root",
            str(fixture.workspace.root),
            "--run-id",
            str(request.run_id),
            "--interrupt-id",
            str(pending.active_interrupt_id),
            "--decision-file",
            relative,
        ],
        cwd=str(tmp_path),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    _wait_for(marker, process)

    real_gate = transport_runtime.review_invocation_gate
    api_holding = threading.Event()

    @contextmanager
    def _instrumented_gate(root):
        with real_gate(root):
            api_holding.set()
            yield

    monkeypatch.setattr(transport_runtime, "review_invocation_gate", _instrumented_gate)
    responses: dict[str, object] = {}

    def _execute_api() -> None:
        responses["response"] = _post(
            app, _execute_path(fixture, api_decision.decision_id), api_payload
        )

    worker = threading.Thread(target=_execute_api, daemon=True)
    worker.start()
    assert api_holding.wait(timeout=30)
    release.write_text("go", encoding="utf-8")

    worker.join(timeout=60)
    assert not worker.is_alive()
    _stdout, stderr = process.communicate(timeout=60)
    assert process.returncode != 0
    assert "workflow_conflict" in stderr

    response = responses["response"]
    assert response.status == 200
    body = json.loads(response.body)
    assert body["phase"] == "succeeded", body
    assert body["result"]["status"] == "completed"

    reopened = RevisionReviewRepository(Workspace(fixture.workspace.root))
    stored = reopened.find_round_decision(request.run_id, pending.round)
    assert stored is not None and stored.decision_id == api_decision.decision_id
    pointer = reopened.accepted(fixture.chapter_id)
    assert pointer is not None
    assert pointer.revision_id == pending.candidate_id
    workspace = Workspace(fixture.workspace.root)
    store = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
    assert store.head_revision_id() == fixture.head
