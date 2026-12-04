"""Opt-in real loopback lifecycle check for the v1-14 editor API."""

from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from uuid import UUID, uuid4

import mvp_support
import pytest
from conftest import clean_environment

pytestmark = pytest.mark.skipif(
    os.environ.get("NEMU_MVP_LOOPBACK") != "1",
    reason="set NEMU_MVP_LOOPBACK=1 to start a real loopback Core",
)

NEMU_SCRIPT = Path(sys.executable).with_name("nemu")


def _child_environment() -> dict[str, str]:
    env = clean_environment()
    env.pop("PYTHONPATH", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _drain(stream) -> None:
    if stream is None:
        return
    for _line in stream:
        pass


def _terminate(process: subprocess.Popen[str]) -> None:
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _start(root: Path, cwd: Path, *extra: str):
    assert NEMU_SCRIPT.is_file(), f"installed nemu script is missing: {NEMU_SCRIPT}"
    process = subprocess.Popen(
        [
            str(NEMU_SCRIPT),
            "serve",
            "--project-root",
            str(root),
            "--port",
            "0",
            *extra,
        ],
        cwd=cwd,
        env=_child_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
    )
    lines: queue.Queue[str | None] = queue.Queue()

    def _read_stdout() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=_read_stdout, daemon=True).start()
    threading.Thread(target=_drain, args=(process.stderr,), daemon=True).start()

    port: int | None = None
    token: str | None = None
    deadline = time.monotonic() + 15
    try:
        while port is None or token is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError("loopback startup timed out")
            try:
                line = lines.get(timeout=remaining)
            except queue.Empty:
                raise AssertionError("loopback startup timed out") from None
            if line is None:
                raise AssertionError("loopback exited before announcing readiness")
            if line.startswith("NEMUGRAPH_API_PORT="):
                port = int(line.split("=", 1)[1])
            elif line.startswith("NEMUGRAPH_API_TOKEN="):
                token = line.split("=", 1)[1].strip()
    except BaseException:
        _terminate(process)
        raise
    return process, port, token


def _stop(process: subprocess.Popen[str], sig: signal.Signals) -> int:
    process.send_signal(sig)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
    return process.returncode


def test_loopback_health_and_graceful_stop(tmp_path: Path) -> None:
    import httpx

    root = tmp_path / "project"
    mvp_support.init_project(root)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    process, port, token = _start(root, cwd)
    try:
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
        assert _stop(process, signal.SIGTERM) in {0, -signal.SIGTERM}


def test_loopback_commands_sigint_and_token_rotation(tmp_path: Path) -> None:
    import httpx

    journey = mvp_support.full_journey(tmp_path)
    root = journey["root"]
    bindings_path = journey["editor"].bindings_path
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    reviewer = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
    first, first_port, first_token = _start(
        root,
        cwd,
        "--commands",
        "--reviewer-id",
        reviewer,
        "--bindings-file",
        bindings_path,
    )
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

    second, second_port, second_token = _start(root, cwd)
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


def test_krita_release_server_counts_one_fixture_submit(tmp_path: Path) -> None:
    import httpx
    from krita_release_server import _summary, build_server

    root = tmp_path / "project"
    init = mvp_support.init_project(root)
    plan = mvp_support.plan_fixture(root, init)
    assert plan.direction_id is not None
    built = mvp_support.build_structural(root, plan.direction_id)
    manifest_id = str(built["manifest_id"])
    exported = mvp_support.export_base(root, manifest_id)
    presets = root / "scripts" / "presets.json"
    presets.write_text(
        json.dumps(
            {
                "render_preset": {
                    "id": "baseline",
                    "recipe_id": "baseline-v1",
                    "model": "fixture",
                    "model_version": "v1",
                    "width": 64,
                    "height": 64,
                    "seed": 4242,
                },
                "export_preset": {
                    "id": "page",
                    "inputs_path": "scripts/page-export.json",
                },
            }
        ),
        encoding="utf-8",
    )
    editor = mvp_support.prepare_editor(
        root,
        head=UUID(init["head_revision_id"]),
        manifest_id=manifest_id,
        export_id=exported.export_id,
        presets_path="scripts/presets.json",
    )
    reviewer = UUID("aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa")
    server, token, backend = build_server(
        root, bindings_path=editor.bindings_path, reviewer_id=reviewer
    )
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        bindings = json.loads((root / editor.bindings_path).read_text(encoding="utf-8"))
        chapter = bindings["chapters"][0]
        page = chapter["pages"][0]
        panel = page["panels"][0]
        command = {
            "kind": "panel_render",
            "command_id": str(uuid4()),
            "expected_head": bindings["creative_revision_id"],
            "chapter_id": chapter["chapter_id"],
            "page_id": page["creative_page_id"],
            "panel_id": panel["creative_panel_id"],
            "preset_id": None,
            "seed": None,
            "parent_draft_id": None,
        }
        body = json.dumps(command).encode("utf-8")
        headers = {
            "Host": f"127.0.0.1:{server.port}",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Content-Length": str(len(body)),
        }
        with httpx.Client(trust_env=False, timeout=10.0) as client:
            for _ in range(2):
                response = client.post(
                    f"http://127.0.0.1:{server.port}/v1/projects/"
                    f"{bindings['project_id']}/editor-commands/jobs/"
                    f"{command['command_id']}/execute",
                    headers=headers,
                    content=body,
                )
                assert response.status_code == 200, response.text
                assert response.json()["phase"] == "succeeded"
        assert backend is not None
        assert len(backend.submitted) == 1
        summary = _summary(backend)
        assert summary["submits"] == 1
        assert summary["render_backend"] == "fixture"
    finally:
        server.shutdown()
        worker.join(timeout=5.0)
