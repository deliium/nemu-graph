"""Provider substitution, HTTP contract, and offline adapter tests."""

from __future__ import annotations

import io
import json
import threading
import time
from collections.abc import Callable

import httpx
import pytest
from pydantic import SecretStr

from nemu_graph.errors import (
    ProviderAmbiguousError,
    ProviderAuthError,
    ProviderCancelledError,
    ProviderRateLimitedError,
    ProviderRejectedError,
    ProviderResponseError,
    ProviderUnavailableError,
)
from nemu_graph.generation.models import LLMRequest, LLMResult, RenderRequest, RenderResult
from nemu_graph.integrations.providers import build_llm_provider
from nemu_graph.logging import configure_logging
from nemu_graph.services.ports import LLMProvider, RenderBackend
from nemu_graph.settings import Settings

AUTH = "Bearer sk-synthetic-test"
BASE_URL = "https://api.example.invalid/v1"


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "llm_provider": "deepseek",
        "deepseek_api_key": SecretStr("sk-synthetic-test"),
        "deepseek_base_url": BASE_URL,
        "deepseek_model": "deepseek-flash",
    }
    values.update(overrides)
    return Settings(**values)


def _client(
    handler: Callable[[httpx.Request], httpx.Response],
    **kwargs: object,
) -> httpx.Client:
    return httpx.Client(
        transport=httpx.MockTransport(handler),
        trust_env=False,
        **kwargs,
    )


def _success(content: str = "safe response") -> httpx.Response:
    return httpx.Response(
        200,
        json={"choices": [{"message": {"content": content}}], "extra": "ignored"},
    )


class _FakeLLM:
    def __init__(self) -> None:
        self.requests: list[LLMRequest] = []

    def generate(self, request: LLMRequest) -> LLMResult:
        self.requests.append(request)
        return LLMResult(text="fake")


class _FakeRenderer:
    def render(self, request: RenderRequest) -> RenderResult:
        assert request.width > 0
        return RenderResult(png=b"\x89PNG\r\n\x1a\n")


def test_fake_and_deepseek_satisfy_the_same_port() -> None:
    fake: LLMProvider = _FakeLLM()
    client = _client(lambda request: _success())
    real: LLMProvider | None = build_llm_provider(_settings(), client)
    assert real is not None

    assert fake.generate(LLMRequest("hello")).text == "fake"
    assert real.generate(LLMRequest("hello")).text == "safe response"
    client.close()


def test_disabled_factory_returns_none_without_a_request() -> None:
    calls: list[httpx.Request] = []

    provider = build_llm_provider(
        Settings(llm_provider="disabled"),
        _client(lambda request: calls.append(request) or _success()),
    )

    assert provider is None
    assert calls == []


def test_factory_builds_without_a_request_and_uses_exact_wire_contract() -> None:
    captured: dict[str, object] = {}
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("authorization")
        captured["content-type"] = request.headers.get("content-type")
        captured["body"] = json.loads(request.content)
        return _success()

    client = _client(handler)
    provider = build_llm_provider(_settings(), client)
    assert provider is not None
    assert calls == []

    result = provider.generate(LLMRequest("panel prompt"))

    assert result == LLMResult(text="safe response")
    assert len(calls) == 1
    assert captured["method"] == "POST"
    assert captured["url"] == f"{BASE_URL}/chat/completions"
    assert captured["authorization"] == AUTH
    assert captured["content-type"] == "application/json"
    assert captured["body"] == {
        "model": "deepseek-flash",
        "messages": [{"role": "user", "content": "panel prompt"}],
        "stream": False,
    }
    client.close()


def test_client_auth_and_redirect_defaults_do_not_override_the_adapter() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if len(captured) == 1:
            return httpx.Response(302, headers={"location": "https://evil.invalid/"})
        return _success()

    client = _client(
        handler,
        auth=httpx.BasicAuth("user", "password"),
        follow_redirects=True,
    )
    provider = build_llm_provider(_settings(), client)
    assert provider is not None

    with pytest.raises(ProviderResponseError):
        provider.generate(LLMRequest("prompt"))

    assert len(captured) == 1
    assert captured[0].headers.get("authorization") == AUTH
    assert "Basic" not in captured[0].headers.get("authorization", "")
    client.close()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401, json={"error": "unauthorized"}),
        httpx.Response(404, json={"error": "missing"}),
    ],
)
def test_client_errors_are_response_errors_and_are_not_retried(
    response: httpx.Response,
) -> None:
    calls: list[httpx.Request] = []
    client = _client(lambda request: calls.append(request) or response)
    provider = build_llm_provider(_settings(), client)
    assert provider is not None

    with pytest.raises(ProviderResponseError):
        provider.generate(LLMRequest("prompt"))

    assert len(calls) == 1
    client.close()


@pytest.mark.parametrize("status", [429, 500, 503])
def test_rate_limit_and_server_errors_are_unavailable(status: int) -> None:
    calls: list[httpx.Request] = []
    client = _client(lambda request: calls.append(request) or httpx.Response(status))
    provider = build_llm_provider(_settings(), client)
    assert provider is not None

    with pytest.raises(ProviderUnavailableError):
        provider.generate(LLMRequest("prompt"))

    assert len(calls) == 1
    client.close()


def test_transport_error_is_unavailable_and_single_attempt() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise httpx.ConnectTimeout("raw transport detail")

    client = _client(handler)
    provider = build_llm_provider(_settings(), client)
    assert provider is not None

    with pytest.raises(ProviderUnavailableError):
        provider.generate(LLMRequest("prompt"))

    assert len(calls) == 1
    client.close()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=b"not-json"),
        httpx.Response(200, json={}),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"choices": [{"message": {}}]}),
        httpx.Response(200, json={"choices": [{"message": {"content": ""}}]}),
        httpx.Response(200, json={"choices": [{"message": {"content": 3}}]}),
    ],
)
def test_malformed_success_payloads_are_response_errors(response: httpx.Response) -> None:
    client = _client(lambda request: response)
    provider = build_llm_provider(_settings(), client)
    assert provider is not None

    with pytest.raises(ProviderResponseError):
        provider.generate(LLMRequest("prompt"))
    client.close()


def test_debug_logging_omits_prompts_urls_credentials_and_transport_text() -> None:
    stream = io.StringIO()
    configure_logging("DEBUG", stream)
    client = _client(
        lambda request: httpx.Response(
            200,
            json={"choices": [{"message": {"content": "model-secret-output"}}]},
        )
    )
    provider = build_llm_provider(_settings(), client)
    assert provider is not None

    provider.generate(LLMRequest("prompt-secret-value"))
    client.close()

    output = stream.getvalue()
    assert "prompt-secret-value" not in output
    assert "model-secret-output" not in output
    assert "api.example.invalid" not in output
    assert "sk-synthetic-test" not in output
    events = [json.loads(line)["event"] for line in output.splitlines()]
    assert events == ["provider_request", "provider_response"]


def test_failure_logging_is_safe() -> None:
    stream = io.StringIO()
    configure_logging("DEBUG", stream)
    client = _client(lambda request: httpx.Response(500))
    provider = build_llm_provider(_settings(), client)
    assert provider is not None

    with pytest.raises(ProviderUnavailableError):
        provider.generate(LLMRequest("prompt-secret-value"))
    client.close()

    output = stream.getvalue()
    assert "prompt-secret-value" not in output
    assert "api.example.invalid" not in output
    record = json.loads(output.splitlines()[-1])
    assert record["event"] == "provider_failed"
    assert record["error_code"] == "provider_unavailable"


def test_render_port_is_provider_neutral() -> None:
    backend: RenderBackend = _FakeRenderer()

    result = backend.render(RenderRequest(prompt="panel", width=512, height=768, seed=7))

    assert result.png.startswith(b"\x89PNG")


@pytest.mark.parametrize(
    "factory",
    [
        lambda: LLMRequest(" "),
        lambda: RenderRequest("", 10, 10, 1),
        lambda: RenderRequest("prompt", 0, 10, 1),
        lambda: RenderRequest("prompt", 10, -1, 1),
    ],
)
def test_generation_requests_validate_at_construction(
    factory: Callable[[], object],
) -> None:
    with pytest.raises(ValueError):
        factory()


def _structured_request() -> object:
    from nemu_graph.generation.models import ChatMessage, StructuredLLMRequest

    return StructuredLLMRequest(
        messages=(ChatMessage(role="user", content="stage input"),),
        model="deepseek-flash",
        max_output_tokens=64,
    )


def _structured_success(
    content: str = '{"ok":true}',
    usage: dict[str, object] | None = None,
    finish_reason: str = "stop",
) -> httpx.Response:
    body: dict[str, object] = {
        "choices": [{"message": {"content": content}, "finish_reason": finish_reason}]
    }
    if usage is not None:
        body["usage"] = usage
    return httpx.Response(200, json=body)


def _structured_provider(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    thinking_mode: str = "disabled",
) -> tuple[object, httpx.Client]:
    from nemu_graph.integrations.deepseek import DeepSeekProvider

    client = _client(handler)
    provider = DeepSeekProvider(
        client=client,
        base_url=BASE_URL,
        model="deepseek-flash",
        api_key=SecretStr("sk-synthetic-test"),
        thinking_mode=thinking_mode,  # type: ignore[arg-type]
        async_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            trust_env=False,
        ),
    )
    return provider, client


def test_structured_wire_contract_is_single_attempt_json_object() -> None:
    from nemu_graph.domain.execution import ExecutionControl

    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        captured["encoding"] = request.headers.get("accept-encoding")
        return _structured_success(usage={"prompt_tokens": 7, "completion_tokens": 3})

    provider, client = _structured_provider(handler)
    result = provider.generate_structured(_structured_request(), ExecutionControl())  # type: ignore[attr-defined]
    client.close()

    body = captured["body"]
    assert isinstance(body, dict)
    assert body["stream"] is False
    assert body["response_format"] == {"type": "json_object"}
    assert body["max_tokens"] == 64
    assert body["thinking"] == {"type": "disabled"}
    assert captured["encoding"] == "identity"
    assert result.text == '{"ok":true}'
    assert result.finish_reason == "stop"
    assert result.usage.input_tokens == 7
    assert result.usage.output_tokens == 3
    assert result.usage.total_tokens is None


def test_structured_thinking_mode_is_configurable_and_not_caller_overridable() -> None:
    from nemu_graph.domain.execution import ExecutionControl
    from nemu_graph.generation.models import ChatMessage, StructuredLLMRequest

    captured: dict[str, object] = {}
    provider, client = _structured_provider(
        lambda raw: captured.update(body=json.loads(raw.content)) or _structured_success(),
        thinking_mode="enabled",
    )
    provider.generate_structured(_structured_request(), ExecutionControl())  # type: ignore[attr-defined]
    client.close()

    body = captured["body"]
    assert isinstance(body, dict)
    assert body["thinking"] == {"type": "enabled"}

    with pytest.raises(ValueError):
        StructuredLLMRequest(
            messages=(ChatMessage(role="user", content="ctx"),),
            model="deepseek-flash",
            max_output_tokens=64,
            options={"thinking": {"type": "disabled"}},
        )


def test_factory_passes_thinking_mode_to_the_structured_adapter() -> None:
    client = _client(lambda request: _structured_success())
    provider = build_llm_provider(_settings(deepseek_thinking_mode="enabled"), client)

    assert provider is not None
    assert provider._thinking_mode == "enabled"  # type: ignore[attr-defined]
    client.close()


def test_structured_missing_usage_fields_stay_unknown() -> None:
    from nemu_graph.domain.execution import ExecutionControl

    provider, client = _structured_provider(
        lambda request: _structured_success(usage={"prompt_tokens": "7"})
    )
    result = provider.generate_structured(_structured_request(), ExecutionControl())  # type: ignore[attr-defined]
    client.close()

    assert result.usage.input_tokens is None
    assert result.usage.output_tokens is None
    assert result.usage.total_tokens is None


@pytest.mark.parametrize(
    ("response", "error_type"),
    [
        (httpx.Response(401), ProviderAuthError),
        (httpx.Response(400), ProviderRejectedError),
        (httpx.Response(500), ProviderAmbiguousError),
        (httpx.Response(429, headers={"retry-after": "2"}), ProviderRateLimitedError),
        (
            httpx.Response(200, json={"choices": [{"message": {"content": 3}}]}),
            ProviderResponseError,
        ),
        (httpx.Response(200, content=b"not-json"), ProviderResponseError),
    ],
)
def test_structured_failures_are_classified(
    response: httpx.Response,
    error_type: type[Exception],
) -> None:
    from nemu_graph.domain.execution import ExecutionControl

    provider, client = _structured_provider(lambda request: response)
    with pytest.raises(error_type) as excinfo:
        provider.generate_structured(_structured_request(), ExecutionControl())  # type: ignore[attr-defined]
    client.close()
    if isinstance(excinfo.value, ProviderRateLimitedError):
        assert excinfo.value.retry_after_seconds == 2.0


def test_structured_transport_errors_are_not_blind_retries() -> None:
    from nemu_graph.domain.execution import ExecutionControl

    provider, client = _structured_provider(
        lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("slow"))
    )
    with pytest.raises(ProviderAmbiguousError):
        provider.generate_structured(_structured_request(), ExecutionControl())  # type: ignore[attr-defined]
    client.close()

    calls: list[httpx.Request] = []

    def refusing(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise httpx.ConnectError("refused")

    provider, client = _structured_provider(refusing)
    with pytest.raises(ProviderUnavailableError):
        provider.generate_structured(_structured_request(), ExecutionControl())  # type: ignore[attr-defined]
    assert len(calls) == 1
    client.close()


def test_structured_cancellation_before_send_makes_no_request() -> None:
    from nemu_graph.domain.execution import CancellationToken, ExecutionControl

    calls: list[httpx.Request] = []
    provider, client = _structured_provider(
        lambda request: calls.append(request) or _structured_success()
    )
    token = CancellationToken()
    token.cancel()

    with pytest.raises(ProviderCancelledError) as excinfo:
        provider.generate_structured(  # type: ignore[attr-defined]
            _structured_request(),
            ExecutionControl(cancellation=token),
        )
    client.close()
    assert excinfo.value.possibly_sent is False
    assert calls == []


def test_structured_cancellation_while_reading_is_ambiguous() -> None:
    from nemu_graph.domain.execution import CancellationToken, ExecutionControl

    token = CancellationToken()

    class _Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):  # type: ignore[override]
            yield b'{"choices": ['
            token.cancel()
            yield b'{"message": {"content": "late"}}]}'

    provider, client = _structured_provider(lambda request: httpx.Response(200, stream=_Chunks()))
    with pytest.raises(ProviderCancelledError) as excinfo:
        provider.generate_structured(  # type: ignore[attr-defined]
            _structured_request(),
            ExecutionControl(cancellation=token),
        )
    client.close()
    assert excinfo.value.possibly_sent is True


def test_structured_response_overflow_and_encoding_are_refused() -> None:
    from nemu_graph.domain.execution import ExecutionControl

    closed: list[bool] = []

    class _Chunked(httpx.AsyncByteStream):
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = chunks

        async def __aiter__(self):  # type: ignore[override]
            for chunk in self._chunks:
                yield chunk

        async def aclose(self) -> None:
            closed.append(True)

    def chunked(request: httpx.Request) -> httpx.Response:
        # No Content-Length; the cap is enforced on bytes as they arrive.
        return httpx.Response(200, stream=_Chunked([b"x" * 40_000, b"y" * 30_000]))

    provider, client = _structured_provider(chunked)
    with pytest.raises(ProviderResponseError):
        provider.generate_structured(_structured_request(), ExecutionControl())  # type: ignore[attr-defined]
    client.close()
    assert closed == [True]

    import gzip

    provider, client = _structured_provider(
        lambda request: httpx.Response(
            200,
            content=gzip.compress(b'{"choices":[{"message":{"content":"{}"}}]}'),
            headers={"content-encoding": "gzip"},
        )
    )
    with pytest.raises(ProviderResponseError):
        provider.generate_structured(_structured_request(), ExecutionControl())  # type: ignore[attr-defined]
    client.close()


def test_incomplete_rate_limit_response_cannot_authorize_retry() -> None:
    from nemu_graph.domain.execution import ExecutionControl

    class IncompleteBody(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):  # type: ignore[override]
            yield b'{"error":'
            raise httpx.ReadError("injected incomplete response")

        async def aclose(self) -> None:
            self.closed = True

    body = IncompleteBody()
    provider, client = _structured_provider(
        lambda request: httpx.Response(429, headers={"retry-after": "1"}, stream=body)
    )
    try:
        with pytest.raises(ProviderAmbiguousError):
            provider.generate_structured(_structured_request(), ExecutionControl())  # type: ignore[attr-defined]
    finally:
        client.close()
    assert body.closed


def test_structured_cancellation_interrupts_a_blocked_read() -> None:
    from nemu_graph.domain.execution import CancellationToken, ExecutionControl

    token = CancellationToken()
    closed: list[bool] = []

    class _Blocked(httpx.AsyncByteStream):
        async def __aiter__(self):  # type: ignore[override]
            import asyncio

            await asyncio.Event().wait()
            yield b""  # pragma: no cover - cancelled before this point

        async def aclose(self) -> None:
            closed.append(True)

    provider, client = _structured_provider(lambda request: httpx.Response(200, stream=_Blocked()))

    def cancel_later() -> None:
        time.sleep(0.2)
        token.cancel()

    timer = threading.Timer(0.0, cancel_later)
    timer.start()
    try:
        with pytest.raises(ProviderCancelledError) as excinfo:
            provider.generate_structured(  # type: ignore[attr-defined]
                _structured_request(),
                ExecutionControl(cancellation=token),
            )
    finally:
        timer.join()
        client.close()
    assert excinfo.value.possibly_sent is True
    assert closed == [True]


def test_structured_deadline_interrupts_a_blocked_read() -> None:
    from nemu_graph.domain.execution import ExecutionControl

    closed: list[bool] = []

    class _Blocked(httpx.AsyncByteStream):
        async def __aiter__(self):  # type: ignore[override]
            import asyncio

            await asyncio.Event().wait()
            yield b""  # pragma: no cover - cancelled before this point

        async def aclose(self) -> None:
            closed.append(True)

    provider, client = _structured_provider(lambda request: httpx.Response(200, stream=_Blocked()))
    try:
        with pytest.raises(ProviderAmbiguousError):
            provider.generate_structured(  # type: ignore[attr-defined]
                _structured_request(),
                ExecutionControl(deadline=time.monotonic() + 0.2),
            )
    finally:
        client.close()
    assert closed == [True]


def test_structured_logging_is_safe() -> None:
    from nemu_graph.domain.execution import ExecutionControl

    stream = io.StringIO()
    configure_logging("DEBUG", stream)
    provider, client = _structured_provider(
        lambda request: _structured_success(content='{"secret":"model-secret-output"}')
    )
    provider.generate_structured(_structured_request(), ExecutionControl())  # type: ignore[attr-defined]
    client.close()

    output = stream.getvalue()
    assert "model-secret-output" not in output
    assert "api.example.invalid" not in output
    assert "sk-synthetic-test" not in output


def test_structured_calls_suppress_inherited_transport_logging(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    from nemu_graph.domain.execution import ExecutionControl

    httpx_logger = logging.getLogger("httpx")
    original_level = httpx_logger.level
    original_disabled = httpx_logger.disabled
    caplog.set_level(logging.DEBUG)
    provider, client = _structured_provider(lambda request: _structured_success())
    try:
        provider.generate_structured(_structured_request(), ExecutionControl())  # type: ignore[attr-defined]
    finally:
        client.close()

    assert "api.example.invalid" not in caplog.text
    assert "chat/completions" not in caplog.text
    assert httpx_logger.level == original_level
    assert httpx_logger.disabled is original_disabled


def test_structured_options_cannot_override_wire_fields() -> None:
    from nemu_graph.generation.models import ChatMessage, StructuredLLMRequest

    request = StructuredLLMRequest(
        messages=(ChatMessage(role="user", content="ctx"),),
        model="deepseek-flash",
        max_output_tokens=64,
        options={"temperature": 0.2},
    )
    captured: dict[str, object] = {}
    provider, client = _structured_provider(
        lambda raw: captured.update(body=json.loads(raw.content)) or _structured_success()
    )
    from nemu_graph.domain.execution import ExecutionControl

    provider.generate_structured(request, ExecutionControl())  # type: ignore[attr-defined]
    client.close()
    body = captured["body"]
    assert isinstance(body, dict)
    assert body["temperature"] == 0.2
    assert body["model"] == "deepseek-flash"
    assert body["stream"] is False
    assert body["response_format"] == {"type": "json_object"}
    assert body["thinking"] == {"type": "disabled"}
    assert "tools" not in body

    with pytest.raises(ValueError):
        StructuredLLMRequest(
            messages=(ChatMessage(role="user", content="ctx"),),
            model="deepseek-flash",
            max_output_tokens=64,
            options={"model": "override"},
        )


def test_null_content_length_envelope_is_truncated_not_a_success() -> None:
    from nemu_graph.domain.execution import ExecutionControl

    response = httpx.Response(
        200,
        json={"choices": [{"message": {"content": None}, "finish_reason": "length"}]},
    )
    provider, client = _structured_provider(lambda request: response)
    result = provider.generate_structured(_structured_request(), ExecutionControl())  # type: ignore[attr-defined]
    client.close()
    assert result.finish_reason == "length"
    assert result.text == ""


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Wed, 21 Oct 2099 07:28:00 GMT", True),
        ("not-a-date", False),
        ("", False),
    ],
)
def test_structured_retry_after_date_and_invalid_values(value: str, expected: bool) -> None:
    from nemu_graph.domain.execution import ExecutionControl

    provider, client = _structured_provider(
        lambda request: httpx.Response(429, headers={"retry-after": value})
    )
    with pytest.raises(ProviderRateLimitedError) as excinfo:
        provider.generate_structured(  # type: ignore[attr-defined]
            _structured_request(), ExecutionControl()
        )
    client.close()
    if expected:
        assert excinfo.value.retry_after_seconds is not None
        assert excinfo.value.retry_after_seconds > 0
    else:
        assert excinfo.value.retry_after_seconds is None


def test_incomplete_429_encoding_or_oversize_is_ambiguous() -> None:
    import gzip

    from nemu_graph.domain.execution import ExecutionControl

    provider, client = _structured_provider(
        lambda request: httpx.Response(
            429,
            content=gzip.compress(b'{"error":"slow down"}'),
            headers={"content-encoding": "gzip"},
        )
    )
    with pytest.raises(ProviderAmbiguousError):
        provider.generate_structured(_structured_request(), ExecutionControl())  # type: ignore[attr-defined]
    client.close()

    class _Chunked(httpx.AsyncByteStream):
        async def __aiter__(self):  # type: ignore[override]
            yield b"x" * 40_000
            yield b"y" * 30_000

    provider, client = _structured_provider(lambda request: httpx.Response(429, stream=_Chunked()))
    with pytest.raises(ProviderAmbiguousError):
        provider.generate_structured(_structured_request(), ExecutionControl())  # type: ignore[attr-defined]
    client.close()


# -- bounded paid smoke preflight and single-attempt adapter checks -----------

from decimal import Decimal  # noqa: E402

from deepseek_smoke_support import (  # noqa: E402
    SmokeRefused,
    evaluate_result,
    prepare_smoke,
)

from nemu_graph.generation.models import StructuredLLMResult, TokenUsage  # noqa: E402


def _smoke_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "llm_provider": "deepseek",
        "deepseek_api_key": SecretStr("sk-synthetic-test"),
        "deepseek_base_url": "https://api.deepseek.com",
        "deepseek_model": "deepseek-flash",
        "generation_input_price_usd_per_million": Decimal("1"),
        "generation_output_price_usd_per_million": Decimal("2"),
    }
    values.update(overrides)
    return Settings(**values)


def test_deepseek_smoke_refuses_without_authorization() -> None:
    with pytest.raises(SmokeRefused) as refused:
        prepare_smoke(_smoke_settings(), authorized=False, max_usd="1")
    assert refused.value.code == "not_authorized"


def test_deepseek_smoke_refuses_bad_endpoint_model_and_prices() -> None:
    cases = [
        ("https://api.example.invalid", "deepseek-flash", Decimal("1"), "endpoint_not_allowed"),
        ("https://api.deepseek.com", "other-model", Decimal("1"), "model_not_allowed"),
        (
            "https://api.deepseek.com",
            "deepseek-flash",
            Decimal("0.000001"),
            "over_budget",
        ),
    ]
    for endpoint, model, ceiling, code in cases:
        settings = _smoke_settings(deepseek_base_url=endpoint, deepseek_model=model)
        with pytest.raises(SmokeRefused) as refused:
            prepare_smoke(settings, authorized=True, max_usd=ceiling)
        assert refused.value.code == code

    settings = _smoke_settings(generation_input_price_usd_per_million=None)
    with pytest.raises(SmokeRefused) as invalid:
        prepare_smoke(settings, authorized=True, max_usd="1")
    assert invalid.value.code == "input_price_invalid"


def test_deepseek_smoke_preflight_builds_one_bounded_request() -> None:
    plan = prepare_smoke(_smoke_settings(), authorized=True, max_usd="1")
    assert plan.request.model == "deepseek-flash"
    assert plan.request.max_output_tokens == 64
    assert plan.request.messages[0].role == "user"
    assert "ready" in plan.request.messages[0].content
    assert plan.execution(now=100.0).deadline == 130.0


def test_deepseek_smoke_evaluates_usage_and_refuses_incomplete_metering() -> None:
    plan = prepare_smoke(_smoke_settings(), authorized=True, max_usd="1")
    result = StructuredLLMResult(
        text='{"ready":true}',
        finish_reason="stop",
        usage=TokenUsage(input_tokens=7, output_tokens=3),
        latency_ms=12,
    )
    evidence = evaluate_result(plan, result, 0.5)
    assert evidence["request_count"] == 1
    assert evidence["input_tokens"] == 7
    assert evidence["output_tokens"] == 3

    incomplete = StructuredLLMResult(text='{"ready":true}', finish_reason="stop")
    with pytest.raises(SmokeRefused) as refused:
        evaluate_result(plan, incomplete, 0.5)
    assert refused.value.code == "usage_missing"

    wrong_shape = StructuredLLMResult(
        text='{"ready":false}',
        finish_reason="stop",
        usage=TokenUsage(input_tokens=1, output_tokens=1),
    )
    with pytest.raises(SmokeRefused) as shape:
        evaluate_result(plan, wrong_shape, 0.5)
    assert shape.value.code == "invalid_shape"


def test_deepseek_smoke_adapter_sends_one_request_without_following_redirects() -> None:
    from nemu_graph.integrations.deepseek import DeepSeekProvider

    plan = prepare_smoke(_smoke_settings(), authorized=True, max_usd="1")
    calls: list[str] = []

    def handler(incoming: httpx.Request) -> httpx.Response:
        calls.append(str(incoming.url))
        return httpx.Response(302, headers={"Location": "https://evil.example/steal"})

    client = _client(handler)
    provider = DeepSeekProvider(
        client=client,
        base_url="https://api.deepseek.com",
        model="deepseek-flash",
        api_key=SecretStr("sk-synthetic-test"),
        async_client_factory=lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            trust_env=False,
            follow_redirects=False,
        ),
    )
    with pytest.raises(ProviderRejectedError):
        provider.generate_structured(plan.request, plan.execution())
    client.close()
    assert len(calls) == 1
    assert all("deepseek.com" in url for url in calls)
