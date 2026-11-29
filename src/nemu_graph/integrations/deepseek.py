"""DeepSeek HTTP adapter for the provider-neutral LLM port."""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx
from pydantic import SecretStr

from nemu_graph.errors import ProviderResponseError, ProviderUnavailableError
from nemu_graph.generation.models import LLMRequest, LLMResult

_LOGGER = logging.getLogger("nemu_graph.integrations.deepseek")
_PHASE_TIMEOUT_SECONDS = 30.0


class DeepSeekProvider:
    """A single-attempt, bearer-authenticated DeepSeek chat adapter."""

    def __init__(
        self,
        client: httpx.Client,
        base_url: str,
        model: str,
        api_key: SecretStr,
    ) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._api_key = api_key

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

    def _failed(self, error_type: type[Exception], started: float | None) -> None:
        context: dict[str, object] = {
            "event": "provider_failed",
            "backend": "deepseek",
            "operation": "generate",
            "error_code": (
                "provider_unavailable"
                if error_type is ProviderUnavailableError
                else "provider_response"
            ),
        }
        if started is not None:
            context["duration_ms"] = _elapsed_ms(started)
        _LOGGER.warning("provider failed", extra=context)


def _elapsed_ms(started: float) -> int:
    return int(round((time.monotonic() - started) * 1000))
