"""Socket-free contract tests for the authenticated local editor API."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path

import pytest
import support
from local_api_support import auth_headers, publish_api_fixture

from nemu_graph.cli import main
from nemu_graph.transport.local_api import LocalApiApp, openapi_document

TOKEN = "test-token-value"


@pytest.fixture()
def app(tmp_path: Path) -> LocalApiApp:
    fixture = publish_api_fixture(tmp_path)
    return LocalApiApp(
        fixture.workspace.root,
        token=TOKEN,
        port=8765,
        commands=True,
        actor_id=None,
        bindings_path=fixture.bindings_path,
    )


def _request(app: LocalApiApp, method: str, target: str, **kwargs):
    headers = kwargs.pop("headers", auth_headers(TOKEN))
    body = kwargs.pop("body", b"")
    return app.dispatch(method, target, headers, body)


def test_capabilities_negotiate_read_only_and_command_extensions(tmp_path: Path) -> None:
    fixture = publish_api_fixture(tmp_path)
    read_only = LocalApiApp(
        fixture.workspace.root,
        token=TOKEN,
        port=8765,
        commands=False,
        bindings_path=fixture.bindings_path,
    )
    payload = json.loads(_request(read_only, "GET", "/v1/capabilities").body)
    assert payload["api_version"] == 1
    assert payload["extensions"] == {"editor_reads": 1}

    commands = LocalApiApp(
        fixture.workspace.root,
        token=TOKEN,
        port=8765,
        commands=True,
        actor_id=None,
        bindings_path=fixture.bindings_path,
    )
    payload = json.loads(_request(commands, "GET", "/v1/capabilities").body)
    assert payload["extensions"] == {"editor_reads": 1, "editor_commands": 1}


def test_authentication_and_transport_rejections(app: LocalApiApp) -> None:
    assert _request(app, "GET", "/v1/capabilities", headers=[]).status == 401
    assert (
        _request(
            app,
            "GET",
            "/v1/capabilities",
            headers=[("Host", "127.0.0.1:8765"), ("Authorization", "Bearer wrong")],
        ).status
        == 401
    )
    assert (
        _request(
            app,
            "GET",
            "/v1/capabilities",
            headers=[("Authorization", f"Bearer {TOKEN}")],
        ).status
        == 400
    )
    assert (
        _request(
            app,
            "GET",
            "/v1/capabilities",
            headers=auth_headers(TOKEN) + [("Origin", "http://evil.example")],
        ).status
        == 400
    )
    assert (
        _request(
            app,
            "GET",
            "/v1/capabilities",
            headers=auth_headers(TOKEN) + [("Host", "127.0.0.1:8765")],
        ).status
        == 400
    )
    assert (
        _request(
            app,
            "GET",
            "/v1/capabilities",
            headers=auth_headers(TOKEN) + [("Transfer-Encoding", "chunked")],
        ).status
        == 400
    )
    assert (
        _request(
            app,
            "GET",
            "/v1/capabilities",
            headers=auth_headers(TOKEN) + [("Authorization", f"Bearer {TOKEN}")],
        ).status
        == 401
    )


def test_unknown_query_and_oversized_body_are_rejected(app: LocalApiApp) -> None:
    response = _request(app, "GET", "/v1/projects?debug=1")
    assert response.status == 400
    response = _request(
        app,
        "POST",
        "/v1/projects/11111111-1111-4111-8111-111111111111/editor-commands/jobs",
        body=b"{" + b"0" * (256 * 1024) + b"}",
        headers=auth_headers(TOKEN) + [("Content-Length", str(256 * 1024 + 2))],
    )
    assert response.status == 400


def test_health_reports_draining_after_begin_drain(app: LocalApiApp) -> None:
    app.begin_drain()
    response = _request(app, "GET", "/v1/health")
    assert response.status == 503
    assert json.loads(response.body) == {"error": {"code": "service_unavailable"}}


def test_projects_and_error_envelope(app: LocalApiApp) -> None:
    response = _request(app, "GET", "/v1/projects")
    assert response.status == 200
    payload = json.loads(response.body)
    assert len(payload["projects"]) == 1
    missing = _request(app, "GET", "/v1/projects/22222222-2222-4222-8222-222222222222")
    assert missing.status == 404
    assert json.loads(missing.body) == {"error": {"code": "not_found"}}


def test_openapi_is_reproducible_and_checked_in(app: LocalApiApp) -> None:
    first = openapi_document(8765)
    second = openapi_document(8765)
    assert first == second
    assert first["openapi"] == "3.1.0"
    assert "editor-commands" in json.dumps(first)
    response = _request(app, "GET", "/v1/openapi.json")
    assert response.status == 200
    checked_in = Path("docs/openapi/krita-local-v1.json")
    assert checked_in.is_file()
    assert json.loads(checked_in.read_text(encoding="utf-8")) == first


def test_layered_artifact_route_serves_binary_media(tmp_path: Path) -> None:
    workspace, revision_id = support.publish_example_project_with_svg(tmp_path)
    app = LocalApiApp(workspace.root, token=TOKEN, port=8765, commands=False)
    project_id = workspace.descriptor().project_id
    listing = _request(
        app,
        "GET",
        f"/v1/projects/{project_id}/revisions/{revision_id}/layered-artifacts",
    )
    assert listing.status == 200
    artifacts = json.loads(listing.body)["artifacts"]
    by_type = {item["media_type"]: item for item in artifacts}
    assert set(by_type) == {"image/openraster", "image/svg+xml"}

    document = openapi_document(8765)
    content = document["paths"][
        "/v1/projects/{project_id}/revisions/{revision_id}/layered-artifacts/{artifact_id}"
    ]["get"]["responses"]["200"]["content"]
    assert set(content) == set(by_type)
    assert content == {
        media_type: {"schema": {"type": "string", "format": "binary"}} for media_type in by_type
    }
    headers = document["paths"][
        "/v1/projects/{project_id}/revisions/{revision_id}/layered-artifacts/{artifact_id}"
    ]["get"]["responses"]["200"]["headers"]
    assert headers["X-Content-SHA256"]["schema"]["pattern"] == "^[0-9a-f]{64}$"

    for media_type, item in by_type.items():
        response = _request(
            app,
            "GET",
            (
                f"/v1/projects/{project_id}/revisions/{revision_id}"
                f"/layered-artifacts/{item['artifact_id']}"
            ),
        )
        assert response.status == 200
        assert response.media_type == media_type
        assert len(response.body) == item["size_bytes"]
        digest = hashlib.sha256(response.body).hexdigest()
        assert response.headers["X-Content-SHA256"] == digest
        assert digest == item["sha256"]


def test_openapi_route_inventory_matches_runtime(app: LocalApiApp) -> None:
    document = openapi_document(8765)
    documented = {
        (method.upper(), path)
        for path, operations in document["paths"].items()
        for method in operations
    }
    assert app.route_templates == documented


def test_openapi_read_only_route_inventory_matches_runtime(tmp_path: Path) -> None:
    fixture = publish_api_fixture(tmp_path)
    read_only = LocalApiApp(
        fixture.workspace.root,
        token=TOKEN,
        port=8765,
        commands=False,
        bindings_path=fixture.bindings_path,
    )
    document = openapi_document(8765)
    documented = {
        (method.upper(), path)
        for path, operations in document["paths"].items()
        for method in operations
    }
    assert read_only.route_templates < documented
    assert all(
        not path.endswith("/editor-commands/jobs") and "/editor-commands/" not in path
        for _method, path in read_only.route_templates
    )


def test_cli_serve_announces_token_outside_json_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = publish_api_fixture(tmp_path)

    class FakeServer:
        port = 5555

        def __init__(self, app: object, *, port: int) -> None:
            self.app = app

        def serve_forever(self) -> None:
            return

        def shutdown(self) -> None:
            return

    monkeypatch.setattr("nemu_graph.transport.local_api.LocalApiServer", FakeServer)
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = main(
            [
                "serve",
                "--project-root",
                str(fixture.workspace.root),
                "--port",
                "0",
                "--commands",
                "--reviewer-id",
                "cccccccc-1111-4111-8111-cccccccccccc",
                "--bindings-file",
                fixture.bindings_path,
                "--log-level",
                "INFO",
            ]
        )
    assert code == 0
    output = stdout.getvalue()
    token_line = next(
        line for line in output.splitlines() if line.startswith("NEMUGRAPH_API_TOKEN=")
    )
    token = token_line.partition("=")[2]
    assert len(token) >= 32
    assert token not in stderr.getvalue()
    assert "NEMUGRAPH_API_PORT=" in output


def test_cli_serve_requires_reviewer_for_commands(tmp_path: Path) -> None:
    fixture = publish_api_fixture(tmp_path)
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        code = main(
            [
                "serve",
                "--project-root",
                str(fixture.workspace.root),
                "--commands",
            ]
        )
    assert code == 2
    assert "reviewer-id" in stderr.getvalue()
