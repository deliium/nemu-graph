"""Opt-in live DeepSeek smoke; never part of offline CI."""

from __future__ import annotations

import os

import httpx
import pytest

from nemu_graph.generation.models import LLMRequest
from nemu_graph.integrations.providers import build_llm_provider
from nemu_graph.settings import load_settings

pytestmark = pytest.mark.skipif(
    os.environ.get("NEMU_DEEPSEEK_LIVE") != "1"
    or os.environ.get("NEMU_LLM_PROVIDER") != "deepseek",
    reason="set NEMU_DEEPSEEK_LIVE=1 NEMU_LLM_PROVIDER=deepseek to run the live provider smoke",
)


def test_live_provider_returns_one_bounded_reply() -> None:
    settings = load_settings()
    with httpx.Client(trust_env=False, timeout=30.0) as client:
        provider = build_llm_provider(settings, client)
        assert provider is not None
        result = provider.generate(LLMRequest(prompt="Reply with the single word: ready"))
    assert result.text.strip()
    assert len(result.text) < 4096
