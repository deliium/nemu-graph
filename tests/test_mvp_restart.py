"""Cross-process and migration checks for the v1-14 MVP surfaces."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import mvp_support
import pytest

from nemu_graph.errors import WorkflowConflictError
from nemu_graph.repositories.revision_reviews import RevisionReviewRepository
from nemu_graph.repositories.workspace import Workspace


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
