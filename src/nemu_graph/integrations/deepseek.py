"""DeepSeek HTTP adapter for the provider-neutral LLM ports.

The plain-text operation is unchanged. The structured operation performs exactly
one attempt, reads a bounded response incrementally, and never retries or
invents usage counts.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Callable, Iterator, Mapping
from email.utils import parsedate_to_datetime
from typing import Any, cast

import httpx
from pydantic import SecretStr

from nemu_graph.domain.execution import ExecutionControl
from nemu_graph.errors import (
    NemuError,
    ProviderAmbiguousError,
    ProviderAuthError,
    ProviderCancelledError,
    ProviderDeadlineError,
    ProviderRateLimitedError,
    ProviderRejectedError,
    ProviderResponseError,
    ProviderUnavailableError,
)
from nemu_graph.generation.models import (
    MAX_PROMPT_BYTES,
    MAX_RESPONSE_BYTES,
    FinishReason,
    LLMRequest,
    LLMResult,
    StructuredLLMRequest,
    StructuredLLMResult,
    ThinkingMode,
    TokenUsage,
)

_LOGGER = logging.getLogger("nemu_graph.integrations.deepseek")
_PHASE_TIMEOUT_SECONDS = 30.0
_CANCEL_POLL_SECONDS = 0.05
_ALLOWED_CONTENT_ENCODING = ("", "identity")
_TRANSPORT_LOGGERS = ("httpx", "httpcore")


@contextlib.contextmanager
def _isolated_transport_logging() -> Iterator[None]:
    """Suppress inherited HTTPX/HTTP Core request logging for one call.

    Their request logs include the endpoint URL and can be enabled by the host
    application or an inherited configuration. NemuGraph owns only its own
    logger, so isolation is scoped to the structured call and restored exactly.
    """

    saved: list[tuple[logging.Logger, int, bool]] = []
    for name in _TRANSPORT_LOGGERS:
        logger = logging.getLogger(name)
        saved.append((logger, logger.level, logger.disabled))
        logger.setLevel(max(logging.CRITICAL, logger.level))
        logger.disabled = True
    try:
        yield None
    finally:
        for logger, level, disabled in saved:
            logger.setLevel(level)
            logger.disabled = disabled


class DeepSeekProvider:
    """A single-attempt, bearer-authenticated DeepSeek chat adapter."""

    def __init__(
        self,
        client: httpx.Client,
        base_url: str,
        model: str,
        api_key: SecretStr,
        *,
        thinking_mode: ThinkingMode = "disabled",
        async_client: httpx.AsyncClient | None = None,
        async_client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._api_key = api_key
        self._thinking_mode = thinking_mode
        self._async_client = async_client
        self._async_client_factory = async_client_factory

    def generate(self, request: LLMRequest) -> LLMResult:
        url = f"{self._base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self._api_key.get_secret_value()}"}
        payload = {
            "model": self._model,
            "messages": [{"role": "user", "content": request.prompt}],
            "stream": False,
        }
        started = time.monotonic()
        _LOGGER.debug(
            "provider request",
            extra={
                "event": "provider_request",
                "backend": "deepseek",
                "operation": "generate",
            },
        )

        try:
            response = self._client.post(
                url,
                json=payload,
                headers=headers,
                auth=None,  # type: ignore[arg-type]  # explicitly disable client auth
                follow_redirects=False,
                timeout=httpx.Timeout(_PHASE_TIMEOUT_SECONDS),
            )
        except httpx.RequestError:
            self._failed(ProviderUnavailableError, started)
            raise ProviderUnavailableError("provider unavailable") from None

        status = response.status_code
        if status == 429 or status >= 500:
            self._failed(ProviderUnavailableError, started)
            raise ProviderUnavailableError("provider unavailable")
        if not 200 <= status < 300:
            self._failed(ProviderResponseError, started)
            raise ProviderResponseError("provider returned an error response")

        result = self._extract_content(response)
        _LOGGER.debug(
            "provider response",
            extra={
                "event": "provider_response",
                "backend": "deepseek",
                "operation": "generate",
                "duration_ms": _elapsed_ms(started),
            },
        )
        return result

    def generate_structured(
        self,
        request: StructuredLLMRequest,
        execution: ExecutionControl,
    ) -> StructuredLLMResult:
        """Perform one bounded JSON-object attempt without transport retries.

        The request runs on a scoped event loop so a cancellation token or an
        expired deadline can cancel in-flight transport I/O. The synchronous
        bridge waits for request and client cleanup before returning.
        """

        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key.get_secret_value()}",
            "Accept-Encoding": "identity",
        }
        payload: dict[str, object] = {
            **request.options,
            "model": request.model,
            "messages": [
                {"role": message.role, "content": message.content} for message in request.messages
            ],
            "stream": False,
            "response_format": {"type": request.structured_mode},
            "max_tokens": request.max_output_tokens,
            # deepseek-flash defaults to thinking mode, and reasoning tokens are
            # charged against max_tokens. Structured JSON must use the configured
            # mode so reasoning cannot consume the entire output budget.
            "thinking": {"type": self._thinking_mode},
        }
        body = _encode_body(payload)
        if len(body) > MAX_PROMPT_BYTES:
            raise ProviderResponseError("provider request is too large")
        if execution.cancelled():
            raise ProviderCancelledError(possibly_sent=False)

        timeout_seconds = _remaining_timeout(execution)
        started = time.monotonic()
        _LOGGER.debug(
            "provider structured request",
            extra={
                "event": "provider_request",
                "backend": "deepseek",
                "operation": "generate_structured",
            },
        )
        try:
            with _isolated_transport_logging():
                result = asyncio.run(
                    self._attempt_once(
                        url,
                        headers,
                        body,
                        timeout_seconds,
                        execution,
                    )
                )
        except NemuError as error:
            self._failed(type(error), started, "generate_structured")
            raise
        except httpx.ConnectError:
            self._failed(ProviderUnavailableError, started, "generate_structured")
            raise ProviderUnavailableError("provider unavailable") from None
        except httpx.ConnectTimeout:
            self._failed(ProviderUnavailableError, started, "generate_structured")
            raise ProviderUnavailableError("provider unavailable") from None
        except httpx.TimeoutException:
            if execution.cancelled():
                raise ProviderCancelledError(possibly_sent=True) from None
            self._failed(ProviderAmbiguousError, started, "generate_structured")
            raise ProviderAmbiguousError("provider outcome is ambiguous") from None
        except httpx.RequestError:
            if execution.cancelled():
                raise ProviderCancelledError(possibly_sent=True) from None
            self._failed(ProviderAmbiguousError, started, "generate_structured")
            raise ProviderAmbiguousError("provider outcome is ambiguous") from None

        if execution.cancelled():
            raise ProviderCancelledError(possibly_sent=True)
        if execution.expired(time.monotonic()):
            self._failed(ProviderAmbiguousError, started, "generate_structured")
            raise ProviderAmbiguousError("provider outcome is ambiguous")

        _LOGGER.debug(
            "provider structured response",
            extra={
                "event": "provider_response",
                "backend": "deepseek",
                "operation": "generate_structured",
                "duration_ms": _elapsed_ms(started),
            },
        )
        return StructuredLLMResult(
            text=result.text,
            finish_reason=result.finish_reason,
            usage=result.usage,
            latency_ms=_elapsed_ms(started),
        )

    async def _attempt_once(
        self,
        url: str,
        headers: dict[str, str],
        body: bytes,
        timeout_seconds: float,
        execution: ExecutionControl,
    ) -> StructuredLLMResult:
        client, owned = self._open_async_client()
        request_task = asyncio.ensure_future(
            self._stream_once(client, url, headers, body, timeout_seconds, execution)
        )
        watcher = asyncio.ensure_future(_watch_execution(execution, request_task))
        try:
            return await request_task
        except asyncio.CancelledError:
            if execution.cancelled():
                raise ProviderCancelledError(possibly_sent=True) from None
            if execution.expired(time.monotonic()):
                raise ProviderAmbiguousError("provider outcome is ambiguous") from None
            raise
        finally:
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watcher
            if owned:
                await client.aclose()

    def _open_async_client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._async_client is not None:
            return self._async_client, False
        if self._async_client_factory is not None:
            return self._async_client_factory(), True
        return httpx.AsyncClient(trust_env=False, follow_redirects=False), True

    async def _stream_once(
        self,
        client: httpx.AsyncClient,
        url: str,
        headers: dict[str, str],
        body: bytes,
        timeout_seconds: float,
        execution: ExecutionControl,
    ) -> StructuredLLMResult:
        async with client.stream(
            "POST",
            url,
            content=body,
            headers={**headers, "Content-Type": "application/json"},
            auth=None,
            follow_redirects=False,
            timeout=httpx.Timeout(timeout_seconds),
        ) as response:
            status = response.status_code
            if status in (401, 403):
                raise ProviderAuthError("provider rejected the credentials")
            if status >= 500:
                raise ProviderAmbiguousError("provider outcome is ambiguous")
            if status != 429 and not 200 <= status < 300:
                raise ProviderRejectedError("provider rejected the request")
            encoding = response.headers.get("content-encoding", "").lower()
            if encoding not in _ALLOWED_CONTENT_ENCODING:
                if status == 429:
                    raise ProviderAmbiguousError("provider outcome is ambiguous")
                raise ProviderResponseError("provider response encoding is unsupported")

            buffer = bytearray()
            async for chunk in response.aiter_bytes():
                if execution.cancelled():
                    raise ProviderCancelledError(possibly_sent=True)
                if execution.expired(time.monotonic()):
                    raise ProviderAmbiguousError("provider outcome is ambiguous")
                if len(buffer) + len(chunk) > MAX_RESPONSE_BYTES:
                    if status == 429:
                        raise ProviderAmbiguousError("provider outcome is ambiguous")
                    raise ProviderResponseError("provider response is too large")
                buffer.extend(chunk)
            if status == 429:
                try:
                    buffer.decode("utf-8")
                except UnicodeDecodeError:
                    raise ProviderAmbiguousError("provider outcome is ambiguous") from None
                raise ProviderRateLimitedError(_retry_after(response.headers))
        return _decode_response(bytes(buffer))

    def _extract_content(self, response: httpx.Response) -> LLMResult:
        try:
            body: Any = response.json()
        except ValueError:
            self._failed(ProviderResponseError, None)
            raise ProviderResponseError("provider response was not JSON") from None

        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            self._failed(ProviderResponseError, None)
            raise ProviderResponseError("provider response was malformed") from None
        if not isinstance(content, str) or not content.strip():
            self._failed(ProviderResponseError, None)
            raise ProviderResponseError("provider response was blank")
        return LLMResult(text=content)

    def _failed(
        self,
        error_type: type[Exception],
        started: float | None,
        operation: str = "generate",
    ) -> None:
        context: dict[str, object] = {
            "event": "provider_failed",
            "backend": "deepseek",
            "operation": operation,
            "error_code": _error_code(error_type),
        }
        if started is not None:
            context["duration_ms"] = _elapsed_ms(started)
        _LOGGER.warning("provider failed", extra=context)


def _error_code(error_type: type[Exception]) -> str:
    return {
        ProviderUnavailableError: "provider_unavailable",
        ProviderRateLimitedError: "provider_rate_limited",
        ProviderAuthError: "provider_auth",
        ProviderRejectedError: "provider_rejected",
        ProviderDeadlineError: "provider_deadline",
        ProviderCancelledError: "provider_cancelled",
        ProviderAmbiguousError: "provider_ambiguous",
    }.get(cast(type[Any], error_type), "provider_response")


def _encode_body(payload: dict[str, object]) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _remaining_timeout(execution: ExecutionControl) -> float:
    remaining = execution.remaining(time.monotonic())
    if remaining is None:
        return _PHASE_TIMEOUT_SECONDS
    if remaining <= 0:
        raise ProviderDeadlineError("provider deadline elapsed")
    return min(remaining, _PHASE_TIMEOUT_SECONDS)


def _retry_after(headers: Mapping[str, str]) -> float | None:
    value = headers.get("retry-after")
    if value is None:
        return None
    value = value.strip()
    if value.isascii() and value.isdecimal():
        # Values larger than this already exceed every supported stage deadline.
        return float(min(int(value.lstrip("0")[:10] or "0"), 1_000_000_000))
    try:
        deadline = parsedate_to_datetime(value)
        if deadline.tzinfo is not None:
            return max(0.0, deadline.timestamp() - time.time())
    except (ValueError, OverflowError, OSError):
        return None
    return None


async def _watch_execution(
    execution: ExecutionControl,
    task: asyncio.Future[StructuredLLMResult],
) -> None:
    """Cancel in-flight I/O when the token is set or the deadline expires."""

    while True:
        if execution.cancelled() or execution.expired(time.monotonic()):
            task.cancel()
            return
        await asyncio.sleep(_CANCEL_POLL_SECONDS)


def _decode_response(raw: bytes) -> StructuredLLMResult:
    try:
        body: Any = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ProviderResponseError("provider response was not JSON") from None
    if not isinstance(body, dict):
        raise ProviderResponseError("provider response was malformed")
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ProviderResponseError("provider response was malformed")
    choice = choices[0]
    if not isinstance(choice, dict):
        raise ProviderResponseError("provider response was malformed")
    message = choice.get("message")
    if not isinstance(message, dict):
        raise ProviderResponseError("provider response was malformed")
    content = message.get("content")
    finish_reason = _finish_reason(choice.get("finish_reason"))
    if content is None and finish_reason in {"length", "content_filter", "tool_calls"}:
        content = ""
    elif not isinstance(content, str):
        raise ProviderResponseError("provider response was malformed")
    return StructuredLLMResult(
        text=content,
        finish_reason=finish_reason,
        usage=_usage(body.get("usage")),
    )


def _finish_reason(value: object) -> FinishReason:
    if value == "stop":
        return "stop"
    if value == "length":
        return "length"
    if value == "content_filter":
        return "content_filter"
    if value == "tool_calls":
        return "tool_calls"
    return "unknown"


def _usage(value: object) -> TokenUsage:
    if not isinstance(value, dict):
        return TokenUsage()
    return TokenUsage(
        input_tokens=_count(value.get("prompt_tokens")),
        output_tokens=_count(value.get("completion_tokens")),
        total_tokens=_count(value.get("total_tokens")),
    )


def _count(value: object) -> int | None:
    if type(value) is int and 0 <= value <= 2**63 - 1:
        return value
    return None


def _elapsed_ms(started: float) -> int:
    return int(round((time.monotonic() - started) * 1000))
