"""CLI entry-point tests (installed script, module form, in-process contract)."""

from __future__ import annotations

import builtins
import json
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import clean_environment

from nemu_graph.cli import main
from nemu_graph.integrations import providers as provider_module

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_ENV = REPO_ROOT / ".env.example"
NEMU_SCRIPT = Path(sys.executable).with_name("nemu")


def _run(
    args: list[str], cwd: Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(NEMU_SCRIPT), *args],
        cwd=cwd,
        env=env or clean_environment(),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_help_succeeds(tmp_path: Path) -> None:
    result = _run(["--help"], tmp_path)

    assert result.returncode == 0
    assert "usage: nemu" in result.stdout


def test_no_arguments_prints_help_and_succeeds(tmp_path: Path) -> None:
    result = _run([], tmp_path)

    assert result.returncode == 0
    assert "usage: nemu" in result.stdout


def test_version_uses_distribution_metadata(tmp_path: Path) -> None:
    result = _run(["--version"], tmp_path)

    assert result.returncode == 0
    assert result.stdout.strip() == "nemu 0.1.0"


def test_config_check_accepts_checked_in_example(tmp_path: Path) -> None:
    before = set(tmp_path.iterdir())

    result = _run(["config-check", "--env-file", str(EXAMPLE_ENV)], tmp_path)

    assert result.returncode == 0
    assert result.stdout == "configuration valid\n"
    assert set(tmp_path.iterdir()) == before


def test_config_check_rejects_invalid_configuration_without_leaking_values(tmp_path: Path) -> None:
    env = clean_environment()
    env["NEMU_RENDER_BACKEND"] = "unsupported"

    result = _run(["config-check"], tmp_path, env)

    assert result.returncode == 2
    assert result.stdout == ""
    payload = json.loads(result.stderr.strip().splitlines()[-1])
    assert payload["event"] == "config_invalid"
    assert payload["error_code"] == "invalid_config"
    assert payload["command"] == "config-check"
    assert "unsupported" not in result.stderr
    assert not (tmp_path / ".nemu").exists()


def test_unknown_flag_uses_usage_exit_code(tmp_path: Path) -> None:
    result = _run(["--definitely-unknown"], tmp_path)

    assert result.returncode == 2


def test_module_entry_point_works(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "nemu_graph", "--help"],
        cwd=tmp_path,
        env=clean_environment(),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0
    assert "usage: nemu" in result.stdout


def test_in_process_config_check_is_offline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NEMU_LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("NEMU_DEEPSEEK_API_KEY", "sk-synthetic-test")
    monkeypatch.setenv("NEMU_DEEPSEEK_BASE_URL", "https://api.example.invalid")

    real_import = builtins.__import__

    def guarded_import(name: str, *args: object, **kwargs: object) -> object:
        if name == "nemu_graph.integrations" or name.startswith("nemu_graph.integrations."):
            raise AssertionError("provider integration must not be imported by config-check")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)

    assert main(["config-check"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "configuration valid\n"
    assert captured.err == ""
    assert not (tmp_path / ".nemu").exists()
    assert not (tmp_path / "workspaces").exists()


def test_in_process_config_check_never_builds_a_provider(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NEMU_LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("NEMU_DEEPSEEK_API_KEY", "sk-synthetic-test")
    monkeypatch.setenv("NEMU_DEEPSEEK_BASE_URL", "https://api.example.invalid")

    def fail_if_built(*args: object, **kwargs: object) -> object:
        raise AssertionError("config-check must not construct a provider")

    monkeypatch.setattr(provider_module, "build_llm_provider", fail_if_built)

    assert main(["config-check"]) == 0
    assert capsys.readouterr().out == "configuration valid\n"


RUN_ID = "d0000000-0000-4000-8000-000000000001"


def _workflow_start_args(workspace: Path, revision_id: object, *extra: str) -> list[str]:
    return [
        "workflow",
        "start",
        "--project-root",
        str(workspace),
        "--run-id",
        RUN_ID,
        "--project-id",
        "11111111-1111-4111-8111-111111111111",
        "--chapter-id",
        "10000000-0000-4000-8000-000000000001",
        "--revision-id",
        str(revision_id),
        *extra,
    ]


def test_workflow_start_and_status_round_trip(tmp_path: Path) -> None:
    import support

    workspace, revision_id = support.publish_example_project(tmp_path)

    started = _run(_workflow_start_args(workspace.root, revision_id), tmp_path)
    assert started.returncode == 0
    payload = json.loads(started.stdout)
    assert payload["status"] == "completed"
    assert payload["mode"] == "structural"
    assert payload["stage_statuses"]["render"] == "skipped"
    assert payload["stage_statuses"]["export"] == "done"

    status = _run(
        [
            "workflow",
            "status",
            "--project-root",
            str(workspace.root),
            "--run-id",
            RUN_ID,
            "--history",
            "2",
        ],
        tmp_path,
    )
    assert status.returncode == 0
    status_payload = json.loads(status.stdout)
    assert status_payload["status"] == "completed"
    assert 0 < len(status_payload["history"]) <= 2


def test_workflow_approval_round_trip_and_default_offline_mode(tmp_path: Path) -> None:
    import support

    workspace, revision_id = support.publish_example_project(tmp_path)
    started = _run(
        _workflow_start_args(
            workspace.root,
            revision_id,
            "--mode",
            "comfyui",
            "--concept",
            "--require-concept-approval",
        ),
        tmp_path,
    )
    assert started.returncode == 0
    payload = json.loads(started.stdout)
    assert payload["status"] == "interrupted"
    approval = payload["approval"]
    assert approval["kind"] == "concept_approval"

    approved = _run(
        [
            "workflow",
            "resume",
            "--project-root",
            str(workspace.root),
            "--run-id",
            RUN_ID,
            "--interrupt-id",
            approval["interrupt_id"],
            "--decision",
            "approve",
        ],
        tmp_path,
    )
    assert approved.returncode == 0
    resumed = json.loads(approved.stdout)
    assert resumed["status"] == "completed"
    assert resumed["stage_statuses"]["render"] == "done"


def test_workflow_exit_codes_and_request_validation(tmp_path: Path) -> None:
    import support

    workspace, revision_id = support.publish_example_project(tmp_path)

    unknown = _run(
        [
            "workflow",
            "status",
            "--project-root",
            str(workspace.root),
            "--run-id",
            "d0000000-0000-4000-8000-000000000099",
        ],
        tmp_path,
    )
    assert unknown.returncode == 2
    assert unknown.stdout == ""
    assert "not_found" in unknown.stderr

    bad_history = _run(
        [
            "workflow",
            "status",
            "--project-root",
            str(workspace.root),
            "--run-id",
            RUN_ID,
            "--history",
            "21",
        ],
        tmp_path,
    )
    assert bad_history.returncode == 2

    bad_uuid = _run(_workflow_start_args(workspace.root, revision_id)[:-1] + ["nope"], tmp_path)
    assert bad_uuid.returncode == 2

    approval_without_concept = _run(
        _workflow_start_args(workspace.root, revision_id, "--require-concept-approval"),
        tmp_path,
    )
    assert approval_without_concept.returncode == 2
    assert approval_without_concept.stdout == ""

    first = _run(_workflow_start_args(workspace.root, revision_id), tmp_path)
    assert first.returncode == 0
    conflict = _run(
        _workflow_start_args(workspace.root, revision_id, "--retry-budget", "2"),
        tmp_path,
    )
    assert conflict.returncode == 2
    assert "workflow_conflict" in conflict.stderr


def test_workflow_log_level_is_accepted(tmp_path: Path) -> None:
    import support

    workspace, revision_id = support.publish_example_project(tmp_path)
    args = _workflow_start_args(workspace.root, revision_id)
    args.insert(1, "--log-level")
    args.insert(2, "DEBUG")
    result = _run(args, tmp_path)
    assert result.returncode == 0
    events = [json.loads(line)["event"] for line in result.stderr.splitlines()]
    assert "workflow_started" in events


def test_structured_start_requires_a_configured_provider_without_writing(
    tmp_path: Path,
) -> None:
    import support

    workspace, revision_id = support.publish_example_project(tmp_path)

    result = _run(
        _workflow_start_args(workspace.root, revision_id, "--generation", "structured"),
        tmp_path,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert "generation_not_configured" in result.stderr
    assert "sk-" not in result.stderr
    assert not (workspace.root / ".nemu" / "workflow-effects.sqlite3").exists()


def test_script_path_requires_structured_generation(tmp_path: Path) -> None:
    import support

    workspace, revision_id = support.publish_example_project(tmp_path)
    result = _run(
        _workflow_start_args(workspace.root, revision_id, "--script-path", "scripts/a.txt"),
        tmp_path,
    )

    assert result.returncode == 2
    assert result.stdout == ""
    assert not (workspace.root / ".nemu" / "workflow-gate.sqlite3").exists()


def test_usage_reports_offline_for_fresh_offline_runs(tmp_path: Path) -> None:
    import support

    workspace, revision_id = support.publish_example_project(tmp_path)
    assert _run(_workflow_start_args(workspace.root, revision_id), tmp_path).returncode == 0

    result = _run(
        [
            "workflow",
            "usage",
            "--project-root",
            str(workspace.root),
            "--run-id",
            RUN_ID,
        ],
        tmp_path,
    )
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == 1
    assert payload["generation_mode"] == "offline"
    assert [row["stage"] for row in payload["stages"]] == [
        "script_parse",
        "narrative_plan",
        "continuity",
    ]
    assert [row["disposition"] for row in payload["stages"]] == [
        "offline",
        "offline",
        "offline",
    ]


def test_usage_reports_unavailable_for_historical_offline_runs(tmp_path: Path) -> None:
    import sqlite3

    import support

    workspace, revision_id = support.publish_example_project(tmp_path)
    assert _run(_workflow_start_args(workspace.root, revision_id), tmp_path).returncode == 0
    connection = sqlite3.connect(workspace.root / ".nemu" / "workflow-effects.sqlite3")
    try:
        connection.execute("DELETE FROM workflow_generation_binding")
        connection.commit()
    finally:
        connection.close()

    result = _run(
        [
            "workflow",
            "usage",
            "--project-root",
            str(workspace.root),
            "--run-id",
            RUN_ID,
        ],
        tmp_path,
    )
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["generation_mode"] is None
    assert [row["disposition"] for row in payload["stages"]] == [
        "unavailable",
        "unavailable",
        "unavailable",
    ]


def test_usage_unknown_run_is_a_validation_error(tmp_path: Path) -> None:
    import support

    workspace, _ = support.publish_example_project(tmp_path)
    result = _run(
        [
            "workflow",
            "usage",
            "--project-root",
            str(workspace.root),
            "--run-id",
            "d0000000-0000-4000-8000-000000000099",
        ],
        tmp_path,
    )
    assert result.returncode == 2
    assert "not_found" in result.stderr


def test_interrupt_exit_code_is_130(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from nemu_graph.errors import ProviderCancelledError

    class _Service:
        def start(self, *args: object, **kwargs: object) -> object:
            raise ProviderCancelledError(possibly_sent=False)

    monkeypatch.setattr("nemu_graph.cli.open_workflow_service", lambda *a, **k: _Service())

    code = main(
        [
            "workflow",
            "start",
            "--project-root",
            str(tmp_path),
            "--run-id",
            RUN_ID,
            "--project-id",
            "11111111-1111-4111-8111-111111111111",
            "--chapter-id",
            "10000000-0000-4000-8000-000000000001",
            "--revision-id",
            "b0000000-0000-4000-8000-000000000001",
        ]
    )
    captured = capsys.readouterr()
    assert code == 130
    assert captured.out == ""
    assert "provider_cancelled" in captured.err


def test_real_sigint_cancels_the_graph_and_restores_the_handler(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import os
    import signal
    import time

    import support

    from nemu_graph.domain.execution import ExecutionControl
    from nemu_graph.errors import ProviderCancelledError
    from nemu_graph.transport.workflow_runtime import open_workflow_service

    workspace, revision_id = support.publish_example_project(tmp_path)

    class _InterruptingProvider:
        def generate(self, request: object) -> object:  # pragma: no cover - unused
            raise AssertionError("plain text must not run")

        def generate_structured(
            self,
            request: object,
            execution: ExecutionControl,
        ) -> object:
            del request
            os.kill(os.getpid(), signal.SIGINT)
            deadline = time.monotonic() + 5
            while not execution.cancelled() and time.monotonic() < deadline:
                time.sleep(0.01)
            raise ProviderCancelledError(possibly_sent=False)

    def factory(*args: object, **kwargs: object) -> object:
        del args, kwargs
        return open_workflow_service(
            workspace.root,
            provider_factory=_InterruptingProvider,
            provider_backend="fixture",
        )

    original = signal.getsignal(signal.SIGINT)
    with monkeypatch.context() as patch:
        patch.setattr("nemu_graph.cli.open_workflow_service", factory)
        code = main(_workflow_start_args(workspace.root, revision_id, "--generation", "structured"))

    captured = capsys.readouterr()
    assert code == 130
    assert captured.out == ""
    assert "provider_cancelled" in captured.err
    assert signal.getsignal(signal.SIGINT) is original

    # A fresh provider-free invocation still reports the durable outcome.
    status = _run(
        [
            "workflow",
            "status",
            "--project-root",
            str(workspace.root),
            "--run-id",
            RUN_ID,
        ],
        tmp_path,
    )
    assert status.returncode == 0
    payload = json.loads(status.stdout)
    assert payload["status"] == "failed"
    assert payload["error_code"] == "provider_cancelled"

    usage = _run(
        [
            "workflow",
            "usage",
            "--project-root",
            str(workspace.root),
            "--run-id",
            RUN_ID,
        ],
        tmp_path,
    )
    assert usage.returncode == 0
    usage_payload = json.loads(usage.stdout)
    script_parse = usage_payload["stages"][0]
    assert script_parse["disposition"] == "failed"
    assert script_parse["attempts_count"] == 1
    assert script_parse["attempts"][0]["outcome"] == "cancelled"
    assert script_parse["attempts"][0]["input_tokens"] is None
    assert script_parse["attempts"][0]["estimated_cost_usd"] is None


def test_raw_value_errors_are_sanitized(capsys: pytest.CaptureFixture[str]) -> None:
    class _Service:
        def start(self, *args: object, **kwargs: object) -> object:
            raise ValueError("raw-pydantic-secret")

    import nemu_graph.cli as cli_module

    original = cli_module.open_workflow_service
    cli_module.open_workflow_service = lambda *a, **k: _Service()
    try:
        code = main(
            [
                "workflow",
                "start",
                "--project-root",
                ".",
                "--run-id",
                "d0000000-0000-4000-8000-000000000001",
                "--project-id",
                "11111111-1111-4111-8111-111111111111",
                "--chapter-id",
                "10000000-0000-4000-8000-000000000001",
                "--revision-id",
                "b0000000-0000-4000-8000-000000000001",
            ]
        )
    finally:
        cli_module.open_workflow_service = original
    captured = capsys.readouterr()
    assert code == 2
    assert "raw-pydantic-secret" not in captured.err
    assert "invalid_data" in captured.err


def test_provider_failures_print_fixed_follow_up_guidance(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from nemu_graph.errors import ProviderRejectedError

    class _Service:
        def start(self, *args: object, **kwargs: object) -> object:
            raise ProviderRejectedError("provider rejected the request")

    import nemu_graph.cli as cli_module

    original = cli_module.open_workflow_service
    cli_module.open_workflow_service = lambda *a, **k: _Service()
    try:
        code = main(
            [
                "workflow",
                "start",
                "--project-root",
                ".",
                "--run-id",
                "d0000000-0000-4000-8000-000000000001",
                "--project-id",
                "11111111-1111-4111-8111-111111111111",
                "--chapter-id",
                "10000000-0000-4000-8000-000000000001",
                "--revision-id",
                "b0000000-0000-4000-8000-000000000001",
            ]
        )
    finally:
        cli_module.open_workflow_service = original
    captured = capsys.readouterr()
    assert code == 1
    assert "provider_rejected" in captured.err
    assert "nemu: next:" in captured.err
    assert "configure" not in captured.err.lower() or "credentials" not in captured.err.lower()


def test_structured_cli_route_is_inspectable_without_a_provider(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import support

    from nemu_graph.integrations.fixtures import FixtureLLMProvider
    from nemu_graph.transport.workflow_runtime import open_workflow_service

    workspace, revision_id = support.publish_example_project(tmp_path)
    provider = FixtureLLMProvider(factory=support.structured_reply_factory)

    def factory(project_root: Path, **kwargs: object) -> object:
        del kwargs
        return open_workflow_service(
            project_root,
            provider_factory=lambda: provider,
            provider_backend="fixture",
        )

    import nemu_graph.cli as cli_module

    original = cli_module.open_workflow_service
    cli_module.open_workflow_service = factory
    try:
        code = main(_workflow_start_args(workspace.root, revision_id, "--generation", "structured"))
    finally:
        cli_module.open_workflow_service = original
    captured = capsys.readouterr()
    assert code == 0
    started = json.loads(captured.out)
    assert started["status"] == "completed"
    assert provider.call_count == 3

    usage = _run(
        [
            "workflow",
            "usage",
            "--project-root",
            str(workspace.root),
            "--run-id",
            RUN_ID,
        ],
        tmp_path,
    )
    assert usage.returncode == 0
    payload = json.loads(usage.stdout)
    assert payload["generation_mode"] == "structured"
    assert [row["disposition"] for row in payload["stages"]] == [
        "completed",
        "completed",
        "completed",
    ]
    assert all(row["attempts_count"] == 1 for row in payload["stages"])
    assert all(row["elapsed_ms"] is not None for row in payload["stages"])
    assert "sk-" not in usage.stdout
    assert "sk-" not in usage.stderr


def test_story_plan_options_require_story_plan_generation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        [
            "workflow",
            "start",
            "--project-root",
            str(tmp_path),
            "--run-id",
            "d0000000-0000-4000-8000-000000000001",
            "--project-id",
            "d0000000-0000-4000-8000-000000000002",
            "--chapter-id",
            "d0000000-0000-4000-8000-000000000003",
            "--revision-id",
            "d0000000-0000-4000-8000-000000000004",
            "--max-pages",
            "3",
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "invalid_data" in captured.err
    assert not (tmp_path / ".nemu").exists()


def test_story_plan_command_requires_exactly_one_selector(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["workflow", "story-plan", "--project-root", str(tmp_path)])
    assert caught.value.code == 2


def test_story_plan_read_reports_missing_storage(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        [
            "workflow",
            "story-plan",
            "--project-root",
            str(tmp_path),
            "--run-id",
            "d0000000-0000-4000-8000-000000000001",
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    diagnostic = json.loads(captured.err.strip().splitlines()[-1])
    assert diagnostic["error_code"] == "not_found"
    assert diagnostic["findings"] == []
