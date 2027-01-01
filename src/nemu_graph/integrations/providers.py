"""Explicit provider factories; construction never performs a request."""

from __future__ import annotations

import httpx

from nemu_graph.errors import ConfigError
from nemu_graph.integrations.deepseek import DeepSeekProvider
from nemu_graph.services.ports import LLMProvider
from nemu_graph.settings import Settings


def build_llm_provider(
    settings: Settings,
    client: httpx.Client,
) -> LLMProvider | None:
    """Build the selected LLM provider, or ``None`` when disabled.

    The caller owns and closes ``client``. A dedicated
    ``httpx.Client(trust_env=False)`` with default TLS verification, no cookies,
    no request-mutating hooks, and no retrying transport is the documented
    contract.
    """

    if settings.llm_provider == "disabled":
        return None
    if settings.llm_provider == "deepseek":
        api_key = settings.deepseek_api_key
        if api_key is None or not api_key.get_secret_value().strip():
            raise ConfigError("deepseek_api_key: required_for_deepseek")
        return DeepSeekProvider(
            client=client,
            base_url=settings.deepseek_base_url,
            model=settings.deepseek_model,
            api_key=api_key,
            thinking_mode=settings.deepseek_thinking_mode,
        )
    raise ConfigError("llm_provider: unsupported")
