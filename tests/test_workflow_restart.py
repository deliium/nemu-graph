"""Real process restart, crash recovery, and concurrent admission coverage."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import support
from conftest import clean_environment

from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository

REPO_ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
NEMU_SCRIPT = Path(sys.executable).with_name("nemu")


def _env() -> dict[str, str]:
    env = clean_environment()
    env["PYTHONPATH"] = str(TESTS)
    return env


def _run(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(NEMU_SCRIPT), *args],
        cwd=cwd,
        env=_env(),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _child(function: str, *args: object) -> subprocess.CompletedProcess[str]:
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import support; "
        "getattr(support, sys.argv[2])(*sys.argv[3:])"
    )
    return subprocess.run(
        [sys.executable, "-c", code, str(TESTS), function, *map(str, args)],
        cwd=REPO_ROOT,
        env=_env(),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _start_args(
    root: Path,
    run_id: str,
    revision_id: object,
    *extra: str,
) -> list[str]:
    return [
        "workflow",
        "start",
        "--project-root",
        str(root),
        "--run-id",
        run_id,
        "--project-id",
        str(support.PROJECT_ID),
        "--chapter-id",
        str(support.CHAPTER_ID),
        "--revision-id",
        str(revision_id),
        *extra,
    ]


def _status_args(root: Path, run_id: str, *extra: str) -> list[str]:
    return [
        "workflow",
        "status",
        "--project-root",
        str(root),
        "--run-id",
        run_id,
        *extra,
    ]


def _resume_args(root: Path, run_id: str, *extra: str) -> list[str]:
    return [
        "workflow",
        "resume",
        "--project-root",
        str(root),
        "--run-id",
        run_id,
        *extra,
    ]


def _payload(result: subprocess.CompletedProcess[str]) -> dict[str, object]:
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _effect_counts(root: Path, run_id: str) -> dict[str, int]:
    connection = sqlite3.connect(root / ".nemu" / "workflow-effects.sqlite3")
    try:
        rows = connection.execute(
            "SELECT stage, COUNT(*) FROM workflow_effect WHERE run_id = ? GROUP BY stage",
            (run_id,),
        ).fetchall()
    finally:
        connection.close()
    return {str(stage): int(count) for stage, count in rows}


def _stage_receipt(root: Path, run_id: str, stage: str) -> tuple[str, str, bytes]:
    connection = sqlite3.connect(root / ".nemu" / "workflow-effects.sqlite3")
    try:
        row = connection.execute(
            "SELECT artifact_id, payload_sha256, payload FROM workflow_effect "
            "WHERE run_id = ? AND stage = ?",
            (run_id, stage),
        ).fetchone()
    finally:
        connection.close()
    assert row is not None
    return str(row[0]), str(row[1]), bytes(row[2])


def _snapshot_bytes(root: Path) -> dict[str, bytes]:
    paths = [root / "krita" / "page-001.kra"]
    paths.extend(sorted((root / "storyboard" / "revisions").rglob("*.json")))
    return {str(path.relative_to(root)): path.read_bytes() for path in paths}


def test_fresh_process_pause_status_approve_and_terminal_refusal(tmp_path: Path) -> None:
    workspace, revision_id = support.publish_example_project(tmp_path)
    root = workspace.root
    run_id = "d0000000-0000-4000-8000-000000000101"

    paused = _payload(
        _run(
            _start_args(
                root,
                run_id,
                revision_id,
                "--mode",
                "comfyui",
                "--concept",
                "--require-concept-approval",
            ),
            tmp_path,
        )
    )
    assert paused["status"] == "interrupted"
    approval = paused["approval"]
    concept_id = paused["artifact_refs"]["concept"]["artifact_id"]

    observed = _payload(_run(_status_args(root, run_id), tmp_path))
    assert observed["status"] == "interrupted"
    assert observed["approval"]["interrupt_id"] == approval["interrupt_id"]
    assert observed["artifact_refs"]["concept"]["artifact_id"] == concept_id
    assert _effect_counts(root, run_id).get("concept") == 1

    completed = _payload(
        _run(
            _resume_args(
                root,
                run_id,
                "--interrupt-id",
                approval["interrupt_id"],
                "--decision",
                "approve",
            ),
            tmp_path,
        )
    )
    assert completed["status"] == "completed"
    assert _effect_counts(root, run_id).get("render") == 1

    terminal = _payload(_run(_status_args(root, run_id), tmp_path))
    assert terminal["status"] == "completed"
    refused = _run(_resume_args(root, run_id, "--continue"), tmp_path)
    assert refused.returncode == 2
    assert "workflow_conflict" in refused.stderr


def test_rejection_after_restart_creates_no_downstream_effects(tmp_path: Path) -> None:
    workspace, revision_id = support.publish_example_project(tmp_path)
    root = workspace.root
    run_id = "d0000000-0000-4000-8000-000000000102"

    paused = _payload(
        _run(
            _start_args(
                root,
                run_id,
                revision_id,
                "--mode",
                "comfyui",
                "--concept",
                "--require-concept-approval",
            ),
            tmp_path,
        )
    )
    interrupt_id = paused["approval"]["interrupt_id"]
    rejected = _payload(
        _run(
            _resume_args(
                root,
                run_id,
                "--interrupt-id",
                interrupt_id,
                "--decision",
                "reject",
            ),
            tmp_path,
        )
    )
    assert rejected["status"] == "rejected"
    counts = _effect_counts(root, run_id)
    assert counts["concept"] == 1
    for stage in ("direction", "layout", "render", "compose", "review", "export"):
        assert counts.get(stage, 0) == 0


def test_crash_after_approval_decision_requires_a_fresh_decision(tmp_path: Path) -> None:
    workspace, revision_id = support.publish_example_project(tmp_path)
    root = workspace.root
    run_id = "d0000000-0000-4000-8000-000000000103"
    counter = tmp_path / "approval-counter.txt"

    paused = _payload(
        _run(
            _start_args(
                root,
                run_id,
                revision_id,
                "--mode",
                "comfyui",
                "--concept",
                "--require-concept-approval",
            ),
            tmp_path,
        )
    )
    interrupt_id = paused["approval"]["interrupt_id"]

    killed = _child(
        "restart_kill_after_approval_decision",
        root,
        run_id,
        str(support.PROJECT_ID),
        str(support.CHAPTER_ID),
        revision_id,
        counter,
    )
    assert killed.returncode == 75, killed.stderr

    after = _payload(_run(_status_args(root, run_id), tmp_path))
    assert after["status"] == "interrupted"
    assert after["approval"]["interrupt_id"] == interrupt_id
    assert _effect_counts(root, run_id).get("concept") == 1

    continue_refused = _run(_resume_args(root, run_id, "--continue"), tmp_path)
    assert continue_refused.returncode == 2

    completed = _payload(
        _run(
            _resume_args(
                root,
                run_id,
                "--interrupt-id",
                interrupt_id,
                "--decision",
                "approve",
            ),
            tmp_path,
        )
    )
    assert completed["status"] == "completed"
    assert _effect_counts(root, run_id).get("concept") == 1
    assert not counter.exists() or "produce:concept" not in counter.read_text(encoding="utf-8")


def test_process_loss_after_effect_commit_reuses_the_receipt(tmp_path: Path) -> None:
    workspace, revision_id = support.publish_example_project(tmp_path)
    root = workspace.root
    run_id = "d0000000-0000-4000-8000-000000000104"
    counter = tmp_path / "render-counter.txt"
    before = _snapshot_bytes(root)

    killed = _child(
        "restart_kill_after_render_commit",
        root,
        run_id,
        str(support.PROJECT_ID),
        str(support.CHAPTER_ID),
        revision_id,
        counter,
    )
    assert killed.returncode == 73, killed.stderr

    recovered = _payload(_run(_status_args(root, run_id), tmp_path))
    assert recovered["status"] == "recoverable"
    committed_id, committed_digest, committed_payload = _stage_receipt(root, run_id, "render")

    continued = _child(
        "restart_continue_with_counter",
        root,
        run_id,
        str(support.PROJECT_ID),
        str(support.CHAPTER_ID),
        revision_id,
        counter,
    )
    assert continued.returncode == 0, continued.stderr
    completed = _payload(_run(_status_args(root, run_id), tmp_path))
    assert completed["status"] == "completed"
    assert completed["artifact_refs"]["render"]["artifact_id"] == committed_id
    assert _effect_counts(root, run_id).get("render") == 1
    assert _stage_receipt(root, run_id, "render") == (
        committed_id,
        committed_digest,
        committed_payload,
    )
    lines = counter.read_text(encoding="utf-8").splitlines()
    assert lines.count("produce:render") == 1
    assert lines.count("commit:render") == 1
    assert _snapshot_bytes(root) == before


def test_process_loss_before_effect_commit_recomputes_safely(tmp_path: Path) -> None:
    workspace, revision_id = support.publish_example_project(tmp_path)
    root = workspace.root
    run_id = "d0000000-0000-4000-8000-000000000105"
    counter = tmp_path / "render-counter.txt"
    before = _snapshot_bytes(root)

    killed = _child(
        "restart_kill_before_render_commit",
        root,
        run_id,
        str(support.PROJECT_ID),
        str(support.CHAPTER_ID),
        revision_id,
        counter,
    )
    assert killed.returncode == 74, killed.stderr

    recovered = _payload(_run(_status_args(root, run_id), tmp_path))
    assert recovered["status"] == "recoverable"
    assert "render" not in recovered["artifact_refs"]
    assert _effect_counts(root, run_id).get("render", 0) == 0

    continued = _child(
        "restart_continue_with_counter",
        root,
        run_id,
        str(support.PROJECT_ID),
        str(support.CHAPTER_ID),
        revision_id,
        counter,
    )
    assert continued.returncode == 0, continued.stderr
    completed = _payload(_run(_status_args(root, run_id), tmp_path))
    assert completed["status"] == "completed"
    assert _effect_counts(root, run_id).get("render") == 1
    assert counter.read_text(encoding="utf-8").count("produce:render") == 2
    assert _snapshot_bytes(root) == before


def test_concurrent_resume_admits_at_most_one_decision(tmp_path: Path) -> None:
    workspace, revision_id = support.publish_example_project(tmp_path)
    root = workspace.root
    run_id = "d0000000-0000-4000-8000-000000000106"

    paused = _payload(
        _run(
            _start_args(
                root,
                run_id,
                revision_id,
                "--mode",
                "comfyui",
                "--concept",
                "--require-concept-approval",
            ),
            tmp_path,
        )
    )
    interrupt_id = paused["approval"]["interrupt_id"]
    decision = _resume_args(
        root,
        run_id,
        "--interrupt-id",
        interrupt_id,
        "--decision",
        "approve",
    )

    repository = WorkflowRuntimeRepository(root)
    with repository.open(initialize=False):
        busy = _run(decision, tmp_path)
        assert busy.returncode == 1
        assert "workflow_busy" in busy.stderr

    accepted = _payload(_run(decision, tmp_path))
    assert accepted["status"] == "completed"
    assert _effect_counts(root, run_id).get("render") == 1

    refused = _run(decision, tmp_path)
    assert refused.returncode == 2

    # The run registered in one project root is not visible from another.
    other_root = tmp_path / "other-project"
    other_root.mkdir()
    missing = _run(_status_args(other_root, run_id), tmp_path)
    assert missing.returncode == 2
    assert "not_found" in missing.stderr


def test_structured_process_loss_after_result_commit_does_not_redispatch(
    tmp_path: Path,
) -> None:
    workspace, revision_id = support.publish_example_project(tmp_path)
    root = workspace.root
    run_id = "d0000000-0000-4000-8000-000000000107"
    counter = tmp_path / "structured-counter.txt"

    killed = _child(
        "restart_structured_kill_after_result",
        root,
        run_id,
        str(support.PROJECT_ID),
        str(support.CHAPTER_ID),
        revision_id,
        counter,
    )
    assert killed.returncode == 80, killed.stderr

    recovered = _payload(_run(_status_args(root, run_id), tmp_path))
    assert recovered["status"] == "recoverable"
    assert _effect_counts(root, run_id) == {}
    assert counter.read_text(encoding="utf-8").splitlines() == ["generate:script_parse"]

    continued = _child("restart_structured_continue", root, run_id, counter)
    assert continued.returncode == 0, continued.stderr

    completed = _payload(_run(_status_args(root, run_id), tmp_path))
    assert completed["status"] == "completed"
    counts = _effect_counts(root, run_id)
    assert counts.get("script_parse") == 1
    assert counts.get("narrative_plan") == 1
    assert counts.get("continuity") == 1

    lines = counter.read_text(encoding="utf-8").splitlines()
    assert lines.count("generate:script_parse") == 1
    assert "dispatch:script_parse" not in lines
    assert lines.count("dispatch:narrative_plan") == 1
    assert lines.count("dispatch:continuity") == 1


def test_story_plan_process_loss_after_publication_finishes_the_receipt(
    tmp_path: Path,
) -> None:
    import shutil

    workspace, revision_id = support.publish_example_project(tmp_path)
    scripts = workspace.root / "scripts"
    scripts.mkdir(exist_ok=True)
    shutil.copyfile(
        TESTS / "fixtures" / "chapter-story-plan.md", scripts / "chapter.md"
    )
    run_id = "d0000000-0000-4000-8000-0000000000c1"
    counter = tmp_path / "dispatch.log"

    child = _child(
        "restart_story_plan_kill_after_publish",
        workspace.root,
        run_id,
        revision_id,
        counter,
    )
    assert child.returncode == 81
    dispatched = len(counter.read_text(encoding="utf-8").splitlines())
    assert dispatched > 0

    before = _run(
        [
            "workflow",
            "status",
            "--project-root",
            str(workspace.root),
            "--run-id",
            run_id,
        ],
        REPO_ROOT,
    )
    assert before.returncode == 0, before.stderr
    assert json.loads(before.stdout)["status"] == "recoverable"

    # The artifact and its run association are committed; only the receipt
    # acknowledgment was lost. Replay must not need the source or a provider.
    resumed = _run(
        [
            "workflow",
            "resume",
            "--project-root",
            str(workspace.root),
            "--run-id",
            run_id,
            "--continue",
        ],
        REPO_ROOT,
    )
    assert resumed.returncode == 0, resumed.stderr
    status = json.loads(resumed.stdout)
    assert status["status"] == "completed"
    assert len(counter.read_text(encoding="utf-8").splitlines()) == dispatched

    read = _run(
        [
            "workflow",
            "story-plan",
            "--project-root",
            str(workspace.root),
            "--run-id",
            run_id,
        ],
        REPO_ROOT,
    )
    assert read.returncode == 0, read.stderr
    assert json.loads(read.stdout)["story_plan"]["pages"]
