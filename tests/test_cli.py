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
    env["NEMU_RENDER_BACKEND"] = "comfyui"

    result = _run(["config-check"], tmp_path, env)

    assert result.returncode == 2
    assert result.stdout == ""
    payload = json.loads(result.stderr.strip().splitlines()[-1])
    assert payload["event"] == "config_invalid"
    assert payload["error_code"] == "invalid_config"
    assert payload["command"] == "config-check"
    assert "comfyui" not in result.stderr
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
