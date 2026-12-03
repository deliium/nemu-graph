"""Opt-in real loopback lifecycle check for the v1-14 editor API."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import mvp_support
import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("NEMU_MVP_LOOPBACK") != "1",
    reason="set NEMU_MVP_LOOPBACK=1 to start a real loopback Core",
)


def test_loopback_health_and_graceful_stop(tmp_path: Path) -> None:
    import httpx

    root = tmp_path / "project"
    mvp_support.init_project(root)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "nemu_graph",
            "serve",
            "--project-root",
            str(root),
            "--port",
            "0",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert process.stdout is not None
    try:
        port: int | None = None
        token: str | None = None
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and (port is None or token is None):
            line = process.stdout.readline()
            if line.startswith("NEMUGRAPH_API_PORT="):
                port = int(line.split("=", 1)[1])
            elif line.startswith("NEMUGRAPH_API_TOKEN="):
                token = line.split("=", 1)[1].strip()
        assert port is not None and token is not None
        headers = {
            "Host": f"127.0.0.1:{port}",
            "Authorization": f"Bearer {token}",
        }
        with httpx.Client(trust_env=False, timeout=5.0) as client:
            ready = client.get(f"http://127.0.0.1:{port}/v1/health", headers=headers)
            assert ready.status_code == 200
            assert ready.json() == {"status": "ready", "api_major": 1}
            unauthorized = client.get(
                f"http://127.0.0.1:{port}/v1/health",
                headers={"Host": f"127.0.0.1:{port}"},
            )
            assert unauthorized.status_code == 401
            assert unauthorized.json() == {"error": {"code": "unauthorized"}}
    finally:
        process.send_signal(signal.SIGTERM)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    assert process.returncode in {0, -signal.SIGTERM}


def _start(root: Path, *extra: str):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "nemu_graph",
            "serve",
            "--project-root",
            str(root),
            "--port",
            "0",
            *extra,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert process.stdout is not None
    port: int | None = None
    token: str | None = None
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and (port is None or token is None):
        line = process.stdout.readline()
        if line.startswith("NEMUGRAPH_API_PORT="):
            port = int(line.split("=", 1)[1])
        elif line.startswith("NEMUGRAPH_API_TOKEN="):
            token = line.split("=", 1)[1].strip()
    assert port is not None and token is not None
    return process, port, token


def _stop(process: subprocess.Popen[str], sig: signal.Signals) -> int:
    process.send_signal(sig)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
    return process.returncode


def test_loopback_commands_sigint_and_token_rotation(tmp_path: Path) -> None:
    import httpx

    root = tmp_path / "project"
    mvp_support.init_project(root)
    reviewer = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
    first, first_port, first_token = _start(root, "--commands", "--reviewer-id", reviewer)
    try:
        headers = {
            "Host": f"127.0.0.1:{first_port}",
            "Authorization": f"Bearer {first_token}",
        }
        with httpx.Client(trust_env=False, timeout=5.0) as client:
            capabilities = client.get(
                f"http://127.0.0.1:{first_port}/v1/capabilities", headers=headers
            )
            assert capabilities.status_code == 200
            assert capabilities.json()["extensions"]["editor_commands"] == 1
    finally:
        assert _stop(first, signal.SIGINT) in {0, 130, -signal.SIGINT}

    second, second_port, second_token = _start(root)
    try:
        assert second_token != first_token
        with httpx.Client(trust_env=False, timeout=5.0) as client:
            old = client.get(
                f"http://127.0.0.1:{second_port}/v1/health",
                headers={
                    "Host": f"127.0.0.1:{second_port}",
                    "Authorization": f"Bearer {first_token}",
                },
            )
            assert old.status_code == 401
            fresh = client.get(
                f"http://127.0.0.1:{second_port}/v1/health",
                headers={
                    "Host": f"127.0.0.1:{second_port}",
                    "Authorization": f"Bearer {second_token}",
                },
            )
            assert fresh.status_code == 200
    finally:
        assert _stop(second, signal.SIGTERM) in {0, -signal.SIGTERM}
