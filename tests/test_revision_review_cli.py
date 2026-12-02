"""Installed CLI acceptance for review, preview, and restart."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from conftest import clean_environment
from review_support import (
    EDGES,
    make_review_fixture,
    start_request,
    write_decision,
    write_start_request,
)

from nemu_graph.cli import main
from nemu_graph.domain.incremental_review import (
    DialoguePlacementEditV1,
    PageReviewTargetV1,
    RevisionDecisionV1,
)
from nemu_graph.repositories.revision_reviews import RevisionReviewRepository


def _run(*arguments: str) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = main(list(arguments))
    return code, stdout.getvalue(), stderr.getvalue()


def _prepare(tmp_path: Path):
    fixture = make_review_fixture(tmp_path)
    request = start_request(
        fixture, PageReviewTargetV1(page_id=fixture.page_ids[0])
    )
    relative = write_start_request(fixture, request)
    repository = RevisionReviewRepository(fixture.workspace)
    return fixture, repository, request, relative


def _start_cli(fixture, request, request_file):
    root = str(fixture.workspace.root)
    code, stdout, stderr = _run(
        "workflow",
        "review-start",
        "--project-root",
        root,
        "--request-file",
        request_file,
    )
    assert code == 0, stderr
    return root, json.loads(stdout)


def test_full_cli_flow_start_status_preview_revise_approve(tmp_path) -> None:
    fixture, repository, request, request_file = _prepare(tmp_path)
    root, started = _start_cli(fixture, request, request_file)
    assert started["status"] == "interrupted"

    code, stdout, stderr = _run(
        "workflow", "review-status", "--project-root", root, str(request.run_id)
    )
    assert code == 0, stderr
    current = json.loads(stdout)
    assert current["active_interrupt"]["kind"] == "revision_review"

    code, stdout, stderr = _run(
        "workflow",
        "review-preview",
        "--project-root",
        root,
        str(request.run_id),
        "--candidate",
        current["candidate"]["id"],
    )
    assert code == 0, stderr
    manifest = json.loads(stdout)
    assert manifest["candidate_id"] == current["candidate"]["id"]

    edit = DialoguePlacementEditV1(
        page_id=fixture.page_ids[0],
        panel_id=fixture.panel_ids[0],
        text_id=fixture.page_ids[0],
        box=EDGES,
        anchor="left",
    )
    decision = {
        "schema_version": 1,
        "decision_id": str(uuid4()),
        "review_id": current["review_id"],
        "round": current["round"],
        "expected_creative_head": str(fixture.head),
        "candidate_id": current["candidate"]["id"],
        "candidate_digest": current["candidate"]["digest"],
        "actor_id": str(uuid4()),
        "action": "revise",
        "edit": edit.model_dump(mode="json"),
    }
    relative = write_decision(
        fixture, RevisionDecisionV1.model_validate(decision)
    )
    code, stdout, stderr = _run(
        "workflow",
        "review-resume",
        "--project-root",
        root,
        str(request.run_id),
        "--interrupt-id",
        current["active_interrupt"]["id"],
        "--decision-file",
        relative,
    )
    assert code == 0, stderr
    revised = json.loads(stdout)
    assert revised["round"] == 1

    approve = dict(decision)
    approve.update(
        {
            "decision_id": str(uuid4()),
            "review_id": revised["review_id"],
            "round": revised["round"],
            "candidate_id": revised["candidate"]["id"],
            "candidate_digest": revised["candidate"]["digest"],
            "action": "approve",
        }
    )
    approve.pop("edit")
    approve_path = write_decision(
        fixture, RevisionDecisionV1.model_validate(approve)
    )
    code, stdout, stderr = _run(
        "workflow",
        "review-resume",
        "--project-root",
        root,
        str(request.run_id),
        "--interrupt-id",
        revised["active_interrupt"]["id"],
        "--decision-file",
        approve_path,
    )
    assert code == 0, stderr
    assert json.loads(stdout)["status"] == "completed"
    assert repository.accepted(fixture.chapter_id) is not None

    code, stdout, stderr = _run(
        "workflow", "review-usage", "--project-root", root, str(request.run_id)
    )
    assert code == 0, stderr
    assert json.loads(stdout)["stages"]


def test_continue_refuses_an_unanswered_human_gate(tmp_path) -> None:
    fixture, repository, request, request_file = _prepare(tmp_path)
    root, _ = _start_cli(fixture, request, request_file)
    code, _, stderr = _run(
        "workflow",
        "review-resume",
        "--project-root",
        root,
        str(request.run_id),
        "--continue",
    )
    assert code != 0
    assert "workflow_conflict" in stderr


def test_review_resume_requires_exclusive_mode(tmp_path) -> None:
    fixture, repository, request, request_file = _prepare(tmp_path)
    root, _ = _start_cli(fixture, request, request_file)
    with pytest.raises(SystemExit):
        main(
            [
                "workflow",
                "review-resume",
                "--project-root",
                root,
                str(request.run_id),
            ]
        )
    with pytest.raises(SystemExit):
        main(
            [
                "workflow",
                "review-resume",
                "--project-root",
                root,
                str(request.run_id),
                "--continue",
                "--interrupt-id",
                "x",
            ]
        )


def test_socket_disabled_child_can_read_review_status(tmp_path) -> None:
    fixture, repository, request, request_file = _prepare(tmp_path)
    root, _ = _start_cli(fixture, request, request_file)
    del repository
    script = """
import sys
import pytest_socket
pytest_socket.disable_socket(allow_unix_socket=True)
import socket
try:
    socket.socket(socket.AF_INET, socket.SOCK_STREAM)
except pytest_socket.SocketBlockedError:
    pass
else:
    raise SystemExit(9)
from nemu_graph.cli import main
raise SystemExit(main(sys.argv[1:]))
"""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            "workflow",
            "review-status",
            "--project-root",
            root,
            str(request.run_id),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env=clean_environment(),
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["run_id"] == str(request.run_id)
