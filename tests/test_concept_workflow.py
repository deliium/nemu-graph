"""Normal command-line concept runs against the real registry and saver."""

from __future__ import annotations

import json
import subprocess
import sys
from uuid import uuid4

import pytest
from test_concept_planning import evidence as evidence

from nemu_graph.cli import main
from nemu_graph.domain.concept_png import PNG_SIGNATURE
from nemu_graph.domain.concepts import approval_revision_id, encode_concept
from nemu_graph.errors import StorageError
from nemu_graph.repositories.concept_sqlite import SQLiteConceptStore
from nemu_graph.transport.workflow_runtime import open_workflow_service


def _inputs(evidence):
    workspace, _, _, scope, document = evidence
    directory = workspace.root / "visual_bible" / "inputs"
    directory.mkdir(parents=True)
    (directory / "brief.json").write_bytes(encode_concept(document))
    replies = [
        {
            "schema_version": 1,
            "title": "Design alternatives",
            "summary": f"Round {round}",
            "alternatives": [
                {"label": "A", "pitch": "Long collar"},
                {"label": "B", "pitch": "Short collar"},
            ],
        }
        for round in range(3)
    ]
    (directory / "replies.json").write_text(json.dumps({"schema_version": 1, "rounds": replies}))
    run_id = uuid4()
    args = [
        "--run-id",
        str(run_id),
        "--project-id",
        str(scope.project_id),
        "--chapter-id",
        str(scope.chapter_id),
        "--revision-id",
        str(scope.revision_id),
        "--generation",
        "visual-development",
        "--story-plan-id",
        document.story_plan_id,
        "--planner",
        "fixture",
        "--media",
        "fixture",
    ]
    sources = [
        "--concept-input",
        "visual_bible/inputs/brief.json",
        "--fixture-replies",
        "visual_bible/inputs/replies.json",
    ]
    return run_id, args, sources, directory


def _invoke(root, command, *args):
    return main(["workflow", command, "--project-root", str(root), *args])


def _decision(directory, review, candidate, action, *, note=None):
    data = {
        "schema_version": 1,
        "decision_id": str(uuid4()),
        "review_id": review["review_id"],
        "expected_head": review["expected_head"],
        "expected_entry": review["expected_entry"],
        "candidate": candidate,
        "action": action,
        "reviewer_id": str(uuid4()),
        "note": note,
    }
    (directory / "decision.json").write_text(json.dumps(data))
    return data


def _decide(workspace, run_id, review):
    return _invoke(
        workspace.root,
        "concept-decide",
        str(run_id),
        "--interrupt-id",
        review["interrupt_id"],
        "--decision-file",
        "visual_bible/inputs/decision.json",
    )


def test_cli_revises_approves_and_replays_old_decision(evidence, capsysbinary) -> None:
    workspace, _, projects, scope, _ = evidence
    run_id, args, sources, directory = _inputs(evidence)
    assert _invoke(workspace.root, "start", *args, *sources) == 0
    status = json.loads(capsysbinary.readouterr().out)
    assert status["status"] == "interrupted"
    old_review = status["concept_review"]
    assert old_review["review_id"] != old_review["interrupt_id"]
    assert _invoke(workspace.root, "resume", "--run-id", str(run_id), "--continue") == 2
    capsysbinary.readouterr()

    assert _invoke(workspace.root, "concepts", str(run_id)) == 0
    package = json.loads(capsysbinary.readouterr().out)
    assert len(package["candidates"]) == 2
    assert package["review"] == old_review
    asset = package["assets"][0]
    assert "path" not in asset["blob"]
    assert (
        _invoke(
            workspace.root,
            "concept-media",
            str(run_id),
            "--round",
            "0",
            "--asset",
            asset["id"],
            "--asset-version",
            str(asset["version"]),
        )
        == 0
    )
    assert capsysbinary.readouterr().out.startswith(PNG_SIGNATURE)

    revise = _decision(
        directory, old_review, package["candidates"][0]["ref"], "revise", note="Try a darker collar"
    )
    (directory / "brief.json").unlink()
    (directory / "replies.json").unlink()
    (workspace.root / "scripts" / "chapter.md").unlink()
    assert _decide(workspace, run_id, old_review) == 0
    assert json.loads(capsysbinary.readouterr().out)["action"] == "revise"
    assert _invoke(workspace.root, "start", *args) == 0
    waiting = json.loads(capsysbinary.readouterr().out)
    assert waiting["concept_round"] == 1
    new_review = waiting["concept_review"]
    assert new_review["interrupt_id"] != old_review["interrupt_id"]
    assert projects.head_revision_id() == scope.revision_id
    assert _decide(workspace, run_id, old_review) == 0
    assert json.loads(capsysbinary.readouterr().out)["decision_id"] == revise["decision_id"]

    assert _invoke(workspace.root, "concepts", str(run_id)) == 0
    second = json.loads(capsysbinary.readouterr().out)
    assert second["review"] == new_review
    _decision(directory, new_review, second["candidates"][0]["ref"], "approve")
    assert _decide(workspace, run_id, new_review) == 0
    approved = json.loads(capsysbinary.readouterr().out)
    assert str(projects.head_revision_id()) == approved["revision_id"]
    assert _invoke(workspace.root, "status", "--run-id", str(run_id), "--history", "8") == 0
    finished = json.loads(capsysbinary.readouterr().out)
    assert finished["status"] == "completed"
    assert finished["concept_review"] is None


def test_concept_inspection_survives_lost_checkpoint_and_missing_media_has_no_stdout(
    evidence, capsysbinary
) -> None:
    workspace, repository, *_ = evidence
    run_id, args, sources, _ = _inputs(evidence)
    assert _invoke(workspace.root, "start", *args, *sources) == 0
    capsysbinary.readouterr()
    repository.paths.checkpoints.unlink()
    with pytest.raises(StorageError):
        open_workflow_service(workspace.root).status(run_id)
    assert _invoke(workspace.root, "concepts", str(run_id)) == 0
    package = json.loads(capsysbinary.readouterr().out)
    assert "review" not in package
    asset = package["assets"][0]
    (workspace.root / ".nemu" / "assets" / (asset["blob"]["blob_id"] + ".png")).unlink()
    assert (
        _invoke(
            workspace.root,
            "concept-media",
            str(run_id),
            "--round",
            "0",
            "--asset",
            asset["id"],
            "--asset-version",
            str(asset["version"]),
        )
        == 1
    )
    assert capsysbinary.readouterr().out == b""


def test_fresh_process_preview_and_continue_after_approval_commit(
    evidence, capsysbinary, monkeypatch
) -> None:
    workspace, _, projects, _, _ = evidence
    run_id, args, sources, directory = _inputs(evidence)
    assert _invoke(workspace.root, "start", *args, *sources) == 0
    capsysbinary.readouterr()
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "nemu_graph",
            "workflow",
            "concepts",
            "--project-root",
            str(workspace.root),
            str(run_id),
        ],
        capture_output=True,
        check=True,
    )
    package = json.loads(process.stdout)
    review = package["review"]
    command = _decision(directory, review, package["candidates"][0]["ref"], "approve")
    from uuid import UUID

    def fail_ack(*args, **kwargs):
        raise StorageError("injected acknowledgement failure")

    with monkeypatch.context() as patch:
        patch.setattr(SQLiteConceptStore, "finish_decision", fail_ack)
        assert _decide(workspace, run_id, review) == 1
        assert b"workflow_interrupted" in capsysbinary.readouterr().err
    revision_id = approval_revision_id(UUID(command["decision_id"]))
    assert projects.head_revision_id() == revision_id
    assert _invoke(workspace.root, "resume", "--run-id", str(run_id), "--continue") == 0
    assert json.loads(capsysbinary.readouterr().out)["status"] == "completed"
    assert projects.head_revision_id() == revision_id


def test_revision_cap_does_not_consume_review(evidence, capsysbinary) -> None:
    workspace, _, projects, scope, _ = evidence
    run_id, args, sources, directory = _inputs(evidence)
    assert _invoke(workspace.root, "start", *args, *sources) == 0
    capsysbinary.readouterr()
    for round in range(3):
        assert _invoke(workspace.root, "concepts", str(run_id)) == 0
        package = json.loads(capsysbinary.readouterr().out)
        review = package["review"]
        assert review["round"] == round
        _decision(
            directory, review, package["candidates"][0]["ref"], "revise", note="Try a larger collar"
        )
        assert _decide(workspace, run_id, review) == (2 if round == 2 else 0)
        result = capsysbinary.readouterr()
        if round == 2:
            assert b"concept_revision_limit" in result.err
    _decision(directory, review, package["candidates"][0]["ref"], "reject")
    assert _decide(workspace, run_id, review) == 0
    assert projects.head_revision_id() == scope.revision_id
