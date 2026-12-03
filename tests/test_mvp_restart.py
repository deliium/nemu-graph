"""Cross-process and migration checks for the v1-14 MVP surfaces."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import mvp_support
import pytest
from review_support import (
    decision_for,
    make_published_review_fixture,
    open_service,
    published_start_request,
    write_decision,
)

from nemu_graph.domain.incremental_review import (
    PanelReviewTargetV1,
    PublishedBaselineV1,
    ReviewRenderOptionsV1,
)
from nemu_graph.errors import WorkflowConflictError
from nemu_graph.repositories.revision_reviews import RevisionReviewRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.transport.review_baseline import build_published_review_baseline

REPO_ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent


def _child(function: str, *args: object) -> subprocess.CompletedProcess[str]:
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import support; "
        "getattr(support, sys.argv[2])(*sys.argv[3:])"
    )
    env = dict(__import__("os").environ)
    env["PYTHONPATH"] = str(TESTS)
    return subprocess.run(
        [sys.executable, "-c", code, str(TESTS), function, *map(str, args)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _deferred_published_review(tmp_path: Path):
    fixture = make_published_review_fixture(tmp_path)
    baseline = PublishedBaselineV1(
        direction_id=fixture.direction_id,
        layout_id=fixture.layout_id,
        export_id=fixture.export_id,
        preset="compact",
    )
    data = build_published_review_baseline(fixture.workspace.root, baseline)
    service, repository = open_service(fixture.workspace, render_policy="deferred")
    request = published_start_request(
        fixture,
        PanelReviewTargetV1(page_id=fixture.page_ids[1], panel_id=fixture.panel_ids[1]),
        render=ReviewRenderOptionsV1(
            recipe_id="baseline-v1",
            model="fixture.safetensors",
            model_version="fixture-1",
            seed=7,
            width=64,
            height=64,
        ),
    )
    status = service.start(request, data)
    assert status.render_requirement_id is not None
    return fixture, repository, request, status


def test_review_render_requirement_survives_a_process_crash(tmp_path: Path) -> None:
    fixture, repository, request, waiting = _deferred_published_review(tmp_path)
    requirement_id = str(waiting.render_requirement_id)

    killed = _child(
        "mvp_review_kill_after_requirement",
        fixture.workspace.root,
        str(request.run_id),
        requirement_id,
    )
    assert killed.returncode == 90, killed.stderr

    requirement = repository.get_requirement(__import__("uuid").UUID(requirement_id))
    assert requirement is not None
    assert requirement.status == "published"

    service, _ = open_service(fixture.workspace, render_policy="deferred")
    resumed = service.complete_render(request.run_id, __import__("uuid").UUID(requirement_id))
    assert resumed.status == "interrupted"
    assert resumed.active_interrupt_id is not None
    assert resumed.candidate_id is not None
    assert repository.get_requirement(__import__("uuid").UUID(requirement_id)).status == "published"


def test_review_acceptance_replays_after_a_process_crash(tmp_path: Path) -> None:
    fixture, repository, request, _waiting = _deferred_published_review(tmp_path)
    service, _ = open_service(fixture.workspace, render_policy="deferred")
    requirement_id = __import__("uuid").UUID(
        str(service.status(request.run_id).render_requirement_id)
    )
    candidate = service.complete_render(request.run_id, requirement_id)
    assert candidate.active_interrupt_id is not None
    decision = decision_for(candidate, fixture.head, action="approve")
    decision_path = write_decision(fixture, decision)
    absolute = fixture.workspace.root / decision_path

    killed = _child(
        "mvp_review_kill_after_accept",
        fixture.workspace.root,
        str(request.run_id),
        candidate.active_interrupt_id,
        absolute,
    )
    assert killed.returncode == 91, killed.stderr
    pointer = repository.accepted(fixture.chapter_id)
    assert pointer is not None

    reopened, _ = open_service(fixture.workspace, render_policy="deferred")
    completed = reopened.decide(request.run_id, candidate.active_interrupt_id, decision)
    if completed.status != "completed":
        completed = reopened.continue_run(request.run_id)
    assert completed.status == "completed"
    replay = repository.accepted(fixture.chapter_id)
    assert replay is not None
    assert replay.revision_id == pointer.revision_id


def test_review_policy_survives_a_fresh_repository(tmp_path: Path) -> None:
    root = tmp_path / "project"
    mvp_support.init_project(root)
    run_id = uuid4()
    first = RevisionReviewRepository(Workspace(root))
    assert first.set_policy(run_id, "deferred") == "deferred"
    reopened = RevisionReviewRepository(Workspace(root))
    assert reopened.get_policy(run_id) == "deferred"
    with pytest.raises(WorkflowConflictError):
        reopened.set_policy(run_id, "disabled")
    assert reopened.get_policy(uuid4()) is None


def test_init_replays_in_a_fresh_process(tmp_path: Path) -> None:
    root = tmp_path / "project"
    first = mvp_support.init_project(root)
    script = (
        "import json,sys;"
        "from pathlib import Path;"
        "from nemu_graph.transport.mvp_planning import initialize_project;"
        f"r=initialize_project(Path({str(root)!r}), title='NemuGraph MVP', "
        "chapter_title='The Last Bus');"
        "print(json.dumps(r.to_dict(),sort_keys=True))"
    )
    env = dict(__import__("os").environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    completed = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    import json

    replayed = json.loads(completed.stdout)
    assert replayed == first


def test_unknown_review_schema_does_not_create_state(tmp_path: Path) -> None:
    root = tmp_path / "project"
    mvp_support.init_project(root)
    repository = RevisionReviewRepository(Workspace(root))
    assert repository.schema_version() is None
    assert repository.has_progress() is False
    assert repository.schema_version() is None
    assert not (root / ".nemu" / "revision-review").exists()
