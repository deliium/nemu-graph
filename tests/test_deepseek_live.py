"""Opt-in live DeepSeek smoke; never part of offline CI."""

from __future__ import annotations

import json
import os
import time

import httpx
import pytest
from deepseek_smoke_support import SmokeRefused, evaluate_result, prepare_smoke
from pydantic import SecretStr

from nemu_graph.integrations.deepseek import DeepSeekProvider
from nemu_graph.settings import load_settings

pytestmark = pytest.mark.skipif(
    os.environ.get("NEMU_DEEPSEEK_LIVE") != "1"
    or os.environ.get("NEMU_LLM_PROVIDER") != "deepseek",
    reason="set NEMU_DEEPSEEK_LIVE=1 NEMU_LLM_PROVIDER=deepseek to run the live provider smoke",
)


@pytest.mark.deepseek_live
def test_live_provider_returns_one_bounded_reply() -> None:
    if os.environ.get("NEMU_DEEPSEEK_SMOKE_AUTHORIZED") != "1":
        pytest.skip("NEMU_DEEPSEEK_SMOKE_AUTHORIZED=1 is required for a paid call")
    settings = load_settings()
    max_usd = os.environ.get("NEMU_DEEPSEEK_SMOKE_MAX_USD")
    plan = prepare_smoke(settings, authorized=True, max_usd=max_usd)
    key = settings.deepseek_api_key
    assert isinstance(key, SecretStr)
    provider = DeepSeekProvider(
        httpx.Client(trust_env=False, follow_redirects=False),
        settings.deepseek_base_url,
        settings.deepseek_model,
        key,
        thinking_mode=settings.deepseek_thinking_mode,
    )
    started = time.monotonic()
    try:
        result = provider.generate_structured(plan.request, plan.execution(now=started))
        evidence = evaluate_result(plan, result, time.monotonic() - started)
    except SmokeRefused as error:
        pytest.fail(error.code)
    print(json.dumps(evidence, ensure_ascii=False, sort_keys=True))
