"""Asynchronous HTTP client and optional Qt transport for the Krita docker.

Only the Python standard library is imported at module load. The Qt transport is
created lazily and never imported in host-free tests.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, urlencode

JSON = Dict[str, Any]
Callback = Callable[[bool, int, Dict[str, str], bytes, str], None]
MAX_JSON = 256 * 1024
MAX_ARTIFACT = 128 * 1024 * 1024


class ClientError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class TransportResponse:
    status: int
    headers: Dict[str, str]
    body: bytes


class Transport:
    """Callback transport; implementations must never follow cross-origin links."""

    def request(
        self,
        method: str,
        url: str,
        headers: Dict[str, str],
        body: Optional[bytes],
        callback: Callback,
        timeout_ms: int,
    ) -> None:
        raise NotImplementedError


class ApiClient:
    """Minimal contract decoder over one explicit loopback endpoint."""

    def __init__(self, transport: Transport, *, port: int, token: str) -> None:
        if not 0 < port < 65536:
            raise ClientError("invalid_port", "port is invalid")
        self._transport = transport
        self._base = f"http://127.0.0.1:{port}"
        self._token = token

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
        }

    def _request(
        self,
        method: str,
        path: str,
        callback: Callable[[Optional[JSON], Optional[ClientError]], None],
        *,
        body: Optional[bytes] = None,
        timeout_ms: int = 10000,
        content_type: str = "application/json",
        binary: bool = False,
    ) -> None:
        headers = self._headers()
        if body is not None:
            headers["Content-Type"] = content_type
            headers["Content-Length"] = str(len(body))
        url = self._base + path

        def done(
            ok: bool,
            status: int,
            response_headers: Dict[str, str],
            payload: bytes,
            error_code: str,
        ) -> None:
            if not ok:
                callback(None, ClientError(error_code or "network_error", "request failed"))
                return
            if status >= 400:
                code = f"http_{status}"
                try:
                    decoded = json.loads(payload.decode("utf-8"))
                    code = str(decoded.get("error", {}).get("code", code))
                except (ValueError, UnicodeDecodeError, AttributeError):
                    pass
                callback(None, ClientError(code, "request was rejected"))
                return
            if binary:
                callback({"body": payload, "headers": response_headers}, None)  # type: ignore[arg-type]
                return
            if len(payload) > MAX_JSON:
                callback(None, ClientError("response_too_large", "response is too large"))
                return
            try:
                decoded = json.loads(payload.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                callback(None, ClientError("invalid_response", "response is not JSON"))
                return
            if not isinstance(decoded, dict):
                callback(None, ClientError("invalid_response", "response is not an object"))
                return
            callback(decoded, None)

        self._transport.request(method, url, headers, body, done, timeout_ms)

    def capabilities(
        self, callback: Callable[[Optional[JSON], Optional[ClientError]], None]
    ) -> None:
        self._request("GET", "/v1/capabilities", callback)

    def projects(self, callback: Callable[[Optional[JSON], Optional[ClientError]], None]) -> None:
        self._request("GET", "/v1/projects", callback)

    def pages(
        self,
        project_id: str,
        revision_id: str,
        callback: Callable[[Optional[JSON], Optional[ClientError]], None],
        *,
        offset: int = 0,
        limit: int = 100,
    ) -> None:
        query = urlencode({"offset": offset, "limit": limit})
        path = f"/v1/projects/{quote(project_id)}/revisions/{quote(revision_id)}/pages?{query}"
        self._request("GET", path, callback)

    def panels(
        self,
        project_id: str,
        revision_id: str,
        page_id: str,
        callback: Callable[[Optional[JSON], Optional[ClientError]], None],
    ) -> None:
        path = f"/v1/projects/{quote(project_id)}/revisions/{quote(revision_id)}/pages/{quote(page_id)}/panels"
        self._request("GET", path, callback)

    def concept_round(
        self,
        project_id: str,
        run_id: str,
        round_number: int,
        callback: Callable[[Optional[JSON], Optional[ClientError]], None],
    ) -> None:
        path = (
            f"/v1/projects/{quote(project_id)}/concept-runs/{quote(run_id)}/rounds/{round_number}"
        )
        self._request("GET", path, callback)

    def concept_runs(
        self,
        project_id: str,
        chapter_id: str,
        callback: Callable[[Optional[JSON], Optional[ClientError]], None],
    ) -> None:
        query = urlencode({"chapter_id": chapter_id})
        path = f"/v1/projects/{quote(project_id)}/concept-runs?{query}"
        self._request("GET", path, callback)

    def visual_bible(
        self,
        project_id: str,
        revision_id: str,
        callback: Callable[[Optional[JSON], Optional[ClientError]], None],
    ) -> None:
        path = f"/v1/projects/{quote(project_id)}/revisions/{quote(revision_id)}/visual-bible"
        self._request("GET", path, callback)

    def reserve_job(
        self,
        project_id: str,
        command: JSON,
        callback: Callable[[Optional[JSON], Optional[ClientError]], None],
    ) -> None:
        path = f"/v1/projects/{quote(project_id)}/editor-commands/jobs"
        self._request("POST", path, callback, body=_json_bytes(command))

    def execute_job(
        self,
        project_id: str,
        command: JSON,
        callback: Callable[[Optional[JSON], Optional[ClientError]], None],
        *,
        timeout_ms: int = 30 * 60 * 1000,
    ) -> None:
        command_id = str(command.get("command_id", ""))
        path = f"/v1/projects/{quote(project_id)}/editor-commands/jobs/{quote(command_id)}/execute"
        self._request("POST", path, callback, body=_json_bytes(command), timeout_ms=timeout_ms)

    def job_status(
        self,
        project_id: str,
        command_id: str,
        callback: Callable[[Optional[JSON], Optional[ClientError]], None],
    ) -> None:
        path = f"/v1/projects/{quote(project_id)}/editor-commands/jobs/{quote(command_id)}"
        self._request("GET", path, callback)

    def export_manifest(
        self,
        project_id: str,
        export_id: str,
        callback: Callable[[Optional[JSON], Optional[ClientError]], None],
    ) -> None:
        path = f"/v1/projects/{quote(project_id)}/exports/{quote(export_id)}"
        self._request("GET", path, callback)

    def variants(
        self,
        project_id: str,
        revision_id: str,
        page_id: str,
        panel_id: str,
        callback: Callable[[Optional[JSON], Optional[ClientError]], None],
    ) -> None:
        path = (
            f"/v1/projects/{quote(project_id)}/revisions/{quote(revision_id)}"
            f"/pages/{quote(page_id)}/panels/{quote(panel_id)}/variants"
        )
        self._request("GET", path, callback)

    def download(
        self,
        path: str,
        callback: Callable[[Optional[Tuple[bytes, Dict[str, str]]], Optional[ClientError]], None],
        *,
        expected_sha256: Optional[str] = None,
        timeout_ms: int = 60000,
    ) -> None:
        def done(payload: Optional[JSON], error: Optional[ClientError]) -> None:
            if error is not None or payload is None:
                callback(None, error)
                return
            data = payload.get("body", b"")  # type: ignore[assignment]
            headers = payload.get("headers", {})  # type: ignore[assignment]
            if not isinstance(data, bytes) or len(data) > MAX_ARTIFACT:
                callback(None, ClientError("artifact_too_large", "artifact is too large"))
                return
            digest = hashlib.sha256(data).hexdigest()
            if expected_sha256 is not None and digest != expected_sha256:
                callback(None, ClientError("digest_mismatch", "artifact digest does not match"))
                return
            callback((data, headers), None)  # type: ignore[arg-type]

        self._request("GET", path, done, timeout_ms=timeout_ms, binary=True)

    def stage_snapshot(
        self,
        project_id: str,
        snapshot_id: str,
        data: bytes,
        callback: Callable[[Optional[JSON], Optional[ClientError]], None],
    ) -> None:
        path = f"/v1/projects/{quote(project_id)}/editor-commands/concept-snapshots/{quote(snapshot_id)}"
        headers = self._headers()
        headers["Content-Type"] = "image/png"
        headers["X-Content-SHA256"] = hashlib.sha256(data).hexdigest()
        headers["Content-Length"] = str(len(data))
        url = self._base + path

        def done(
            ok: bool,
            status: int,
            response_headers: Dict[str, str],
            payload: bytes,
            error_code: str,
        ) -> None:
            if not ok:
                callback(None, ClientError(error_code or "network_error", "request failed"))
                return
            if status >= 400:
                callback(None, ClientError(f"http_{status}", "request was rejected"))
                return
            try:
                decoded = json.loads(payload.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                callback(None, ClientError("invalid_response", "response is not JSON"))
                return
            callback(decoded, None)

        self._transport.request("PUT", url, headers, data, done, 60000)


def _json_bytes(payload: JSON) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )


def _qt_enum(owner: object, group: str, name: str) -> object:
    """Return a Qt5/Qt6 enum member across PyQt's flattened/nested APIs."""

    nested = getattr(owner, group, None)
    if nested is not None:
        return getattr(nested, name)
    return getattr(owner, name)


class QtTransport(Transport):
    """Bounded Qt 5/6 transport; constructed only inside the Krita UI thread."""

    def __init__(self) -> None:
        try:  # Krita 6 / Qt 6
            from PyQt6.QtCore import QTimer, QUrl  # type: ignore
            from PyQt6.QtNetwork import (  # type: ignore
                QNetworkAccessManager,
                QNetworkProxy,
                QNetworkRequest,
            )

            qt6 = True
        except ImportError:
            try:  # Krita 5 / Qt 5
                from PyQt5.QtCore import QTimer, QUrl  # type: ignore[no-redef]
                from PyQt5.QtNetwork import (  # type: ignore[no-redef]
                    QNetworkAccessManager,
                    QNetworkProxy,
                    QNetworkRequest,
                )

                qt6 = False
            except ImportError:
                raise ClientError("qt_unavailable", "Qt network transport is unavailable") from None
        self._qt6 = qt6
        self._QTimer = QTimer
        self._QUrl = QUrl
        self._QNetworkRequest = QNetworkRequest
        self._manager = QNetworkAccessManager()
        self._manager.setProxy(QNetworkProxy(_qt_enum(QNetworkProxy, "ProxyType", "NoProxy")))
        self._pending: List[Any] = []

    def request(
        self,
        method: str,
        url: str,
        headers: Dict[str, str],
        body: Optional[bytes],
        callback: Callback,
        timeout_ms: int,
    ) -> None:
        if self._qt6:
            from PyQt6.QtCore import QByteArray  # type: ignore
            from PyQt6.QtNetwork import QNetworkReply, QNetworkRequest  # type: ignore
        else:
            from PyQt5.QtCore import QByteArray  # type: ignore[no-redef]
            from PyQt5.QtNetwork import QNetworkReply, QNetworkRequest  # type: ignore[no-redef]

        request = QNetworkRequest(self._QUrl(url))
        redirect = _qt_enum(QNetworkRequest, "Attribute", "RedirectPolicyAttribute")
        manual = _qt_enum(QNetworkRequest, "RedirectPolicy", "ManualRedirectPolicy")
        request.setAttribute(redirect, manual)
        try:
            request.setMaximumRedirectsAllowed(0)
        except AttributeError:
            pass
        for key, value in headers.items():
            request.setRawHeader(key.encode("latin-1"), value.encode("latin-1"))
        if method == "GET":
            reply = self._manager.get(request)
        elif method == "POST":
            reply = self._manager.post(request, QByteArray(body or b""))
        elif method == "PUT":
            reply = self._manager.put(request, QByteArray(body or b""))
        else:
            callback(False, 0, {}, b"", "invalid_method")
            return
        timer = self._QTimer()
        timer.setSingleShot(True)
        delivered = False
        chunks: List[bytes] = []
        if hasattr(reply, "setReadBufferSize"):
            reply.setReadBufferSize(64 * 1024)

        def status_code() -> int:
            return int(
                reply.attribute(_qt_enum(QNetworkRequest, "Attribute", "HttpStatusCodeAttribute"))
                or 0
            )

        def headers() -> Dict[str, str]:
            return {
                bytes(key).decode("latin-1"): bytes(value).decode("latin-1")
                for key, value in reply.rawHeaderPairs()
            }

        def deliver(ok: bool, payload: bytes, error: str) -> None:
            nonlocal delivered
            if delivered:
                return
            delivered = True
            timer.stop()
            reply.deleteLater()
            callback(ok, status_code(), headers(), payload, error)

        def exceed_limit() -> bool:
            declared = reply.rawHeader(b"Content-Length")
            try:
                declared_size = int(bytes(declared) or b"0")
            except ValueError:
                declared_size = 0
            return (
                declared_size > MAX_ARTIFACT or sum(len(chunk) for chunk in chunks) > MAX_ARTIFACT
            )

        def on_ready_read() -> None:
            if delivered:
                return
            while reply.bytesAvailable() > 0:
                chunk = bytes(reply.read(min(64 * 1024, reply.bytesAvailable())))
                if not chunk:
                    break
                chunks.append(chunk)
                if exceed_limit():
                    reply.abort()
                    deliver(False, b"", "response_too_large")
                    return

        def on_timeout() -> None:
            if delivered:
                return
            reply.abort()
            deliver(False, b"", "timeout")

        timer.timeout.connect(on_timeout)

        def on_finished() -> None:
            if delivered:
                return
            on_ready_read()
            if delivered:
                return
            payload = b"".join(chunks)
            if len(payload) > MAX_ARTIFACT:
                deliver(False, b"", "response_too_large")
                return
            declared = reply.rawHeader(b"Content-Length")
            if declared:
                try:
                    declared_size = int(bytes(declared))
                except ValueError:
                    declared_size = -1
                if declared_size >= 0 and declared_size != len(payload):
                    deliver(False, b"", "length_mismatch")
                    return
            error = reply.error()
            ok = error == _qt_enum(QNetworkReply, "NetworkError", "NoError")
            deliver(ok, payload, "" if ok else "network_error")

        reply.readyRead.connect(on_ready_read)
        reply.finished.connect(on_finished)
        timer.start(timeout_ms)


__all__ = [
    "ApiClient",
    "Callback",
    "ClientError",
    "JSON",
    "QtTransport",
    "Transport",
    "TransportResponse",
]
