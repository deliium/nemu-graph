"""Shared bounded preflight for the opt-in paid DeepSeek smoke.

The helper is always importable by the socket-disabled suite. It never performs
I/O; the live test owns the single provider call.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from nemu_graph.domain.execution import ExecutionControl
from nemu_graph.generation.models import ChatMessage, StructuredLLMRequest, StructuredLLMResult
from nemu_graph.settings import Settings

INPUT_ALLOWANCE = 512
OUTPUT_ALLOWANCE = 64
FIXED_MODEL = "deepseek-flash"
FIXED_BASE_URL = "https://api.deepseek.com"
FIXED_MESSAGE = 'Respond with exactly this JSON object and no other text: {"ready":true}'


class SmokeRefused(Exception):
    """A safe, fixed-code smoke refusal or failure."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class DeepSeekSmokePlan:
    request: StructuredLLMRequest
    max_usd: Decimal
    input_rate: Decimal
    output_rate: Decimal

    def execution(self, *, now: float | None = None) -> ExecutionControl:
        return ExecutionControl(deadline=(time.monotonic() if now is None else now) + 30.0)


def _rate(value: object, code: str) -> Decimal:
    if not isinstance(value, Decimal):
        raise SmokeRefused(code)
    if not value.is_finite() or value <= 0:
        raise SmokeRefused(code)
    return value


def _ceiling(value: object) -> Decimal:
    try:
        if isinstance(value, Decimal):
            result = value
        else:
            result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise SmokeRefused("budget_invalid") from None
    if not result.is_finite() or result <= 0:
        raise SmokeRefused("budget_invalid")
    return result


def prepare_smoke(
    settings: Settings,
    *,
    authorized: bool,
    max_usd: object,
    input_rate: Decimal | None = None,
    output_rate: Decimal | None = None,
) -> DeepSeekSmokePlan:
    """Validate authorization, endpoint, model, prices and the pre-dispatch cap."""

    if not authorized:
        raise SmokeRefused("not_authorized")
    if settings.llm_provider != "deepseek":
        raise SmokeRefused("provider_not_selected")
    if settings.deepseek_model != FIXED_MODEL:
        raise SmokeRefused("model_not_allowed")
    if settings.deepseek_base_url.rstrip("/") != FIXED_BASE_URL:
        raise SmokeRefused("endpoint_not_allowed")
    input_price = _rate(
        settings.generation_input_price_usd_per_million if input_rate is None else input_rate,
        "input_price_invalid",
    )
    output_price = _rate(
        settings.generation_output_price_usd_per_million if output_rate is None else output_rate,
        "output_price_invalid",
    )
    ceiling = _ceiling(max_usd)
    estimate = (
        Decimal(INPUT_ALLOWANCE) * input_price + Decimal(OUTPUT_ALLOWANCE) * output_price
    ) / Decimal(1_000_000)
    if estimate > ceiling:
        raise SmokeRefused("over_budget")
    return DeepSeekSmokePlan(
        request=StructuredLLMRequest(
            messages=(ChatMessage("user", FIXED_MESSAGE),),
            model=FIXED_MODEL,
            max_output_tokens=OUTPUT_ALLOWANCE,
        ),
        max_usd=ceiling,
        input_rate=input_price,
        output_rate=output_price,
    )


def evaluate_result(
    plan: DeepSeekSmokePlan, result: StructuredLLMResult, elapsed_seconds: float
) -> dict[str, object]:
    """Validate the one bounded reply and return safe release evidence."""

    if result.finish_reason != "stop":
        raise SmokeRefused("finish_reason")
    try:
        payload = json.loads(result.text)
    except (TypeError, ValueError):
        raise SmokeRefused("invalid_shape") from None
    if payload != {"ready": True}:
        raise SmokeRefused("invalid_shape")
    usage = result.usage
    if usage.input_tokens is None or usage.output_tokens is None:
        raise SmokeRefused("usage_missing")
    if usage.input_tokens > INPUT_ALLOWANCE or usage.output_tokens > OUTPUT_ALLOWANCE:
        raise SmokeRefused("usage_over_allowance")
    cost = (
        Decimal(usage.input_tokens) * plan.input_rate
        + Decimal(usage.output_tokens) * plan.output_rate
    ) / Decimal(1_000_000)
    if cost > plan.max_usd:
        raise SmokeRefused("observed_over_budget")
    evidence: dict[str, Any] = {
        "model": plan.request.model,
        "request_count": 1,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "estimated_cost_usd": str(cost),
        "latency_ms": result.latency_ms,
        "elapsed_seconds": round(elapsed_seconds, 3),
    }
    return evidence


__all__ = [
    "DeepSeekSmokePlan",
    "FIXED_BASE_URL",
    "FIXED_MESSAGE",
    "FIXED_MODEL",
    "INPUT_ALLOWANCE",
    "OUTPUT_ALLOWANCE",
    "SmokeRefused",
    "evaluate_result",
    "prepare_smoke",
]
