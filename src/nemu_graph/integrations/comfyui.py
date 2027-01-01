"""Optional loopback ComfyUI render job backend.

The adapter performs only supported HTTP/WebSocket operations, never retries an
ambiguous ``POST /prompt`` and keeps every payload bounded and in memory.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import struct
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from nemu_graph.domain.render_drafts import PreparedRenderInputV1, RenderReferenceV1
from nemu_graph.domain.render_recipes import RenderRecipeV1, materialize_graph
from nemu_graph.errors import (
    RenderCancelUnsupportedError,
    RenderFailedError,
    RenderUnavailableError,
)
from nemu_graph.services.ports import (
    RenderObservation,
    RenderOutputRef,
    RenderPreflight,
    RenderSubmission,
)

_LOGGER = logging.getLogger("nemu_graph.integrations.comfyui")

SUPPORTED_COMFYUI_VERSION = "0.47.0"


@dataclass(frozen=True, slots=True)
class ComfyUICapabilities:
    """Explicit, version-keyed capabilities used by the adapter.

    Only versions that have been audited for the stock baseline recipe are
    listed. A version outside this table fails closed in preflight. The
    cancellation flag records a real wire difference: 0.47.0 exposes the
    targeted ``POST /api/jobs/<prompt_id>/cancel`` route, while 0.15.0 only
    exposes queue deletion and a prompt-targeted interrupt endpoint.
    """

    version: str
    targeted_cancel: bool


_COMFYUI_CAPABILITIES: Mapping[str, ComfyUICapabilities] = MappingProxyType(
    {
        "0.15.0": ComfyUICapabilities(version="0.15.0", targeted_cancel=False),
        "0.47.0": ComfyUICapabilities(version="0.47.0", targeted_cancel=True),
    }
)
SUPPORTED_COMFYUI_VERSIONS = tuple(_COMFYUI_CAPABILITIES)
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_PNG_BYTES = 32 * 1024 * 1024
MAX_WS_FRAME_BYTES = 256 * 1024
_READ_ATTEMPTS = 3
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_REMOTE_PREFIXES = ("api", "comfy_api", "remote")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def png_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 33 or not data.startswith(_PNG_SIGNATURE):
        raise RenderUnavailableError()
    return struct.unpack(">II", data[16:24])


def _bound_denoise(prepared: PreparedRenderInputV1, recipe: RenderRecipeV1) -> float | None:
    """A denoise binding and a prepared value must agree exactly."""

    bound = "denoise" in recipe.bindings
    value = prepared.parameters.denoise_permille
    if bound and value is None:
        raise RenderUnavailableError()
    if not bound and value is not None:
        raise RenderUnavailableError()
    return None if value is None else value / 1000.0


def canonical_workflow(graph: Mapping[str, object]) -> bytes:
    text = json.dumps(
        graph,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return (text + "\n").encode("utf-8")


def endpoint_digest(base_url: str) -> str:
    return _sha256(base_url.encode("utf-8"))


def comfyui_capabilities(version: str) -> ComfyUICapabilities:
    """Return the audited capability profile for one exact server version."""

    capabilities = _COMFYUI_CAPABILITIES.get(version)
    if capabilities is None:
        raise RenderUnavailableError()
    return capabilities


def _validated_base_url(value: str) -> str:
    """Revalidate the loopback HTTP authority at the adapter boundary."""

    parts = urlsplit(value)
    if (
        parts.scheme != "http"
        or parts.username
        or parts.password
        or parts.hostname not in {"127.0.0.1", "::1", "localhost"}
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise RenderUnavailableError()
    try:
        port = parts.port
    except ValueError:
        raise RenderUnavailableError() from None
    if port is None or not 1 <= port <= 65535:
        raise RenderUnavailableError()
    host = f"[{parts.hostname}]" if ":" in (parts.hostname or "") else parts.hostname
    return f"http://{host}:{port}"


class ComfyUIRenderBackend:
    def __init__(
        self,
        base_url: str,
        *,
        client: httpx.AsyncClient,
        read_reference: Callable[[RenderReferenceV1], bytes],
        ws_connector: Callable[[str], Awaitable[Any]] | None = None,
        connect_timeout: float = 3.0,
        request_timeout: float = 15.0,
        poll_interval: float = 1.0,
        total_wait: float = 120.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._base_url = _validated_base_url(base_url)
        self._client = client
        self._read_reference = read_reference
        self._ws_connector = ws_connector
        self._connect_timeout = connect_timeout
        self._request_timeout = request_timeout
        self._poll_interval = poll_interval
        self._total_wait = total_wait
        self._clock = clock
        self._sleep = sleep
        self._drafts: dict[str, str] = {}
        self._progress: dict[str, int] = {}
        self._capabilities: ComfyUICapabilities | None = None

    @property
    def endpoint_digest(self) -> str:
        return endpoint_digest(self._base_url)

    async def preflight(
        self,
        prepared: PreparedRenderInputV1,
        recipe: RenderRecipeV1,
        prompt_id: UUID,
    ) -> RenderPreflight:
        await self._server_capabilities()
        metadata: dict[str, dict[str, object]] = {}
        for class_type in sorted({str(node["class_type"]) for node in recipe.graph.values()}):
            info = await self._object_info(class_type)
            if info is None:
                raise RenderUnavailableError()
            if info.get("api_node") is True:
                raise RenderUnavailableError()
            metadata[class_type] = info
        if await self._remote_node_present(recipe):
            raise RenderUnavailableError()
        self._validate_slots(recipe, metadata)
        checkpoint = prepared.parameters.model
        choices = self._choices(metadata["CheckpointLoaderSimple"], "ckpt_name")
        if choices is not None and checkpoint not in choices:
            raise RenderUnavailableError()
        denoise = _bound_denoise(prepared, recipe)
        reference_names = await self._upload_references(prepared, recipe, prompt_id)
        graph = materialize_graph(
            recipe,
            checkpoint=checkpoint,
            positive=prepared.positive,
            negative=prepared.negative,
            seed=prepared.parameters.seed,
            width=prepared.parameters.width,
            height=prepared.parameters.height,
            output_prefix=f"nemu/{prompt_id}",
            reference_names=reference_names,
            denoise=denoise,
        )
        payload = canonical_workflow(graph)
        return RenderPreflight(
            bound_workflow=graph,
            workflow_sha256=_sha256(payload),
            endpoint_digest=self.endpoint_digest,
        )

    async def submit(
        self, preflight: RenderPreflight, prompt_id: UUID, draft_id: UUID
    ) -> RenderSubmission:
        self._drafts[str(prompt_id)] = str(draft_id)
        body = {
            "prompt": preflight.bound_workflow,
            "prompt_id": str(prompt_id),
            "client_id": str(draft_id),
        }
        try:
            response = await self._client.post(
                f"{self._base_url}/prompt",
                json=body,
                timeout=httpx.Timeout(self._request_timeout, connect=self._connect_timeout),
            )
        except (httpx.TransportError, httpx.TimeoutException):
            return RenderSubmission(accepted=False, uncertain=True)
        if response.status_code == 400:
            return RenderSubmission(accepted=False)
        if response.status_code >= 500:
            return RenderSubmission(accepted=False, uncertain=True)
        try:
            data = await _read_json(response, MAX_JSON_BYTES)
        except (ValueError, httpx.HTTPError):
            return RenderSubmission(accepted=False, uncertain=True)
        if not isinstance(data, dict) or data.get("prompt_id") != str(prompt_id):
            return RenderSubmission(accepted=False, uncertain=True)
        if data.get("node_errors"):
            return RenderSubmission(accepted=False)
        return RenderSubmission(accepted=True)

    async def observe(self, prompt_id: UUID) -> RenderObservation:
        history = await self._history(str(prompt_id))
        if history is not None:
            return history
        queue = await self._queue(str(prompt_id))
        if queue is not None:
            return queue
        if self._ws_connector is not None:
            event = await self._wait_for_event(str(prompt_id))
            if event is not None:
                history = await self._history(str(prompt_id))
                if history is not None:
                    return history
                queue = await self._queue(str(prompt_id))
                if queue is not None:
                    return queue
        return RenderObservation(state="unknown")

    async def fetch_output(self, prompt_id: UUID, output: RenderOutputRef) -> bytes:
        if not _output_is_ours(str(prompt_id), output):
            raise RenderFailedError()
        try:
            response = await self._client.get(
                f"{self._base_url}/view",
                params={
                    "filename": output.filename,
                    "subfolder": output.subfolder,
                    "type": output.type,
                },
                timeout=httpx.Timeout(self._request_timeout, connect=self._connect_timeout),
            )
        except (httpx.TransportError, httpx.TimeoutException):
            raise RenderFailedError() from None
        if response.status_code != 200:
            raise RenderFailedError()
        content_type = response.headers.get("content-type", "")
        if not content_type.startswith("image/png"):
            raise RenderFailedError()
        data = await _read_bytes(response, MAX_PNG_BYTES)
        if not data.startswith(_PNG_SIGNATURE):
            raise RenderFailedError()
        return data

    async def cancel(self, prompt_id: UUID) -> bool:
        capabilities = await self._server_capabilities()
        if not capabilities.targeted_cancel:
            raise RenderCancelUnsupportedError()
        try:
            response = await self._client.post(
                f"{self._base_url}/api/jobs/{prompt_id}/cancel",
                timeout=httpx.Timeout(self._request_timeout, connect=self._connect_timeout),
            )
        except (httpx.TransportError, httpx.TimeoutException):
            return False
        if response.status_code in (404, 405):
            raise RenderCancelUnsupportedError()
        if response.status_code != 200:
            return False
        try:
            payload = await _read_json(response, MAX_JSON_BYTES)
        except (ValueError, httpx.HTTPError):
            return False
        return payload.get("cancelled") is True

    async def _server_version(self) -> str:
        data = await self._get_json("/system_stats")
        system = data.get("system") if isinstance(data, dict) else None
        if not isinstance(system, dict) or not isinstance(system.get("comfyui_version"), str):
            raise RenderUnavailableError()
        return str(system["comfyui_version"])

    async def _server_capabilities(self) -> ComfyUICapabilities:
        if self._capabilities is None:
            self._capabilities = comfyui_capabilities(await self._server_version())
        return self._capabilities

    async def _object_info(self, class_type: str) -> dict[str, object] | None:
        data = await self._get_json(f"/object_info/{class_type}")
        node = data.get(class_type) if isinstance(data, dict) else None
        return node if isinstance(node, dict) else None

    async def _remote_node_present(self, recipe: RenderRecipeV1) -> bool:
        for node in recipe.graph.values():
            class_type = str(node["class_type"])
            if class_type.lower().startswith(_REMOTE_PREFIXES):
                return True
        return False

    def _validate_slots(
        self, recipe: RenderRecipeV1, metadata: Mapping[str, Mapping[str, object]]
    ) -> None:
        for binding in recipe.bindings.values():
            info = metadata[self._class(recipe, binding.node_id)]
            if binding.input_name not in _declared_inputs(info):
                raise RenderUnavailableError()
        for reference in recipe.references:
            info = metadata[self._class(recipe, reference.node_id)]
            if reference.input_name not in _declared_inputs(info):
                raise RenderUnavailableError()

    def _class(self, recipe: RenderRecipeV1, node_id: str) -> str:
        return str(recipe.graph[node_id]["class_type"])

    def _choices(self, info: Mapping[str, object], input_name: str) -> list[str] | None:
        declared = _declared_inputs(info)
        value = declared.get(input_name)
        if not isinstance(value, (list, tuple)) or not value:
            return None
        first = value[0]
        if isinstance(first, (list, tuple)):
            return [str(item) for item in first]
        return None

    async def _upload_references(
        self,
        prepared: PreparedRenderInputV1,
        recipe: RenderRecipeV1,
        prompt_id: UUID,
    ) -> dict[str, str]:
        names: dict[str, str] = {}
        subfolder = f"nemu-references/{prompt_id}"
        for reference in _bound_references(prepared, recipe):
            data = self._read_reference(reference)
            if _sha256(data) != reference.sha256 or not data.startswith(_PNG_SIGNATURE):
                raise RenderUnavailableError()
            if reference.role == "composition_guide":
                if png_dimensions(data) != (
                    prepared.parameters.width,
                    prepared.parameters.height,
                ):
                    raise RenderUnavailableError()
            filename = f"{reference.sha256}.png"
            uploaded = await self._upload(data, filename, subfolder)
            names[f"role:{reference.role}"] = uploaded
            names[f"{reference.asset.id}@{reference.asset.version}"] = uploaded
            names[str(reference.asset.id)] = uploaded
        return names

    async def _upload(self, data: bytes, filename: str, subfolder: str) -> str:
        existing = await self._probe(filename, subfolder)
        if existing is not None:
            if existing != data:
                raise RenderUnavailableError()
            return f"{subfolder}/{filename}"
        try:
            response = await self._client.post(
                f"{self._base_url}/upload/image",
                data={"type": "input", "overwrite": "false", "subfolder": subfolder},
                files={"image": (filename, data, "image/png")},
                timeout=httpx.Timeout(self._request_timeout, connect=self._connect_timeout),
            )
        except (httpx.TransportError, httpx.TimeoutException):
            response = None
        if response is not None and response.status_code == 200:
            try:
                payload = await _read_json(response, MAX_JSON_BYTES)
            except (ValueError, httpx.HTTPError):
                payload = None
            if isinstance(payload, dict):
                if (
                    payload.get("name") != filename
                    or payload.get("subfolder") != subfolder
                    or payload.get("type") != "input"
                ):
                    raise RenderUnavailableError()
                probed = await self._probe(filename, subfolder)
                if probed != data:
                    raise RenderUnavailableError()
                return f"{subfolder}/{filename}"
        probed = await self._probe(filename, subfolder)
        if probed is None:
            raise RenderUnavailableError()
        if probed != data:
            raise RenderUnavailableError()
        return f"{subfolder}/{filename}"

    async def _probe(self, filename: str, subfolder: str) -> bytes | None:
        try:
            response = await self._client.get(
                f"{self._base_url}/view",
                params={"filename": filename, "subfolder": subfolder, "type": "input"},
                timeout=httpx.Timeout(self._request_timeout, connect=self._connect_timeout),
            )
        except (httpx.TransportError, httpx.TimeoutException):
            return None
        if response.status_code != 200:
            return None
        try:
            return await _read_bytes(response, MAX_PNG_BYTES)
        except ValueError:
            return None

    async def _history(self, prompt_id: str) -> RenderObservation | None:
        try:
            data = await self._get_json(f"/history/{prompt_id}")
        except RenderUnavailableError:
            return None
        entry = data.get(prompt_id) if isinstance(data, dict) else None
        if not isinstance(entry, dict):
            return None
        status = entry.get("status")
        if isinstance(status, dict):
            status_str = status.get("status_str")
            if status_str == "error":
                return RenderObservation(state="failed")
            if status.get("completed") is False:
                return RenderObservation(state="running")
        outputs = entry.get("outputs")
        output = _select_output(outputs, prompt_id)
        if output is not None:
            return RenderObservation(state="output_ready", output=output)
        if isinstance(status, dict) and status.get("completed") is True:
            return RenderObservation(state="failed")
        return RenderObservation(state="running")

    async def _queue(self, prompt_id: str) -> RenderObservation | None:
        try:
            data = await self._get_json("/queue")
        except RenderUnavailableError:
            return None
        if not isinstance(data, dict):
            return None
        for key, state in (("queue_running", "running"), ("queue_pending", "queued")):
            rows = data.get(key)
            if not isinstance(rows, list):
                continue
            if any(_queue_id(row) == prompt_id for row in rows):
                return RenderObservation(state=state)
        return None

    async def _wait_for_event(self, prompt_id: str) -> dict[str, object] | None:
        assert self._ws_connector is not None
        draft = self._drafts.get(prompt_id, prompt_id)
        deadline = self._clock() + min(self._poll_interval * 2, self._total_wait)
        try:
            connection = await self._ws_connector(f"{self._base_url}/ws?clientId={draft}")
        except Exception:
            return None
        try:
            while self._clock() < deadline:
                remaining = max(0.0, deadline - self._clock())
                try:
                    frame = await asyncio.wait_for(connection.recv(), timeout=remaining)
                except TimeoutError:
                    return None
                except Exception:
                    _LOGGER.warning(
                        "render progress fallback",
                        extra={"event": "render_progress_fallback"},
                    )
                    return None
                if isinstance(frame, bytes):
                    if len(frame) > MAX_WS_FRAME_BYTES:
                        return None
                    continue
                try:
                    payload = json.loads(frame)
                except (TypeError, ValueError):
                    continue
                if not isinstance(payload, dict) or len(frame.encode("utf-8")) > MAX_WS_FRAME_BYTES:
                    continue
                data = payload.get("data")
                if not isinstance(data, dict) or data.get("prompt_id") != prompt_id:
                    continue
                kind = payload.get("type")
                if kind == "progress":
                    value = data.get("value")
                    if type(value) is int and 0 <= value <= 100:
                        self._progress[prompt_id] = value
                    continue
                if kind in {"executing", "executed", "status"}:
                    return payload
        finally:
            close = getattr(connection, "close", None)
            if close is not None:
                try:
                    result = close()
                    if asyncio.iscoroutine(result):
                        await result
                except Exception:
                    pass
        return None

    async def _get_json(self, path: str) -> dict[str, object]:
        last: Exception | None = None
        for attempt in range(_READ_ATTEMPTS):
            try:
                response = await self._client.get(
                    f"{self._base_url}{path}",
                    timeout=httpx.Timeout(self._request_timeout, connect=self._connect_timeout),
                )
            except (httpx.TransportError, httpx.TimeoutException) as error:
                last = error
            else:
                if response.status_code == 200:
                    try:
                        return await _read_json(response, MAX_JSON_BYTES)
                    except (ValueError, httpx.HTTPError) as error:
                        last = error
                elif response.status_code >= 500:
                    last = RenderUnavailableError()
                else:
                    raise RenderUnavailableError()
            if attempt + 1 < _READ_ATTEMPTS:
                await self._sleep(min(0.25 * (attempt + 1), self._poll_interval))
        raise RenderUnavailableError() from last


def _bound_references(
    prepared: PreparedRenderInputV1, recipe: RenderRecipeV1
) -> list[RenderReferenceV1]:
    bound: list[RenderReferenceV1] = []
    seen: set[tuple[str, str, int]] = set()
    for binding in recipe.references:
        if binding.role is not None:
            matches = [
                reference for reference in prepared.references if reference.role == binding.role
            ]
        else:
            assert binding.asset_id is not None
            matches = [
                reference
                for reference in prepared.references
                if str(reference.asset.id) == binding.asset_id
                and (
                    binding.asset_version is None
                    or reference.asset.version == binding.asset_version
                )
            ]
        if len(matches) != 1:
            raise RenderUnavailableError()
        reference = matches[0]
        key = (reference.role, str(reference.asset.id), reference.asset.version)
        if key in seen:
            continue
        seen.add(key)
        bound.append(reference)
    return bound


def _declared_inputs(info: Mapping[str, object]) -> dict[str, object]:
    declared: dict[str, object] = {}
    block = info.get("input")
    if isinstance(block, dict):
        for key in ("required", "optional"):
            entry = block.get(key)
            if isinstance(entry, dict):
                declared.update(entry)
    return declared


def _queue_id(row: object) -> str | None:
    if isinstance(row, (list, tuple)) and len(row) >= 2:
        return str(row[1])
    if isinstance(row, dict):
        value = row.get("prompt_id")
        return None if value is None else str(value)
    return None


def _output_is_ours(prompt_id: str, output: RenderOutputRef) -> bool:
    """Accept only one exact output filename bound to this prompt prefix."""

    if output.type != "output":
        return False
    filename = output.filename
    subfolder = output.subfolder
    if not filename or filename.startswith("/") or ".." in filename.split("/"):
        return False
    if subfolder not in ("", "nemu"):
        return False
    if subfolder == "" and filename.startswith("nemu/"):
        stem = filename[len("nemu/") :]
    elif "/" not in filename:
        stem = filename
    else:
        return False
    return stem == f"{prompt_id}.png" or stem.startswith(f"{prompt_id}_")


def _select_output(outputs: object, prompt_id: str) -> RenderOutputRef | None:
    if not isinstance(outputs, dict):
        return None
    matches: list[RenderOutputRef] = []
    for node in outputs.values():
        if not isinstance(node, dict):
            continue
        images = node.get("images")
        if not isinstance(images, list):
            continue
        for image in images:
            if not isinstance(image, dict):
                continue
            filename = image.get("filename")
            subfolder = image.get("subfolder", "")
            type_value = image.get("type")
            if (
                not isinstance(filename, str)
                or not isinstance(subfolder, str)
                or not isinstance(type_value, str)
            ):
                continue
            candidate = RenderOutputRef(
                filename=filename,
                subfolder=subfolder,
                type=type_value,
            )
            if _output_is_ours(prompt_id, candidate):
                matches.append(candidate)
    return matches[0] if len(matches) == 1 else None


async def _read_json(response: httpx.Response, limit: int) -> dict[str, object]:
    data = await _read_bytes(response, limit)
    try:
        payload = json.loads(data)
    except (UnicodeDecodeError, ValueError):
        raise ValueError("response is not JSON") from None
    if not isinstance(payload, dict):
        raise ValueError("response is not a JSON object")
    return payload


async def _read_bytes(response: httpx.Response, limit: int) -> bytes:
    encoding = response.headers.get("content-encoding")
    if encoding not in (None, "", "identity"):
        raise ValueError("compressed response is unsupported")
    parts: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > limit:
            raise ValueError("response exceeds its bound")
        parts.append(chunk)
    return b"".join(parts)


__all__ = [
    "ComfyUICapabilities",
    "ComfyUIRenderBackend",
    "SUPPORTED_COMFYUI_VERSION",
    "SUPPORTED_COMFYUI_VERSIONS",
    "canonical_workflow",
    "comfyui_capabilities",
    "endpoint_digest",
    "png_dimensions",
]
