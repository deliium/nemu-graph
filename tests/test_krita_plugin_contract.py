"""Host-free controller and client contract tests for the Krita docker."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "krita"))

from nemugraph.client import ApiClient, ClientError  # noqa: E402
from nemugraph.controller import NemuController  # noqa: E402


class FakeTransport:
    def __init__(self) -> None:
        self.calls = []
        self.responses = []
        self.pending = []

    def queue(self, status: int, payload: object) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.responses.append((status, {"Content-Type": "application/json"}, body))

    def request(self, method, url, headers, body, callback, timeout_ms):
        path = urlsplit(url).path
        self.calls.append((method, path, body, timeout_ms))
        self.pending.append(callback)
        if self.responses:
            status, response_headers, payload = self.responses.pop(0)
            callback(True, status, response_headers, payload, "")


def _client(transport: FakeTransport) -> ApiClient:
    return ApiClient(transport, port=8765, token="token")


def test_major_mismatch_disables_import() -> None:
    transport = FakeTransport()
    controller = NemuController(_client(transport))
    transport.queue(200, {"api_version": 2, "extensions": {"editor_reads": 1}})
    controller.connect()
    assert controller.state.status == "unsupported"
    assert controller.state.last_error == "incompatible_api"


def test_connect_pagination_and_selection() -> None:
    transport = FakeTransport()
    controller = NemuController(_client(transport))
    transport.queue(
        200,
        {
            "api_version": 1,
            "core_version": "0.1.0",
            "extensions": {"editor_reads": 1, "editor_commands": 1},
        },
    )
    controller.connect()
    assert controller.state.status == "connected"
    assert controller.can_mutate()
    transport.queue(
        200,
        {"pages": [{"page_id": "a"}], "next_cursor": 1},
    )
    transport.queue(200, {"pages": [{"page_id": "b"}], "next_cursor": None})
    controller.load_pages("project", "revision")
    assert [page["page_id"] for page in controller.state.pages] == ["a", "b"]
    controller.select_page("a")
    controller.select_panel("p")
    assert controller.state.selected_page_id == "a"
    assert controller.state.selected_panel_id == "p"


def test_reserve_is_idempotent_and_execute_polls() -> None:
    transport = FakeTransport()
    controller = NemuController(_client(transport))
    transport.queue(
        200,
        {"api_version": 1, "extensions": {"editor_reads": 1, "editor_commands": 1}},
    )
    controller.connect()
    controller.state.project_id = "project"
    command = {"kind": "page_export", "command_id": "c1"}
    transport.queue(202, {"command_id": "c1", "phase": "reserved"})
    controller.reserve(command)
    controller.reserve(command)
    assert len([call for call in transport.calls if call[1].endswith("/jobs")]) == 1
    transport.queue(200, {"command_id": "c1", "phase": "running"})
    transport.queue(200, {"command_id": "c1", "phase": "succeeded"})
    controller.execute(command)
    assert controller.state.jobs["c1"]["phase"] == "succeeded"
    assert any(call[1].endswith("/jobs/c1") for call in transport.calls)


def test_late_callbacks_are_discarded_after_teardown() -> None:
    transport = FakeTransport()
    controller = NemuController(_client(transport))
    transport.queue(
        200,
        {"api_version": 1, "extensions": {"editor_reads": 1, "editor_commands": 1}},
    )
    controller.connect()
    stale = transport.pending[-1]
    controller.teardown()
    stale(
        True,
        200,
        {"Content-Type": "application/json"},
        json.dumps(
            {
                "api_version": 1,
                "extensions": {"editor_reads": 1, "editor_commands": 1},
            }
        ).encode("utf-8"),
        "",
    )
    assert controller.state.status == "disconnected"


def test_reconnect_preserves_only_explicit_selection() -> None:
    transport = FakeTransport()
    controller = NemuController(_client(transport))
    transport.queue(
        200,
        {"api_version": 1, "extensions": {"editor_reads": 1, "editor_commands": 1}},
    )
    controller.connect()
    controller.select_page("page")
    controller.disconnect()
    assert controller.state.status == "disconnected"
    assert controller.state.selected_page_id == "page"
    transport.queue(
        200,
        {"api_version": 1, "extensions": {"editor_reads": 1, "editor_commands": 1}},
    )
    controller.reconnect()
    assert controller.state.status == "connected"


def test_project_and_panel_selection_loads_exact_ids() -> None:
    transport = FakeTransport()
    controller = NemuController(_client(transport))
    transport.queue(
        200,
        {"api_version": 1, "extensions": {"editor_reads": 1, "editor_commands": 1}},
    )
    transport.queue(
        200,
        {
            "projects": [
                {
                    "project_id": "project",
                    "title": "Project",
                    "head_revision_id": "revision",
                }
            ]
        },
    )
    transport.queue(
        200,
        {"pages": [{"page_id": "page", "chapter_id": "chapter"}], "next_cursor": None},
    )
    transport.queue(
        200,
        {"panels": [{"panel_id": "panel", "intent": "wide"}]},
    )
    controller.connect()
    assert controller.state.projects[0]["project_id"] == "project"
    assert controller.state.project_id == "project"
    assert controller.state.revision_id == "revision"
    assert controller.state.pages[0]["page_id"] == "page"
    controller.select_page("page")
    assert controller.state.selected_page_id == "page"
    assert controller.state.panels[0]["panel_id"] == "panel"
    assert controller.state.selected_panel_id == "panel"


class DelayedTransport:
    """Test transport that delivers callbacks only when the test asks."""

    def __init__(self) -> None:
        self.calls = []
        self.callbacks = []
        self.bodies = []

    def request(self, method, url, headers, body, callback, timeout_ms):
        path = urlsplit(url).path
        self.calls.append((method, path))
        self.callbacks.append(callback)
        self.bodies.append(body)

    def deliver(self, index: int, status: int, payload: object) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.callbacks[index](True, status, {"Content-Type": "application/json"}, body, "")

    def deliver_error(self, index: int, code: str) -> None:
        self.callbacks[index](False, 0, {}, b"", code)


def _connected(transport: DelayedTransport) -> NemuController:
    controller = NemuController(_client(transport))
    controller.state.project_id = "project"
    controller.state.status = "connected"
    controller.state.capabilities = {"extensions": {"editor_commands": 1}}
    return controller


def test_submit_executes_only_after_a_matching_reserve_callback() -> None:
    transport = DelayedTransport()
    controller = _connected(transport)
    command = {"kind": "page_export", "command_id": "c1"}
    controller.submit(command)
    assert [call[1] for call in transport.calls] == ["/v1/projects/project/editor-commands/jobs"]
    assert controller.state.jobs["c1"]["phase"] == "reserving"
    controller.submit(command)
    assert len(transport.calls) == 1
    transport.deliver(0, 202, {"command_id": "c1", "phase": "reserved"})
    assert [call[1] for call in transport.calls] == [
        "/v1/projects/project/editor-commands/jobs",
        "/v1/projects/project/editor-commands/jobs/c1/execute",
    ]
    transport.deliver(1, 200, {"command_id": "c1", "phase": "succeeded"})
    assert controller.state.jobs["c1"]["phase"] == "succeeded"


def test_submit_does_not_execute_a_failed_reservation() -> None:
    transport = DelayedTransport()
    controller = _connected(transport)
    controller.submit({"kind": "page_export", "command_id": "c2"})
    transport.deliver(0, 409, {"error": {"code": "workflow_conflict"}})
    assert controller.state.jobs["c2"]["phase"] == "failed"
    assert all("execute" not in call[1] for call in transport.calls)


def test_load_job_distinguishes_missing_unreachable_and_terminal() -> None:
    transport = DelayedTransport()
    controller = _connected(transport)
    controller.load_job("missing")
    assert controller.state.jobs["missing"]["phase"] == "checking"
    transport.deliver_error(0, "not_found")
    assert controller.state.jobs["missing"]["phase"] == "missing"

    controller.load_job("offline")
    transport.deliver_error(1, "network_error")
    assert controller.state.jobs["offline"]["phase"] == "unreachable"

    controller.load_job("done")
    transport.deliver(2, 200, {"command_id": "done", "phase": "succeeded"})
    assert controller.state.jobs["done"]["phase"] == "succeeded"


def test_concept_round_is_cleared_and_stale_round_is_ignored() -> None:
    transport = DelayedTransport()
    controller = _connected(transport)
    controller.state.concept_round = {"run_id": "old"}
    controller.select_page("page")
    assert controller.state.concept_round is None

    controller.state.concept_runs = [{"run_id": "run-a", "round": 0}]
    controller.select_concept_run("run-a")
    first = len(transport.callbacks) - 1
    controller.state.concept_runs = [{"run_id": "run-b", "round": 0}]
    controller.select_concept_run("run-b")
    transport.deliver(first, 200, {"run_id": "run-a", "candidates": [{"label": "A"}]})
    assert controller.state.concept_round is None
    transport.deliver(len(transport.callbacks) - 1, 200, {"run_id": "run-b", "candidates": []})
    assert controller.state.concept_round["run_id"] == "run-b"


def test_client_error_is_imported_for_recovery_contract() -> None:
    assert ClientError("not_found", "missing").code == "not_found"
