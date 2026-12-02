"""Installed CLI acceptance for review, preview, and restart."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
import support
from conftest import clean_environment
from review_support import (
    make_published_review_fixture,
    published_start_request,
    write_decision,
    write_start_request,
)

from nemu_graph.cli import main
from nemu_graph.domain.incremental_review import (
    ConceptReviewTargetV1,
    DialoguePlacementEditV1,
    PageReviewTargetV1,
    PublishedBaselineV1,
    RevisionDecisionV1,
)
from nemu_graph.domain.structural_nemu import NormalizedEdgesV1
from nemu_graph.domain.values import VersionRef
from nemu_graph.repositories.revision_reviews import RevisionReviewRepository
from nemu_graph.services.revision_dependencies import snapshot_from_payload
from nemu_graph.transport.review_baseline import build_published_review_baseline


def _run(*arguments: str) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = main(list(arguments))
    return code, stdout.getvalue(), stderr.getvalue()


def _text_target(fixture):
    from nemu_graph.transport.review_stage_context import (
        load_review_stage_context,
    )

    context = load_review_stage_context(
        fixture.workspace.root, fixture.direction_id, fixture.layout_id
    )
    layout = next(
        item for item in context.layouts if any(panel.texts for panel in item.panels)
    )
    panel = next(item for item in layout.panels if item.texts)
    return layout.page_id, panel.panel_id, panel.texts[0].text_id


def _prepare(tmp_path: Path):
    fixture = make_published_review_fixture(tmp_path)
    page_id, _panel_id, _text_id = _text_target(fixture)
    request = published_start_request(
        fixture, PageReviewTargetV1(page_id=page_id)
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

    page_id, panel_id, text_id = _text_target(fixture)
    edit = DialoguePlacementEditV1(
        page_id=page_id,
        panel_id=panel_id,
        text_id=text_id,
        box=NormalizedEdgesV1(
            x0_num=0, x1_num=9, x_den=10, y0_num=0, y1_num=9, y_den=10
        ),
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
    preview = subprocess.run(
        [
            sys.executable,
            "-m",
            "nemu_graph",
            "workflow",
            "review-preview",
            "--project-root",
            root,
            str(request.run_id),
            "--candidate",
            revised["candidate"]["id"],
            "--member",
            "page",
        ],
        capture_output=True,
        timeout=60,
        env=clean_environment(),
        check=False,
    )
    assert preview.returncode == 0, preview.stderr.decode()
    assert preview.stdout.startswith(b"\x89PNG\r\n\x1a\n")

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


def test_layout_revise_runs_the_real_structural_path(tmp_path) -> None:
    from nemu_graph.layout.templates import ranked_candidates
    from nemu_graph.transport.review_stage_context import (
        load_review_stage_context,
    )

    fixture = make_published_review_fixture(tmp_path)
    context = load_review_stage_context(
        fixture.workspace.root, fixture.direction_id, fixture.layout_id
    )
    page_input = None
    current = None
    template_id = None
    for candidate_input, candidate_layout in zip(
        context.structural_pages, context.layouts, strict=True
    ):
        alternative = next(
            (
                candidate
                for candidate in ranked_candidates(candidate_input)
                if candidate.template_id != candidate_layout.template_id
            ),
            None,
        )
        if alternative is not None:
            page_input = candidate_input
            current = candidate_layout
            template_id = alternative.template_id
            break
    assert page_input is not None and current is not None and template_id is not None
    request = published_start_request(
        fixture, PageReviewTargetV1(page_id=current.page_id)
    )
    relative = write_start_request(fixture, request)
    root, started = _start_cli(fixture, request, relative)
    decision = {
        "schema_version": 1,
        "decision_id": str(uuid4()),
        "review_id": started["review_id"],
        "round": started["round"],
        "expected_creative_head": str(fixture.head),
        "candidate_id": started["candidate"]["id"],
        "candidate_digest": started["candidate"]["digest"],
        "actor_id": str(uuid4()),
        "action": "revise",
        "edit": {
            "kind": "layout",
            "page_id": str(current.page_id),
            "template_id": template_id,
            "crops": [],
        },
    }
    path = write_decision(fixture, RevisionDecisionV1.model_validate(decision))
    code, stdout, stderr = _run(
        "workflow",
        "review-resume",
        "--project-root",
        root,
        str(request.run_id),
        "--interrupt-id",
        started["active_interrupt"]["id"],
        "--decision-file",
        path,
    )
    assert code == 0, stderr
    revised = json.loads(stdout)
    assert revised["round"] == 1
    assert f"geometry:{current.page_id}" in revised["required_nodes"]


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


def test_concept_review_defers_to_the_native_command(tmp_path) -> None:
    fixture = make_published_review_fixture(tmp_path)
    baseline = PublishedBaselineV1(
        direction_id=fixture.direction_id,
        layout_id=fixture.layout_id,
        export_id=fixture.export_id,
        preset="compact",
    )
    data = build_published_review_baseline(fixture.workspace.root, baseline)
    snapshot = snapshot_from_payload(json.loads(data))
    assert snapshot.concept_slots
    slot = snapshot.concept_slots[0]
    target = ConceptReviewTargetV1(
        slot=slot.slot,
        entry=VersionRef(id=uuid4(), version=int(slot.version)),
        approval=VersionRef(id=uuid4(), version=1),
        candidate_id=uuid4(),
    )
    request = published_start_request(fixture, target)
    request_path = write_start_request(fixture, request)
    root, started = _start_cli(fixture, request, request_path)
    decision = {
        "schema_version": 1,
        "decision_id": str(uuid4()),
        "review_id": started["review_id"],
        "round": started["round"],
        "expected_creative_head": str(fixture.head),
        "candidate_id": started["candidate"]["id"],
        "candidate_digest": started["candidate"]["digest"],
        "actor_id": str(uuid4()),
        "action": "approve",
    }
    decision_path = write_decision(
        fixture, RevisionDecisionV1.model_validate(decision)
    )
    code, _stdout, stderr = _run(
        "workflow",
        "review-resume",
        "--project-root",
        root,
        str(request.run_id),
        "--interrupt-id",
        started["active_interrupt"]["id"],
        "--decision-file",
        decision_path,
    )
    assert code != 0
    assert "workflow_conflict" in stderr


def test_artist_paint_cli_seals_and_serves_the_overlay(tmp_path) -> None:
    fixture = make_published_review_fixture(tmp_path)
    page_id, _panel_id, _text_id = _text_target(fixture)
    request = published_start_request(
        fixture, PageReviewTargetV1(page_id=page_id)
    )
    relative = write_start_request(fixture, request)
    root, started = _start_cli(fixture, request, relative)
    data = support.make_alpha_png(48, 48)
    path = fixture.workspace.root / "krita" / "paint.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    decision = {
        "schema_version": 1,
        "decision_id": str(uuid4()),
        "review_id": started["review_id"],
        "round": started["round"],
        "expected_creative_head": str(fixture.head),
        "candidate_id": started["candidate"]["id"],
        "candidate_digest": started["candidate"]["digest"],
        "actor_id": str(uuid4()),
        "action": "revise",
        "edit": {
            "kind": "artist_paint",
            "scope": "page",
            "page_id": str(page_id),
            "page_slot": "author-page",
            "artist_save_id": str(fixture.head),
            "png_path": "krita/paint.png",
            "png_sha256": hashlib.sha256(data).hexdigest(),
        },
    }
    decision_path = write_decision(
        fixture, RevisionDecisionV1.model_validate(decision)
    )
    code, stdout, stderr = _run(
        "workflow",
        "review-resume",
        "--project-root",
        root,
        str(request.run_id),
        "--interrupt-id",
        started["active_interrupt"]["id"],
        "--decision-file",
        decision_path,
    )
    assert code == 0, stderr
    revised = json.loads(stdout)
    assert revised["round"] == 1
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "nemu_graph",
            "workflow",
            "review-preview",
            "--project-root",
            root,
            str(request.run_id),
            "--candidate",
            revised["candidate"]["id"],
            "--member",
            "overlay:author-page",
        ],
        capture_output=True,
        timeout=60,
        env=clean_environment(),
        check=False,
    )
    assert result.returncode == 0, result.stderr.decode()
    assert result.stdout == data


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
