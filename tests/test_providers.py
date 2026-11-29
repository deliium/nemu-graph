"""Provider substitution, HTTP contract, and offline adapter tests."""

from __future__ import annotations

import io
import json
from collections.abc import Callable

import httpx
import pytest
from pydantic import SecretStr

from nemu_graph.errors import ProviderResponseError, ProviderUnavailableError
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
        "deepseek_model": "deepseek-chat",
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
        "model": "deepseek-chat",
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
