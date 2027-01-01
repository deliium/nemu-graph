"""Authenticated loopback HTTP adapter for the NemuGraph local editor API."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from nemu_graph.errors import (
    ForbiddenError,
    InvalidDataError,
    NemuError,
    NotFoundError,
    RevisionConflictError,
    StorageError,
    UnauthorizedError,
    WorkflowBusyError,
    WorkflowConflictError,
)
from nemu_graph.repositories.local_api_requests import (
    acquire_execution_lock,
    release_execution_lock,
)
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.transport.local_api_commands import (
    LocalApiCommands,
    receipt_to_job,
)
from nemu_graph.transport.local_api_models import (
    API_VERSION,
    CommandV1,
    JobListV1,
)
from nemu_graph.transport.local_api_reads import LocalApiReads

_LOGGER = logging.getLogger("nemu_graph.transport.local_api")
_JSON_BODY_LIMIT = 256 * 1024
_MAX_URI = 4096
_MAX_ARTIFACT = 128 * 1024 * 1024
_UUID_PATTERN = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_SHA_PATTERN = r"[0-9a-f]{64}"

_COMMAND_ADAPTER: TypeAdapter[CommandV1] = TypeAdapter(cast(Any, CommandV1))


@dataclass(frozen=True, slots=True)
class ApiResponse:
    status: int
    body: bytes
    media_type: str = "application/json"
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class _Route:
    method: str
    template: str
    pattern: re.Pattern[str]
    handler: Callable[[re.Match[str], dict[str, list[str]]], ApiResponse]
    query_keys: frozenset[str] = frozenset()
    body_limit: int = _JSON_BODY_LIMIT


class LocalApiApp:
    """Socket-free request validation and dispatch over verified reads."""

    def __init__(
        self,
        root: Path,
        *,
        token: str,
        port: int,
        commands: bool,
        actor_id: UUID | None = None,
        bindings_path: str | None = None,
        render_backend: object | None = None,
        env_file: Path | None = None,
    ) -> None:
        self._root = root
        self._token = token
        self._port = port
        self._commands_enabled = commands
        self._reads = LocalApiReads.open(root, bindings_path=bindings_path)
        self._commands = LocalApiCommands(
            root,
            self._reads,
            actor_id=actor_id or UUID(int=0),
            enabled=commands,
            render_backend=render_backend,
            env_file=env_file,
        )
        self._execution = threading.Lock()
        self._shutdown = threading.Event()
        self._routes = self._build_routes()

    @property
    def reads(self) -> LocalApiReads:
        return self._reads

    @property
    def commands(self) -> LocalApiCommands:
        return self._commands

    @property
    def route_templates(self) -> frozenset[tuple[str, str]]:
        """Return the exact method/template inventory used by the OpenAPI gate."""

        return frozenset((route.method, route.template) for route in self._routes)

    def acquire_execution_lock(self) -> object:
        return acquire_execution_lock(Workspace(self._root))

    def release_execution_lock(self, handle: object) -> None:
        release_execution_lock(handle)

    def begin_drain(self) -> None:
        """Stop admitting work while keeping a reachable draining health state."""

        self._shutdown.set()

    def close(self) -> None:
        self._shutdown.set()

    def set_port(self, port: int) -> None:
        self._port = port

    def dispatch(
        self,
        method: str,
        target: str,
        headers: Iterable[tuple[str, str]],
        body: bytes = b"",
    ) -> ApiResponse:
        started = time.monotonic()
        try:
            response = self._dispatch(method, target, headers, body)
        except NemuError as error:
            response = _error_response(error)
        except Exception:
            _LOGGER.error(
                "local API request failed",
                extra={"event": "local_api_request_failed", "error_code": "storage_error"},
            )
            response = _error_response(StorageError("request failed"))
        elapsed = int((time.monotonic() - started) * 1000)
        _LOGGER.debug(
            "local API request",
            extra={
                "event": "local_api_request",
                "operation": method,
                "status": response.status,
                "duration_ms": elapsed,
            },
        )
        return response

    def _dispatch(
        self,
        method: str,
        target: str,
        headers: Iterable[tuple[str, str]],
        body: bytes,
    ) -> ApiResponse:
        if len(target) > _MAX_URI:
            raise InvalidDataError("request target is too large")
        pairs = [(str(key).lower(), str(value)) for key, value in headers]
        values: dict[str, list[str]] = {}
        for key, value in pairs:
            values.setdefault(key, []).append(value)
        if values.get("transfer-encoding"):
            raise InvalidDataError("transfer encoding is not allowed")
        self._require_auth(values)
        self._require_host(values)
        if "origin" in values:
            raise InvalidDataError("origin is not allowed")
        lengths = values.get("content-length", [])
        if len(lengths) > 1:
            raise InvalidDataError("content length is duplicated")
        if lengths:
            try:
                declared = int(lengths[0])
            except ValueError:
                raise InvalidDataError("content length is invalid") from None
            if declared < 0 or declared != len(body):
                raise InvalidDataError("content length is inconsistent")
        elif body:
            raise InvalidDataError("content length is required")
        if len(body) > _JSON_BODY_LIMIT and not target.startswith("/v1/projects/"):
            raise InvalidDataError("request body is too large")

        split = urlsplit(target)
        path = split.path
        query = parse_qs(split.query, keep_blank_values=True, strict_parsing=False)
        for route in self._routes:
            if route.method != method:
                continue
            match = route.pattern.fullmatch(path)
            if match is None:
                continue
            unknown = set(query) - route.query_keys
            if unknown:
                raise InvalidDataError("unknown query key")
            if len(body) > route.body_limit:
                raise InvalidDataError("request body is too large")
            self._body = body
            self._headers = {key: value for key, value in pairs}
            try:
                return route.handler(match, query)
            finally:
                self._body = b""
                self._headers = {}
        raise NotFoundError("route not found")

    def _require_auth(self, values: dict[str, list[str]]) -> None:
        headers = values.get("authorization", [])
        if len(headers) != 1:
            raise UnauthorizedError("authorization is required")
        scheme, _, supplied = headers[0].partition(" ")
        if scheme.lower() != "bearer" or not supplied:
            raise UnauthorizedError("authorization is invalid")
        if not hmac.compare_digest(supplied.encode("utf-8"), self._token.encode("utf-8")):
            raise UnauthorizedError("authorization is invalid")

    def _require_host(self, values: dict[str, list[str]]) -> None:
        hosts = values.get("host", [])
        expected = f"127.0.0.1:{self._port}"
        if len(hosts) != 1 or hosts[0] != expected:
            raise InvalidDataError("host is not allowed")

    def _build_routes(self) -> tuple[_Route, ...]:
        p = r"/v1/projects/(?P<project_id>" + _UUID_PATTERN + r")"
        rev = p + r"/revisions/(?P<revision_id>" + _UUID_PATTERN + r")"
        page = rev + r"/pages/(?P<page_id>" + _UUID_PATTERN + r")"
        panel = page + r"/panels/(?P<panel_id>" + _UUID_PATTERN + r")"
        c = p + r"/editor-commands"
        project = "/v1/projects/{project_id}"
        revision = project + "/revisions/{revision_id}"
        page_template = revision + "/pages/{page_id}"
        panel_template = page_template + "/panels/{panel_id}"
        routes: list[_Route] = [
            _Route("GET", "/v1/health", re.compile(r"/v1/health"), self._health),
            _Route("GET", "/v1/capabilities", re.compile(r"/v1/capabilities"), self._capabilities),
            _Route("GET", "/v1/openapi.json", re.compile(r"/v1/openapi.json"), self._openapi),
            _Route("GET", "/v1/projects", re.compile(r"/v1/projects"), self._projects),
            _Route("GET", project, re.compile(p), self._project),
            _Route(
                "GET",
                revision + "/pages",
                re.compile(rev + r"/pages"),
                self._pages,
                frozenset({"offset", "limit"}),
            ),
            _Route("GET", page_template, re.compile(page), self._page),
            _Route(
                "GET",
                page_template + "/panels",
                re.compile(page + r"/panels"),
                self._panels,
            ),
            _Route("GET", panel_template, re.compile(panel), self._panel),
            _Route(
                "GET",
                revision + "/visual-bible",
                re.compile(rev + r"/visual-bible"),
                self._visual_bible,
            ),
            _Route(
                "GET",
                revision + "/visual-bible/media/{blob_id}",
                re.compile(rev + r"/visual-bible/media/(?P<blob_id>" + _UUID_PATTERN + r")"),
                self._visual_bible_media,
            ),
            _Route(
                "GET",
                revision + "/layered-artifacts",
                re.compile(rev + r"/layered-artifacts"),
                self._layered_artifacts,
            ),
            _Route(
                "GET",
                revision + "/layered-artifacts/{artifact_id}",
                re.compile(rev + r"/layered-artifacts/(?P<artifact_id>" + _UUID_PATTERN + r")"),
                self._layered_artifact,
            ),
            _Route(
                "GET",
                project + "/exports/{export_id}",
                re.compile(p + r"/exports/(?P<export_id>" + _SHA_PATTERN + r")"),
                self._export,
            ),
            _Route(
                "GET",
                project + "/exports/{export_id}/pages/{page_id}/members/{kind}",
                re.compile(
                    p
                    + r"/exports/(?P<export_id>"
                    + _SHA_PATTERN
                    + r")/pages/(?P<page_id>"
                    + _UUID_PATTERN
                    + r")/members/(?P<kind>ora|layers|text|png|pdf)"
                ),
                self._export_member,
            ),
            _Route(
                "GET",
                project + "/concept-runs",
                re.compile(p + r"/concept-runs"),
                self._concept_runs,
                frozenset({"chapter_id"}),
            ),
            _Route(
                "GET",
                project + "/concept-runs/{run_id}/rounds/{round}",
                re.compile(
                    p + r"/concept-runs/(?P<run_id>" + _UUID_PATTERN + r")/rounds/(?P<round>[0-2])"
                ),
                self._concept_round,
            ),
            _Route(
                "GET",
                project + "/concept-runs/{run_id}/rounds/{round}/media/{asset_id}/{version}",
                re.compile(
                    p
                    + r"/concept-runs/(?P<run_id>"
                    + _UUID_PATTERN
                    + r")/rounds/(?P<round>[0-2])/media/(?P<asset_id>"
                    + _UUID_PATTERN
                    + r")/(?P<version>[1-9][0-9]*)"
                ),
                self._concept_media,
            ),
            _Route(
                "GET",
                project + "/review-runs",
                re.compile(p + r"/review-runs"),
                self._review_runs,
                frozenset({"chapter_id"}),
            ),
            _Route(
                "GET",
                project + "/review-runs/{run_id}",
                re.compile(p + r"/review-runs/(?P<run_id>" + _UUID_PATTERN + r")"),
                self._review_run,
            ),
            _Route(
                "GET",
                panel_template + "/variants",
                re.compile(panel + r"/variants"),
                self._variants,
            ),
            _Route(
                "GET",
                project + "/render-drafts/{draft_id}/members/{media_id}",
                re.compile(
                    p
                    + r"/render-drafts/(?P<draft_id>"
                    + _UUID_PATTERN
                    + r")/members/(?P<media_id>"
                    + _SHA_PATTERN
                    + r")"
                ),
                self._render_member,
            ),
        ]
        if self._commands_enabled:
            routes.extend(
                [
                    _Route(
                        "POST",
                        project + "/editor-commands/jobs",
                        re.compile(c + r"/jobs"),
                        self._reserve_job,
                    ),
                    _Route(
                        "POST",
                        project + "/editor-commands/jobs/{command_id}/execute",
                        re.compile(c + r"/jobs/(?P<command_id>" + _UUID_PATTERN + r")/execute"),
                        self._execute_job,
                    ),
                    _Route(
                        "GET",
                        project + "/editor-commands/jobs/{command_id}",
                        re.compile(c + r"/jobs/(?P<command_id>" + _UUID_PATTERN + r")"),
                        self._job_status,
                    ),
                    _Route(
                        "GET",
                        project + "/editor-commands/jobs",
                        re.compile(c + r"/jobs"),
                        self._jobs,
                        frozenset({"limit", "cursor"}),
                    ),
                    _Route(
                        "PUT",
                        project + "/editor-commands/concept-snapshots/{snapshot_id}",
                        re.compile(
                            c + r"/concept-snapshots/(?P<snapshot_id>" + _UUID_PATTERN + r")"
                        ),
                        self._snapshot,
                        body_limit=16 * 1024 * 1024,
                    ),
                ]
            )
        return tuple(routes)

    # -- routes ----------------------------------------------------------

    def _health(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del match, query
        if self._shutdown.is_set():
            return _json({"error": {"code": "service_unavailable"}}, status=503)
        return _json({"status": "ready", "api_major": API_VERSION})

    def _capabilities(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del match, query
        model = self._reads.capabilities(commands=self._commands_enabled)
        return _json(model)

    def _openapi(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del match, query
        return _json(openapi_document(self._port))

    def _projects(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del match, query
        return _json(self._reads.projects())

    def _project(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        projects = self._reads.projects()
        project = projects.projects[0]
        if str(project.project_id) != match["project_id"].lower():
            raise NotFoundError("project not found")
        return _json(project)

    def _pages(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        self._require_project(match)
        offset = _int_query(query, "offset", 0, 0, 1_000_000)
        limit = _int_query(query, "limit", 100, 1, 100)
        return _json(self._reads.pages(_uuid(match["revision_id"]), offset=offset, limit=limit))

    def _page(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        return _json(self._reads.page(_uuid(match["revision_id"]), _uuid(match["page_id"])))

    def _panels(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        return _json(self._reads.panels(_uuid(match["revision_id"]), _uuid(match["page_id"])))

    def _panel(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        return _json(
            self._reads.panel(
                _uuid(match["revision_id"]),
                _uuid(match["page_id"]),
                _uuid(match["panel_id"]),
            )
        )

    def _visual_bible(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        return _json(self._reads.visual_bible(_uuid(match["revision_id"])))

    def _visual_bible_media(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        data, media_type = self._reads.visual_bible_media(
            _uuid(match["revision_id"]), _uuid(match["blob_id"])
        )
        return _binary(data, media_type, hashlib.sha256(data).hexdigest())

    def _layered_artifacts(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        return _json(
            {
                "artifacts": [
                    item.model_dump(mode="json")
                    for item in self._reads.layered_artifacts(_uuid(match["revision_id"]))
                ]
            }
        )

    def _layered_artifact(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        data, media_type = self._reads.layered_artifact(
            _uuid(match["revision_id"]), _uuid(match["artifact_id"])
        )
        return _binary(data, media_type, hashlib.sha256(data).hexdigest())

    def _export(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        return _json(self._reads.export(match["export_id"]))

    def _export_member(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        data, media_type, digest = self._reads.export_member(
            match["export_id"], _uuid(match["page_id"]), match["kind"]
        )
        return _binary(data, media_type, digest)

    def _concept_runs(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        self._require_project(match)
        chapter_id = _required_uuid(query, "chapter_id")
        return _json(self._reads.concept_runs(chapter_id))

    def _concept_round(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        return _json(self._reads.concept_round(_uuid(match["run_id"]), int(match["round"])))

    def _concept_media(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        data, media_type = self._reads.concept_media(
            _uuid(match["run_id"]),
            int(match["round"]),
            _uuid(match["asset_id"]),
            int(match["version"]),
        )
        return _binary(data, media_type, hashlib.sha256(data).hexdigest())

    def _review_runs(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        self._require_project(match)
        chapter_id = _required_uuid(query, "chapter_id")
        return _json(self._reads.review_runs(chapter_id))

    def _review_run(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        return _json(self._reads.review_run(_uuid(match["run_id"])))

    def _variants(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        rows = self._reads.variants(
            _uuid(match["revision_id"]),
            _uuid(match["page_id"]),
            _uuid(match["panel_id"]),
        )
        return _json({"variants": list(rows)})

    def _render_member(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        data, media_type = self._reads.render_draft_member(
            _uuid(match["draft_id"]), match["media_id"]
        )
        return _binary(data, media_type, hashlib.sha256(data).hexdigest())

    def _reserve_job(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        command = self._parse_command()
        receipt = self._commands.reserve(command)
        return _json(receipt_to_job(receipt).model_dump(mode="json"), status=202)

    def _execute_job(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        command = self._parse_command()
        if str(command.command_id) != match["command_id"].lower():
            raise InvalidDataError("command identifier does not match the route")
        if not self._execution.acquire(blocking=False):
            raise WorkflowBusyError("another command is executing")
        try:
            receipt = self._commands.execute(command)
        finally:
            self._execution.release()
        return _json(receipt_to_job(receipt).model_dump(mode="json"))

    def _job_status(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        receipt = self._commands.status(_uuid(match["command_id"]))
        return _json(receipt_to_job(receipt).model_dump(mode="json"))

    def _jobs(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        self._require_project(match)
        limit = _int_query(query, "limit", 50, 1, 100)
        cursor = query.get("cursor", [None])[0]
        receipts = self._commands.list_jobs(limit=limit, cursor=cursor)
        next_cursor = None if len(receipts) < limit else str(receipts[-1].command_id)
        return _json(
            JobListV1(
                jobs=tuple(receipt_to_job(item) for item in receipts),
                next_cursor=next_cursor,
            ).model_dump(mode="json")
        )

    def _snapshot(self, match: re.Match[str], query: dict[str, list[str]]) -> ApiResponse:
        del query
        self._require_project(match)
        body = self._body
        digest = self._headers.get("x-content-sha256", "")
        if len(digest) != 64 or any(item not in "0123456789abcdef" for item in digest):
            raise InvalidDataError("snapshot digest is required")
        if hashlib.sha256(body).hexdigest() != digest:
            raise InvalidDataError("snapshot digest does not match")
        model = self._commands.stage_snapshot(_uuid(match["snapshot_id"]), body, digest)
        return _json(model.model_dump(mode="json"), status=201)

    # -- helpers ---------------------------------------------------------

    def _require_project(self, match: re.Match[str]) -> None:
        if match["project_id"].lower() != str(self._reads.project_id):
            raise NotFoundError("project not found")

    def _parse_command(self) -> CommandV1:
        if not self._body:
            raise InvalidDataError("command body is required")
        try:
            payload = json.loads(self._body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise InvalidDataError("command body is not valid JSON") from None
        if not isinstance(payload, dict):
            raise InvalidDataError("command body is not an object")
        try:
            return _COMMAND_ADAPTER.validate_python(payload)
        except ValidationError:
            raise InvalidDataError("command body is invalid") from None

    # The HTTP handler sets these per request before dispatch.
    _body: bytes = b""
    _headers: dict[str, str] = {}


class _Handler(BaseHTTPRequestHandler):
    server_version = "NemuGraphLocalAPI/1"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 10

    def do_GET(self) -> None:
        self._serve()

    def do_POST(self) -> None:
        self._serve()

    def do_PUT(self) -> None:
        self._serve()

    def log_message(self, format: str, *args: object) -> None:
        return

    def _serve(self) -> None:
        app: LocalApiApp = self.server.app  # type: ignore[attr-defined]
        try:
            length = self.headers.get("Content-Length")
            if self.headers.get("Transfer-Encoding") is not None:
                self._reject(400)
                return
            if length is None:
                body = b""
            else:
                try:
                    size = int(length)
                except ValueError:
                    self._reject(400)
                    return
                if size < 0 or size > 16 * 1024 * 1024:
                    self._reject(413)
                    return
                body = self.rfile.read(size)
            app._body = body
            app._headers = {key.lower(): value for key, value in self.headers.items()}
            response = app.dispatch(
                self.command,
                self.path,
                list(self.headers.items()),
                body,
            )
        finally:
            app._body = b""
            app._headers = {}
        self.send_response(response.status)
        self.send_header("Content-Type", response.media_type)
        self.send_header("Content-Length", str(len(response.body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in response.headers.items():
            self.send_header(key, value)
        self.end_headers()
        if response.body:
            self.wfile.write(response.body)

    def _reject(self, status: int) -> None:
        payload = json.dumps({"error": {"code": "invalid_data"}}, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)
        self.close_connection = True


class LocalApiServer:
    """A loopback-only threaded server with one command-execution slot."""

    def __init__(self, app: LocalApiApp, *, port: int) -> None:
        self._app = app
        self._server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
        self._server.daemon_threads = True
        self._server.request_queue_size = 16
        self._server.app = app  # type: ignore[attr-defined]
        self._port = int(self._server.server_address[1])
        try:
            self._lock = app.acquire_execution_lock()
        except BaseException:
            self._server.server_close()
            raise
        self._lock_released = False

    @property
    def port(self) -> int:
        return self._port

    def _release_lock(self) -> None:
        if not self._lock_released:
            self._lock_released = True
            self._app.release_execution_lock(self._lock)

    def serve_forever(self) -> None:
        _LOGGER.info(
            "local API listening",
            extra={"event": "local_api_listening", "status": "listening"},
        )
        try:
            self._server.serve_forever(poll_interval=0.2)
        finally:
            self._server.server_close()
            self._release_lock()
            self._app.close()
            _LOGGER.info(
                "local API stopped",
                extra={"event": "local_api_stopped", "status": "stopped"},
            )

    def shutdown(self) -> None:
        self._app.begin_drain()
        self._server.shutdown()
        self._release_lock()


def generate_token() -> str:
    return secrets.token_urlsafe(32)


def _uuid(value: str) -> UUID:
    try:
        return UUID(value)
    except (TypeError, ValueError):
        raise InvalidDataError("identifier is invalid") from None


def _required_uuid(query: dict[str, list[str]], key: str) -> UUID:
    values = query.get(key)
    if not values or len(values) != 1:
        raise InvalidDataError("required query parameter is missing")
    return _uuid(values[0])


def _int_query(
    query: dict[str, list[str]], key: str, default: int, minimum: int, maximum: int
) -> int:
    values = query.get(key)
    if not values:
        return default
    if len(values) != 1:
        raise InvalidDataError("query parameter is duplicated")
    try:
        value = int(values[0])
    except ValueError:
        raise InvalidDataError("query parameter is invalid") from None
    if not minimum <= value <= maximum:
        raise InvalidDataError("query parameter is out of range")
    return value


def _json(model: Any, *, status: int = 200) -> ApiResponse:
    if hasattr(model, "model_dump"):
        payload = model.model_dump(mode="json")
    elif isinstance(model, dict):
        payload = model
    else:
        payload = model
    body = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return ApiResponse(status=status, body=body)


def _binary(data: bytes, media_type: str, digest: str) -> ApiResponse:
    if not 0 <= len(data) <= _MAX_ARTIFACT:
        raise StorageError("artifact is too large")
    return ApiResponse(
        status=200,
        body=data,
        media_type=media_type,
        headers={"X-Content-SHA256": digest},
    )


def _error_response(error: NemuError) -> ApiResponse:
    if isinstance(error, UnauthorizedError):
        status = 401
        code = "unauthorized"
    elif isinstance(error, ForbiddenError):
        status = 403
        code = "forbidden"
    elif isinstance(error, NotFoundError):
        status = 404
        code = "not_found"
    elif isinstance(error, (RevisionConflictError, WorkflowConflictError)):
        status = 409
        code = error.code
    elif isinstance(error, WorkflowBusyError):
        status = 409
        code = "workflow_busy"
    elif isinstance(error, InvalidDataError):
        status = 400
        code = "invalid_data"
    elif isinstance(error, StorageError):
        status = 500
        code = "storage_error"
    else:
        status = 500
        code = "storage_error"
    body = json.dumps({"error": {"code": code}}, separators=(",", ":")).encode("utf-8")
    return ApiResponse(status=status, body=body)


def openapi_document(port: int = 8765) -> dict[str, object]:
    """Build the reproducible OpenAPI 3.1 document for the local API."""

    def ref(name: str) -> dict[str, str]:
        return {"$ref": f"#/components/schemas/{name}"}

    def response(description: str, schema: Mapping[str, object] | None = None) -> dict[str, object]:
        payload: dict[str, object] = {"description": description}
        if schema is not None:
            payload["content"] = {"application/json": {"schema": schema}}
        return payload

    def path_parameter(name: str, format: str = "uuid") -> dict[str, object]:
        return {
            "name": name,
            "in": "path",
            "required": True,
            "schema": {"type": "string", "format": format},
        }

    def query_parameter(
        name: str, type_: str = "uuid", *, minimum: int | None = None
    ) -> dict[str, object]:
        schema: dict[str, object] = {"type": type_}
        if type_ == "uuid":
            schema["format"] = "uuid"
        if minimum is not None:
            schema["minimum"] = minimum
        return {"name": name, "in": "query", "required": False, "schema": schema}

    def binary_response(description: str, media_type: str | tuple[str, ...]) -> dict[str, object]:
        media_types = (media_type,) if isinstance(media_type, str) else media_type
        return {
            "description": description,
            "headers": {
                "X-Content-SHA256": {
                    "schema": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                }
            },
            "content": {
                item: {"schema": {"type": "string", "format": "binary"}} for item in media_types
            },
        }

    error = ref("ErrorEnvelopeV1")
    paths: dict[str, object] = {
        "/v1/health": {
            "get": {
                "operationId": "health",
                "responses": {
                    "200": response("Ready", ref("HealthV1")),
                    "401": response("Unauthorized", error),
                    "503": response("Draining", error),
                },
            }
        },
        "/v1/capabilities": {
            "get": {
                "operationId": "capabilities",
                "responses": {
                    "200": response("Capabilities", ref("CapabilitiesV1")),
                    "401": response("Unauthorized", error),
                },
            }
        },
        "/v1/openapi.json": {
            "get": {
                "operationId": "openapi",
                "responses": {"200": response("OpenAPI document")},
            }
        },
        "/v1/projects": {
            "get": {
                "operationId": "listProjects",
                "responses": {"200": response("Projects", ref("ProjectListV1"))},
            }
        },
        "/v1/projects/{project_id}": {
            "get": {
                "operationId": "project",
                "parameters": [path_parameter("project_id")],
                "responses": {"200": response("Project", ref("ProjectSummaryV1"))},
            }
        },
        "/v1/projects/{project_id}/revisions/{revision_id}/pages": {
            "get": {
                "operationId": "listPages",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("revision_id"),
                    query_parameter("offset", "integer", minimum=0),
                    query_parameter("limit", "integer", minimum=1),
                ],
                "responses": {"200": response("Pages", ref("PageListV1"))},
            }
        },
        "/v1/projects/{project_id}/revisions/{revision_id}/pages/{page_id}": {
            "get": {
                "operationId": "page",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("revision_id"),
                    path_parameter("page_id"),
                ],
                "responses": {"200": response("Page", ref("PageViewV1"))},
            }
        },
        "/v1/projects/{project_id}/revisions/{revision_id}/pages/{page_id}/panels": {
            "get": {
                "operationId": "listPanels",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("revision_id"),
                    path_parameter("page_id"),
                ],
                "responses": {"200": response("Panels", ref("PanelListV1"))},
            }
        },
        "/v1/projects/{project_id}/revisions/{revision_id}/pages/{page_id}/panels/{panel_id}": {
            "get": {
                "operationId": "panel",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("revision_id"),
                    path_parameter("page_id"),
                    path_parameter("panel_id"),
                ],
                "responses": {"200": response("Panel", ref("PanelViewV1"))},
            }
        },
        "/v1/projects/{project_id}/revisions/{revision_id}/pages/{page_id}/panels/{panel_id}/variants": {
            "get": {
                "operationId": "listVariants",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("revision_id"),
                    path_parameter("page_id"),
                    path_parameter("panel_id"),
                ],
                "responses": {"200": response("Variants", ref("VariantListV1"))},
            }
        },
        "/v1/projects/{project_id}/revisions/{revision_id}/visual-bible": {
            "get": {
                "operationId": "visualBible",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("revision_id"),
                ],
                "responses": {"200": response("Visual Bible", ref("VisualBibleViewV1"))},
            }
        },
        "/v1/projects/{project_id}/revisions/{revision_id}/visual-bible/media/{blob_id}": {
            "get": {
                "operationId": "visualBibleMedia",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("revision_id"),
                    path_parameter("blob_id"),
                ],
                "responses": {"200": binary_response("Verified media", "image/png")},
            }
        },
        "/v1/projects/{project_id}/revisions/{revision_id}/layered-artifacts": {
            "get": {
                "operationId": "listLayeredArtifacts",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("revision_id"),
                ],
                "responses": {"200": response("Layered artifacts", ref("LayeredArtifactListV1"))},
            }
        },
        "/v1/projects/{project_id}/revisions/{revision_id}/layered-artifacts/{artifact_id}": {
            "get": {
                "operationId": "layeredArtifact",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("revision_id"),
                    path_parameter("artifact_id"),
                ],
                "responses": {
                    "200": binary_response(
                        "Layered artifact", ("image/openraster", "image/svg+xml")
                    )
                },
            }
        },
        "/v1/projects/{project_id}/exports/{export_id}": {
            "get": {
                "operationId": "exportManifest",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("export_id", "sha256"),
                ],
                "responses": {"200": response("Export manifest", ref("ExportManifestV1"))},
            }
        },
        "/v1/projects/{project_id}/exports/{export_id}/pages/{page_id}/members/{kind}": {
            "get": {
                "operationId": "exportMember",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("export_id", "sha256"),
                    path_parameter("page_id"),
                    {
                        "name": "kind",
                        "in": "path",
                        "required": True,
                        "schema": {
                            "type": "string",
                            "enum": ["ora", "layers", "text", "png", "pdf"],
                        },
                    },
                ],
                "responses": {
                    "200": binary_response("Verified export member", "application/octet-stream")
                },
            }
        },
        "/v1/projects/{project_id}/concept-runs": {
            "get": {
                "operationId": "listConceptRuns",
                "parameters": [
                    path_parameter("project_id"),
                    query_parameter("chapter_id"),
                ],
                "responses": {"200": response("Concept runs", ref("ConceptRunListV1"))},
            }
        },
        "/v1/projects/{project_id}/concept-runs/{run_id}/rounds/{round}": {
            "get": {
                "operationId": "conceptRound",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("run_id"),
                    {
                        "name": "round",
                        "in": "path",
                        "required": True,
                        "schema": {"type": "integer", "enum": [0, 1, 2]},
                    },
                ],
                "responses": {"200": response("Concept round", ref("ConceptRoundV1"))},
            }
        },
        "/v1/projects/{project_id}/concept-runs/{run_id}/rounds/{round}/media/{asset_id}/{version}": {
            "get": {
                "operationId": "conceptMedia",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("run_id"),
                    {
                        "name": "round",
                        "in": "path",
                        "required": True,
                        "schema": {"type": "integer", "enum": [0, 1, 2]},
                    },
                    path_parameter("asset_id"),
                    {
                        "name": "version",
                        "in": "path",
                        "required": True,
                        "schema": {"type": "integer", "minimum": 1},
                    },
                ],
                "responses": {"200": binary_response("Verified concept media", "image/png")},
            }
        },
        "/v1/projects/{project_id}/review-runs": {
            "get": {
                "operationId": "listReviewRuns",
                "parameters": [
                    path_parameter("project_id"),
                    query_parameter("chapter_id"),
                ],
                "responses": {"200": response("Review runs", ref("ReviewRunListV1"))},
            }
        },
        "/v1/projects/{project_id}/review-runs/{run_id}": {
            "get": {
                "operationId": "reviewRun",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("run_id"),
                ],
                "responses": {"200": response("Review status", ref("ReviewStatusV1"))},
            }
        },
        "/v1/projects/{project_id}/render-drafts/{draft_id}/members/{media_id}": {
            "get": {
                "operationId": "renderDraftMember",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("draft_id"),
                    path_parameter("media_id", "sha256"),
                ],
                "responses": {"200": binary_response("Verified draft media", "image/png")},
            }
        },
        "/v1/projects/{project_id}/editor-commands/jobs": {
            "post": {
                "operationId": "reserveCommand",
                "parameters": [path_parameter("project_id")],
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {"schema": ref("CommandV1")}},
                },
                "responses": {"202": response("Reserved", ref("JobPhaseV1"))},
            },
            "get": {
                "operationId": "listCommands",
                "parameters": [
                    path_parameter("project_id"),
                    query_parameter("limit", "integer", minimum=1),
                    query_parameter("cursor", "string"),
                ],
                "responses": {"200": response("Commands", ref("JobListV1"))},
            },
        },
        "/v1/projects/{project_id}/editor-commands/jobs/{command_id}": {
            "get": {
                "operationId": "commandStatus",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("command_id"),
                ],
                "responses": {"200": response("Command status", ref("JobPhaseV1"))},
            }
        },
        "/v1/projects/{project_id}/editor-commands/jobs/{command_id}/execute": {
            "post": {
                "operationId": "executeCommand",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("command_id"),
                ],
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {"schema": ref("CommandV1")}},
                },
                "responses": {"200": response("Executed", ref("JobPhaseV1"))},
            }
        },
        "/v1/projects/{project_id}/editor-commands/concept-snapshots/{snapshot_id}": {
            "put": {
                "operationId": "stageConceptSnapshot",
                "parameters": [
                    path_parameter("project_id"),
                    path_parameter("snapshot_id"),
                ],
                "requestBody": {
                    "required": True,
                    "content": {"image/png": {"schema": {"type": "string", "format": "binary"}}},
                },
                "responses": {"201": response("Staged", ref("SnapshotReceiptV1"))},
            }
        },
    }
    components: dict[str, object] = {
        "schemas": {
            "HealthV1": {
                "type": "object",
                "required": ["status", "api_major"],
                "properties": {
                    "status": {"type": "string", "const": "ready"},
                    "api_major": {"type": "integer", "const": API_VERSION},
                },
            },
            "ErrorEnvelopeV1": {
                "type": "object",
                "required": ["error"],
                "properties": {
                    "error": {
                        "type": "object",
                        "required": ["code"],
                        "properties": {"code": {"type": "string"}},
                    }
                },
            },
            "CapabilitiesV1": {
                "type": "object",
                "required": [
                    "api_version",
                    "core_version",
                    "storyboard_schema_versions",
                    "artifact_kinds",
                    "layered_media_types",
                ],
                "properties": {
                    "api_version": {"type": "integer", "const": API_VERSION},
                    "core_version": {"type": "string"},
                    "storyboard_schema_versions": {
                        "type": "array",
                        "items": {"type": "integer"},
                    },
                    "artifact_kinds": {"type": "array", "items": {"type": "string"}},
                    "layered_media_types": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "extensions": {
                        "type": "object",
                        "additionalProperties": {"type": "integer"},
                    },
                },
            },
            "ProjectSummaryV1": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string", "format": "uuid"},
                    "title": {"type": "string"},
                    "head_revision_id": {
                        "type": ["string", "null"],
                        "format": "uuid",
                    },
                },
            },
            "ProjectListV1": {
                "type": "object",
                "properties": {
                    "projects": {
                        "type": "array",
                        "items": ref("ProjectSummaryV1"),
                    }
                },
            },
            "VisualBibleViewV1": {
                "type": "object",
                "additionalProperties": True,
            },
            "LayeredArtifactV1": {
                "type": "object",
                "additionalProperties": True,
            },
            "LayeredArtifactListV1": {
                "type": "object",
                "properties": {"artifacts": {"type": "array", "items": ref("LayeredArtifactV1")}},
            },
            "ExportManifestV1": {
                "type": "object",
                "additionalProperties": True,
            },
            "ConceptRunListV1": {
                "type": "object",
                "properties": {"runs": {"type": "array", "items": {"type": "object"}}},
            },
            "ConceptRoundV1": {
                "type": "object",
                "additionalProperties": True,
            },
            "ReviewRunListV1": {
                "type": "object",
                "properties": {"runs": {"type": "array", "items": {"type": "object"}}},
            },
            "ReviewStatusV1": {
                "type": "object",
                "additionalProperties": True,
            },
            "VariantListV1": {
                "type": "object",
                "properties": {"variants": {"type": "array", "items": {"type": "object"}}},
            },
            "PageViewV1": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string", "format": "uuid"},
                    "chapter_id": {"type": "string", "format": "uuid"},
                    "page_id": {"type": "string", "format": "uuid"},
                    "page_number": {"type": "integer"},
                    "requested_revision_id": {"type": "string", "format": "uuid"},
                    "structural_base_revision_id": {"type": "string", "format": "uuid"},
                    "current_head_revision_id": {"type": "string", "format": "uuid"},
                    "compatible": {"type": "boolean"},
                    "reading_order": {
                        "type": "array",
                        "items": {"type": "string", "format": "uuid"},
                    },
                    "bound": {"type": "boolean"},
                    "structural_manifest_id": {"type": ["string", "null"]},
                    "structural_page_id": {
                        "type": ["string", "null"],
                        "format": "uuid",
                    },
                    "layout_sha256": {"type": ["string", "null"]},
                    "bindings_digest": {"type": ["string", "null"]},
                    "initial_export_id": {"type": ["string", "null"]},
                    "working": {
                        "type": ["object", "null"],
                        "additionalProperties": True,
                    },
                },
            },
            "PageListV1": {
                "type": "object",
                "properties": {
                    "pages": {"type": "array", "items": ref("PageViewV1")},
                    "next_cursor": {"type": ["integer", "null"]},
                },
            },
            "PanelViewV1": {
                "type": "object",
                "additionalProperties": True,
            },
            "PanelListV1": {
                "type": "object",
                "properties": {"panels": {"type": "array", "items": ref("PanelViewV1")}},
            },
            "JobPhaseV1": {
                "type": "object",
                "properties": {
                    "command_id": {"type": "string", "format": "uuid"},
                    "kind": {"type": "string"},
                    "phase": {"type": "string"},
                    "stage": {"type": ["string", "null"]},
                    "progress": {"type": ["number", "null"]},
                    "retryable": {"type": "boolean"},
                    "result": {"type": ["object", "null"], "additionalProperties": True},
                    "error_code": {"type": ["string", "null"]},
                    "poll_after_ms": {"type": "integer"},
                },
            },
            "JobListV1": {
                "type": "object",
                "properties": {
                    "jobs": {"type": "array", "items": ref("JobPhaseV1")},
                    "next_cursor": {"type": ["string", "null"]},
                },
            },
            "SnapshotReceiptV1": {
                "type": "object",
                "properties": {
                    "snapshot_id": {"type": "string", "format": "uuid"},
                    "sha256": {"type": "string"},
                    "size_bytes": {"type": "integer"},
                    "media_type": {"type": "string", "const": "image/png"},
                    "disposition": {"type": "string"},
                },
            },
            "CommandV1": {
                "type": "object",
                "required": ["kind", "command_id"],
                "discriminator": {"propertyName": "kind"},
                "oneOf": [
                    {"$ref": "#/components/schemas/PanelRenderCommandV1"},
                    {"$ref": "#/components/schemas/PageExportCommandV1"},
                    {"$ref": "#/components/schemas/PageSyncCommandV1"},
                    {"$ref": "#/components/schemas/ConceptDecisionCommandV1"},
                    {"$ref": "#/components/schemas/ReviewDecisionCommandV1"},
                    {"$ref": "#/components/schemas/ConceptSnapshotCommandV1"},
                ],
            },
            "PanelRenderCommandV1": {
                "type": "object",
                "required": [
                    "kind",
                    "command_id",
                    "expected_head",
                    "chapter_id",
                    "page_id",
                    "panel_id",
                ],
                "properties": {
                    "kind": {"const": "panel_render"},
                    "command_id": {"type": "string", "format": "uuid"},
                    "expected_head": {"type": "string", "format": "uuid"},
                    "chapter_id": {"type": "string", "format": "uuid"},
                    "page_id": {"type": "string", "format": "uuid"},
                    "panel_id": {"type": "string", "format": "uuid"},
                    "preset_id": {"type": ["string", "null"]},
                    "seed": {"type": ["integer", "null"]},
                    "parent_draft_id": {"type": ["string", "null"], "format": "uuid"},
                },
            },
            "PageExportCommandV1": {
                "type": "object",
                "required": ["kind", "command_id", "expected_head", "chapter_id", "page_id"],
                "properties": {
                    "kind": {"const": "page_export"},
                    "command_id": {"type": "string", "format": "uuid"},
                    "expected_head": {"type": "string", "format": "uuid"},
                    "chapter_id": {"type": "string", "format": "uuid"},
                    "page_id": {"type": "string", "format": "uuid"},
                    "drafts": {"type": "array", "items": {"type": "object"}},
                },
            },
            "PageSyncCommandV1": {
                "type": "object",
                "required": [
                    "kind",
                    "command_id",
                    "expected_head",
                    "page_id",
                    "artist_save_id",
                    "path",
                ],
                "properties": {
                    "kind": {"const": "page_sync"},
                    "command_id": {"type": "string", "format": "uuid"},
                    "expected_head": {"type": "string", "format": "uuid"},
                    "page_id": {"type": "string", "format": "uuid"},
                    "previous_artist_save_id": {
                        "type": ["string", "null"],
                        "format": "uuid",
                    },
                    "artist_save_id": {"type": "string", "format": "uuid"},
                    "path": {"type": "string"},
                    "layers": {"type": "array", "items": {"type": "object"}},
                },
            },
            "ConceptDecisionCommandV1": {
                "type": "object",
                "required": [
                    "kind",
                    "command_id",
                    "run_id",
                    "interrupt_id",
                    "review_id",
                    "expected_head",
                    "candidate_id",
                    "candidate_version",
                    "action",
                ],
                "properties": {
                    "kind": {"const": "concept_decision"},
                    "command_id": {"type": "string", "format": "uuid"},
                    "run_id": {"type": "string", "format": "uuid"},
                    "interrupt_id": {"type": "string"},
                    "review_id": {"type": "string", "format": "uuid"},
                    "expected_head": {"type": "string", "format": "uuid"},
                    "expected_entry": {"type": ["object", "null"]},
                    "candidate_id": {"type": "string", "format": "uuid"},
                    "candidate_version": {"type": "integer"},
                    "action": {"type": "string", "enum": ["approve", "reject", "revise"]},
                    "note": {"type": ["string", "null"]},
                },
            },
            "ReviewDecisionCommandV1": {
                "type": "object",
                "required": [
                    "kind",
                    "command_id",
                    "run_id",
                    "interrupt_id",
                    "round",
                    "expected_creative_head",
                    "candidate_id",
                    "candidate_digest",
                    "action",
                ],
                "properties": {
                    "kind": {"const": "review_decision"},
                    "command_id": {"type": "string", "format": "uuid"},
                    "run_id": {"type": "string", "format": "uuid"},
                    "interrupt_id": {"type": "string"},
                    "round": {"type": "integer"},
                    "expected_creative_head": {"type": "string", "format": "uuid"},
                    "expected_incremental_revision_id": {
                        "type": ["string", "null"],
                        "format": "uuid",
                    },
                    "candidate_id": {"type": "string", "format": "uuid"},
                    "candidate_digest": {"type": "string"},
                    "action": {"type": "string", "enum": ["approve", "reject", "revise"]},
                    "edit": {"type": ["object", "null"]},
                },
            },
            "ConceptSnapshotCommandV1": {
                "type": "object",
                "required": [
                    "kind",
                    "command_id",
                    "expected_head",
                    "chapter_id",
                    "run_id",
                    "round",
                    "snapshot_id",
                ],
                "properties": {
                    "kind": {"const": "concept_snapshot"},
                    "command_id": {"type": "string", "format": "uuid"},
                    "expected_head": {"type": "string", "format": "uuid"},
                    "chapter_id": {"type": "string", "format": "uuid"},
                    "run_id": {"type": "string", "format": "uuid"},
                    "round": {"type": "integer"},
                    "snapshot_id": {"type": "string", "format": "uuid"},
                    "sheets": {"type": "array", "items": {"type": "object"}},
                },
            },
        }
    }
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "NemuGraph Local Editor API",
            "version": "1.0.0",
            "description": (
                "Authenticated loopback API. Read routes preserve the original v1 "
                "baseline; mutating editor commands exist only when the "
                "editor_commands extension is negotiated."
            ),
        },
        "servers": [{"url": f"http://127.0.0.1:{port}"}],
        "paths": paths,
        "components": components,
    }


__all__ = [
    "ApiResponse",
    "LocalApiApp",
    "LocalApiServer",
    "generate_token",
    "openapi_document",
]
