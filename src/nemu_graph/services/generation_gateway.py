"""Bounded structured-generation orchestration.

The gateway owns validation, cache identity, repair/throttle credits, usage,
and accounting. Providers are injected and perform exactly one attempt.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Literal, cast

from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from nemu_graph.domain.execution import ExecutionControl
from nemu_graph.errors import (
    GenerationConfigError,
    GenerationInputError,
    NemuError,
    ProviderAmbiguousError,
    ProviderAuthError,
    ProviderCancelledError,
    ProviderDeadlineError,
    ProviderRateLimitedError,
    ProviderRejectedError,
    ProviderResponseError,
    ProviderUnavailableError,
    StorageError,
    StructuredOutputExhaustedError,
)
from nemu_graph.generation.models import (
    MAX_RESPONSE_BYTES,
    ChatMessage,
    StructuredLLMRequest,
    StructuredLLMResult,
    ThinkingMode,
)
from nemu_graph.generation.stages import (
    SPEC_VERSION,
    StageInput,
    StageSpec,
    StageValidationError,
    canonical_json_bytes,
    estimate_input_tokens,
    stage_validation_error_from_pydantic,
)
from nemu_graph.services.ports import StructuredLLMProvider
from nemu_graph.services.workflow_effects import (
    CONCEPT_CACHE_NAMESPACE,
    DIRECTION_CACHE_NAMESPACE,
    MAX_EFFECT_PAYLOAD_BYTES,
    STORY_PLAN_CACHE_NAMESPACE,
    AttemptRecord,
    GenerationBinding,
    GenerationCache,
    GenerationResult,
    GenerationStageStart,
    GenerationStore,
    GenerationUnit,
    GenerationUnitRecord,
    Stage,
    StartWorkflow,
    UpstreamRef,
)
from nemu_graph.services.workflow_effects import (
    canonical_json_bytes as encode_effect_payload,
)

_LOGGER = logging.getLogger("nemu_graph.services.generation_gateway")

CONTRACT_VERSION = 1
GENERATION_NAMESPACE = "nemu-graph/structured-generation/v1"
RATE_WINDOW_SECONDS = 60.0
REPAIR_INSTRUCTION = (
    "Return one JSON object satisfying the supplied JSON Schema and all required fields; no prose."
)


@dataclass(frozen=True, slots=True)
class GenerationPolicy:
    """Effective, non-secret generation settings bound into cache identity."""

    backend: str
    model: str
    input_token_ceiling: int
    output_token_ceiling: int
    stage_timeout_seconds: float
    request_limit_per_minute: int
    token_limit_per_minute: int
    repair_credits: int
    throttle_credits: int
    input_price_usd_per_million: Decimal | None = None
    output_price_usd_per_million: Decimal | None = None
    max_response_bytes: int = MAX_RESPONSE_BYTES
    endpoint_fingerprint: str = ""
    stage_output_token_ceilings: tuple[tuple[str, int], ...] = ()
    thinking_mode: ThinkingMode = "disabled"

    def __post_init__(self) -> None:
        if self.repair_credits < 0 or self.throttle_credits < 0:
            raise ValueError("generation credits must be non-negative")
        if self.stage_timeout_seconds <= 0:
            raise ValueError("generation timeout must be positive")
        seen: set[str] = set()
        for stage, limit in self.stage_output_token_ceilings:
            if not isinstance(stage, str) or not stage or stage in seen:
                raise ValueError("stage output ceiling names must be distinct")
            if type(limit) is not int or limit <= 0:
                raise ValueError("stage output ceilings must be positive")
            seen.add(stage)
        if self.thinking_mode not in ("enabled", "disabled"):
            raise ValueError("thinking mode is invalid")

    def max_attempts(self) -> int:
        """One initial attempt plus the configured repair and throttle credits."""

        return min(1 + self.repair_credits + self.throttle_credits, 8)

    def output_token_limit(self, stage: str) -> int:
        """Return the configured ceiling for one stage, or the global fallback."""

        for name, limit in self.stage_output_token_ceilings:
            if name == stage:
                return limit
        return self.output_token_ceiling

    def fingerprint(self) -> str:
        return hashlib.sha256(
            canonical_json_bytes(
                {
                    "backend": self.backend,
                    "endpoint": self.endpoint_fingerprint or self.backend,
                    "model": self.model,
                    "input_token_ceiling": self.input_token_ceiling,
                    "output_token_ceiling": self.output_token_ceiling,
                    "stage_output_token_ceilings": [
                        [stage, limit] for stage, limit in self.stage_output_token_ceilings
                    ],
                    "thinking_mode": self.thinking_mode,
                    "max_response_bytes": self.max_response_bytes,
                    "contract": CONTRACT_VERSION,
                    "spec": SPEC_VERSION,
                }
            )
        ).hexdigest()

    def to_payload(self) -> dict[str, object]:
        """Serialize non-secret policy fields for durable run binding."""

        return {
            "backend": self.backend,
            "model": self.model,
            "input_token_ceiling": self.input_token_ceiling,
            "output_token_ceiling": self.output_token_ceiling,
            "stage_output_token_ceilings": {
                stage: limit for stage, limit in self.stage_output_token_ceilings
            },
            "thinking_mode": self.thinking_mode,
            "stage_timeout_seconds": str(self.stage_timeout_seconds),
            "request_limit_per_minute": self.request_limit_per_minute,
            "token_limit_per_minute": self.token_limit_per_minute,
            "repair_credits": self.repair_credits,
            "throttle_credits": self.throttle_credits,
            "max_response_bytes": self.max_response_bytes,
            "endpoint_fingerprint": self.endpoint_fingerprint,
            "input_price_usd_per_million": (
                None
                if self.input_price_usd_per_million is None
                else str(self.input_price_usd_per_million)
            ),
            "output_price_usd_per_million": (
                None
                if self.output_price_usd_per_million is None
                else str(self.output_price_usd_per_million)
            ),
        }

    def to_json(self) -> str:
        return canonical_json_bytes(self.to_payload()).decode("utf-8")

    @classmethod
    def from_payload(cls, payload: Mapping[str, object]) -> GenerationPolicy:
        try:
            return cls(
                backend=_required_str(payload, "backend"),
                model=_required_str(payload, "model"),
                input_token_ceiling=_required_int(payload, "input_token_ceiling"),
                output_token_ceiling=_required_int(payload, "output_token_ceiling"),
                stage_timeout_seconds=_required_float(payload, "stage_timeout_seconds"),
                request_limit_per_minute=_required_int(payload, "request_limit_per_minute"),
                token_limit_per_minute=_required_int(payload, "token_limit_per_minute"),
                repair_credits=_required_int(payload, "repair_credits"),
                throttle_credits=_required_int(payload, "throttle_credits"),
                input_price_usd_per_million=_optional_decimal(
                    payload.get("input_price_usd_per_million")
                ),
                output_price_usd_per_million=_optional_decimal(
                    payload.get("output_price_usd_per_million")
                ),
                max_response_bytes=_required_int(payload, "max_response_bytes"),
                endpoint_fingerprint=_optional_str(payload.get("endpoint_fingerprint")) or "",
                stage_output_token_ceilings=_stage_output_token_ceilings(
                    payload.get("stage_output_token_ceilings")
                ),
                thinking_mode=_thinking_mode(payload.get("thinking_mode")),
            )
        except (KeyError, TypeError, ValueError):
            raise ValueError("generation policy payload is invalid") from None

    def estimate_cost(
        self,
        input_tokens: int | None,
        output_tokens: int | None,
    ) -> Decimal | None:
        if (
            input_tokens is None
            or output_tokens is None
            or self.input_price_usd_per_million is None
            or self.output_price_usd_per_million is None
        ):
            return None
        try:
            cost = (
                Decimal(input_tokens) * self.input_price_usd_per_million
                + Decimal(output_tokens) * self.output_price_usd_per_million
            ) / Decimal(1_000_000)
        except InvalidOperation:
            return None
        exponent = cost.as_tuple().exponent
        if not isinstance(exponent, int):
            return None
        return cost.quantize(Decimal("0.000001")) if exponent >= -6 else cost


@dataclass(frozen=True, slots=True)
class GenerationContext:
    """Everything needed to produce one identity-stable structured effect."""

    request: StartWorkflow
    stage: Stage
    spec: StageSpec
    effect_key: str
    storyboard_sha256: str
    upstream: tuple[UpstreamRef, ...]
    binding: GenerationBinding
    policy: GenerationPolicy
    stage_input: StageInput | None = None
    upstream_digests: tuple[str, ...] = ()
    unit: GenerationUnit | None = None


@dataclass(frozen=True, slots=True)
class StructuredOutcome:
    """One validated output plus the receipt marker and its disposition."""

    output: BaseModel
    marker: dict[str, object]
    disposition: Literal["completed", "cache_hit", "recovered"]
    attempts: int
    cache_key: str
    cache_lookup_ms: int | None = None
    records: tuple[AttemptRecord, ...] = field(default=())


def compute_cache_key(context: GenerationContext) -> str:
    """Hash only identity-relevant, non-secret inputs."""

    stage_input = context.stage_input
    if stage_input is None:
        raise ValueError("generation context has no stage input")
    if context.unit is not None:
        if context.unit.kind == "concept_brief":
            namespace = CONCEPT_CACHE_NAMESPACE
        elif context.unit.kind == "direction_page":
            namespace = DIRECTION_CACHE_NAMESPACE
        else:
            namespace = STORY_PLAN_CACHE_NAMESPACE
        payload = {
            "namespace": namespace,
            "contract_version": CONTRACT_VERSION,
            "stage": context.stage,
            "unit_kind": context.unit.kind,
            "project_id": str(context.request.project_id),
            "chapter_id": str(context.request.chapter_id),
            # Only the exact local bytes and projected facts affect reuse. Whole
            # source digests, run/revision ids, positions, and page caps must not.
            "unit_source_digest": context.unit.source_digest,
            "context_digest": stage_input.digest,
            "input_digests": list(context.unit.input_digests),
            "prompt_sha256": _messages_digest(stage_input.messages),
            "template_version": context.spec.template_version,
            "spec_version": SPEC_VERSION,
            "schema_digest": context.spec.schema_digest(),
            "policy": {
                "backend": context.policy.backend,
                "model": context.policy.model,
                "output_token_ceiling": context.policy.output_token_ceiling,
                "max_response_bytes": context.policy.max_response_bytes,
                "fingerprint": context.policy.fingerprint(),
            },
        }
        return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()
    payload = {
        "namespace": GENERATION_NAMESPACE,
        "contract_version": CONTRACT_VERSION,
        "stage": context.stage,
        "project_id": str(context.request.project_id),
        "chapter_id": str(context.request.chapter_id),
        "revision_id": str(context.request.revision_id),
        "source": {
            "kind": context.binding.source_kind,
            "sha256": context.binding.source_sha256,
        },
        "context_digest": stage_input.digest,
        # Only normalized upstream body digests affect reuse; run-specific
        # receipt identities must not leak into the cross-run cache key.
        "upstream": list(context.upstream_digests),
        "prompt_sha256": _messages_digest(stage_input.messages),
        "template_version": context.spec.template_version,
        "spec_version": SPEC_VERSION,
        "schema_digest": context.spec.schema_digest(),
        "policy": {
            "backend": context.policy.backend,
            "model": context.policy.model,
            "output_token_ceiling": context.policy.output_token_ceiling,
            "max_response_bytes": context.policy.max_response_bytes,
            "fingerprint": context.policy.fingerprint(),
        },
    }
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def _messages_digest(messages: Iterable[ChatMessage]) -> str:
    payload = [{"role": message.role, "content": message.content} for message in messages]
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def strict_json_object(text: str) -> dict[str, object]:
    """Parse exactly one JSON object, rejecting duplicates and non-finite numbers."""

    def pairs(items: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def constant(value: str) -> object:
        raise ValueError(f"non-finite JSON constant: {value}")

    def number(value: str) -> float:
        decoded = float(value)
        if not math.isfinite(decoded):
            raise ValueError("non-finite JSON number")
        return decoded

    try:
        decoded = json.loads(
            text, object_pairs_hook=pairs, parse_constant=constant, parse_float=number
        )
    except (TypeError, ValueError, RecursionError):
        raise StageValidationError("invalid_json") from None
    if not isinstance(decoded, dict):
        raise StageValidationError("invalid_json_object")
    return decoded


class StructuredGenerationGateway:
    """Validated, cached, retry-bounded structured generation."""

    def __init__(
        self,
        store: GenerationStore,
        provider: StructuredLLMProvider,
        policy: GenerationPolicy,
        *,
        wall_clock: Callable[[], float] = time.time,
        monotonic_clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._store = store
        self._provider = provider
        self._policy = policy
        self._wall = wall_clock
        self._monotonic = monotonic_clock
        self._sleep = sleep

    @property
    def policy(self) -> GenerationPolicy:
        return self._policy

    def generate(
        self,
        context: GenerationContext,
        execution: ExecutionControl | None = None,
    ) -> StructuredOutcome:
        cache_key = compute_cache_key(context)
        if context.unit is not None:
            self._store.register_unit(
                GenerationUnitRecord(
                    run_id=context.request.run_id,
                    graph_stage=context.stage,
                    slot=context.unit.slot,
                    kind=context.unit.kind,
                    effect_key=context.effect_key,
                    cache_key=cache_key,
                    input_digest=context.unit.input_digest,
                    source_digest=context.unit.source_digest,
                    spec_digest=context.unit.spec_digest,
                    input_digests=context.unit.input_digests,
                    coordinates=context.unit.coordinates,
                )
            )
        existing = self._store.get_result(context.effect_key)
        if existing is not None:
            return self._recover(context, existing, cache_key)

        records = self._resumable_attempts(context.effect_key)
        if not records:
            lookup_started = self._monotonic()
            cached = self._store.get_cache(cache_key)
            if cached is not None:
                lookup_ms = int(round((self._monotonic() - lookup_started) * 1000))
                return self._from_cache(context, cached, cache_key, lookup_ms=lookup_ms)

        if context.stage_input is None:
            raise GenerationInputError("generation context has no stage input")

        output_limit = self._policy.output_token_limit(context.stage)
        control = execution if execution is not None else ExecutionControl()
        deadline = self._deadline(context, records, control)
        control = replace(control, deadline=deadline)
        attempt_number = len(records) + 1
        last = records[-1] if records else None
        repair_used = sum(1 for row in records if row.retry_reason == "repair")
        throttle_used = sum(1 for row in records if row.retry_reason == "throttle")
        has_invalid = any(row.outcome == "invalid" for row in records)
        variant: Literal["primary", "repair"] = "repair" if has_invalid else "primary"
        retry_reason: Literal["repair", "throttle"] | None = None

        if last is not None and last.outcome == "invalid":
            if repair_used >= self._policy.repair_credits:
                raise self._exhausted(context, records, "structured repair budget is exhausted")
            variant = "repair"
            retry_reason = "repair"
        elif last is not None and last.outcome == "rate_limited":
            if throttle_used >= self._policy.throttle_credits:
                raise ProviderRateLimitedError(None)
            retry_reason = "throttle"
            variant = "repair" if has_invalid else "primary"
        elif has_invalid:
            if repair_used >= self._policy.repair_credits:
                raise self._exhausted(context, records, "structured repair budget is exhausted")
            retry_reason = "repair"

        hint = self._last_hint(context, records) if variant == "repair" else None
        if last is not None and last.not_before is not None:
            self._sleep_until(last.not_before, control)

        while True:
            if attempt_number > self._policy.max_attempts():
                raise StructuredOutputExhaustedError("structured attempt budget is exhausted")
            if control.cancelled():
                raise ProviderCancelledError(possibly_sent=False)
            messages, estimate = self._messages(context, hint, attempt_number, variant)
            self._admit(context, estimate, output_limit, deadline, control)

            record = AttemptRecord(
                effect_key=context.effect_key,
                attempt_number=attempt_number,
                run_id=context.request.run_id,
                stage=context.stage,
                variant=variant,
                retry_reason=retry_reason,
                request_sha256=_messages_digest(messages),
                reserved_input_tokens=estimate,
                reserved_output_tokens=output_limit,
                started_at=_iso(self._wall()),
                deadline_at=_iso(self._wall() + max(0.0, deadline - self._monotonic())),
                input_token_ceiling=self._policy.input_token_ceiling,
            )
            try:
                reserved = self._store.reserve_attempt(
                    record,
                    request_limit=self._policy.request_limit_per_minute,
                    token_limit=self._policy.token_limit_per_minute,
                    window_start=_iso(self._wall() - RATE_WINDOW_SECONDS),
                    window_seconds=RATE_WINDOW_SECONDS,
                    now=self._wall(),
                )
            except ProviderRateLimitedError as error:
                # A concurrent writer won the last slot between admission and
                # reservation. Re-evaluate rather than overbooking.
                wait = 0.05 if error.retry_after_seconds is None else error.retry_after_seconds
                if wait >= max(0.0, deadline - self._monotonic()):
                    raise
                self._wait(wait, control)
                continue
            if control.cancelled():
                self._store.finish_attempt(
                    _finish(
                        reserved,
                        "cancelled",
                        policy=self._policy,
                        now=self._wall(),
                        error_code=ProviderCancelledError.code,
                    )
                )
                raise ProviderCancelledError(possibly_sent=False)
            request = StructuredLLMRequest(
                messages=messages,
                model=self._policy.model,
                max_output_tokens=output_limit,
            )
            _LOGGER.debug(
                "generation attempt started",
                extra={
                    "event": "generation_attempt_started",
                    "run_id": str(context.request.run_id),
                    "stage": context.stage,
                    "attempt": attempt_number,
                    "variant": variant,
                },
            )
            try:
                result = self._provider.generate_structured(request, control)
                if control.cancelled():
                    raise ProviderCancelledError(possibly_sent=True)
                if control.expired(self._monotonic()):
                    raise ProviderAmbiguousError("provider outcome is ambiguous")
            except ProviderRateLimitedError as error:
                retry_at = self._retry_time(error)
                self._store.finish_attempt(
                    _finish(
                        reserved,
                        "rate_limited",
                        policy=self._policy,
                        now=self._wall(),
                        error_code=error.code,
                        not_before=retry_at,
                    )
                )
                if throttle_used >= self._policy.throttle_credits or not self._within(
                    retry_at, deadline
                ):
                    raise ProviderRateLimitedError(error.retry_after_seconds) from None
                throttle_used += 1
                retry_reason = "throttle"
                self._sleep_until(retry_at, control)
                attempt_number += 1
                continue
            except ProviderCancelledError as error:
                outcome = "ambiguous" if error.possibly_sent else "cancelled"
                self._store.finish_attempt(
                    _finish(
                        reserved,
                        outcome,
                        policy=self._policy,
                        now=self._wall(),
                        error_code=error.code,
                    )
                )
                raise
            except ProviderDeadlineError as error:
                self._store.finish_attempt(
                    _finish(
                        reserved,
                        "deadline",
                        policy=self._policy,
                        now=self._wall(),
                        error_code=error.code,
                    )
                )
                raise
            except ProviderAmbiguousError as error:
                self._store.finish_attempt(
                    _finish(
                        reserved,
                        "ambiguous",
                        policy=self._policy,
                        now=self._wall(),
                        error_code=error.code,
                    )
                )
                raise
            except NemuError as error:
                self._store.finish_attempt(
                    _finish(
                        reserved,
                        "failed",
                        policy=self._policy,
                        now=self._wall(),
                        error_code=error.code,
                    )
                )
                raise

            if (
                result.usage.input_tokens is not None
                and result.usage.input_tokens > self._policy.input_token_ceiling
            ) or (
                result.usage.output_tokens is not None and result.usage.output_tokens > output_limit
            ):
                _LOGGER.warning(
                    "provider usage exceeded a configured ceiling",
                    extra={
                        "event": "generation_usage_exceeded",
                        "run_id": str(context.request.run_id),
                        "stage": context.stage,
                    },
                )
            if result.finish_reason in {"content_filter", "tool_calls"}:
                self._store.finish_attempt(
                    _finish(
                        reserved,
                        "failed",
                        policy=self._policy,
                        now=self._wall(),
                        error_code=ProviderRejectedError.code,
                        result=result,
                    )
                )
                raise ProviderRejectedError("provider returned an unsupported finish reason")
            try:
                output = self._validate(context, result, messages)
                marker = self._marker(context, output, cache_key, disposition="completed")
            except StageValidationError as error:
                self._store.finish_attempt(
                    _finish(
                        reserved,
                        "invalid",
                        policy=self._policy,
                        now=self._wall(),
                        error_code=error.validation_class,
                        result=result,
                    )
                )
                finding = self._finding_record(error)
                if context.unit is not None:
                    self._store.record_unit_findings(context.effect_key, attempt_number, (finding,))
                _LOGGER.warning(
                    "generation output invalid",
                    extra={
                        "event": "generation_output_invalid",
                        "run_id": str(context.request.run_id),
                        "stage": context.stage,
                        "error_code": error.validation_class,
                        "schema": error.schema_name,
                        "field_path": error.field_path,
                        "category": error.error_category,
                        "expected": error.expected,
                    },
                )
                if error.validation_class == "output_truncated":
                    # The same prompt cannot fit into the same configured output
                    # limit, so a repair attempt would only repeat a known failure.
                    raise StructuredOutputExhaustedError(
                        "structured output was truncated at the configured token limit",
                        findings=(finding,),
                    ) from None
                if repair_used >= self._policy.repair_credits:
                    raise StructuredOutputExhaustedError(
                        "structured repair budget is exhausted",
                        findings=(finding,),
                    ) from None
                repair_used += 1
                variant = "repair"
                retry_reason = "repair"
                hint = self._hint_from_error(error)
                attempt_number += 1
                continue

            if control.cancelled() or control.expired(self._monotonic()):
                cancelled = control.cancelled()
                interruption = (
                    ProviderCancelledError(possibly_sent=True)
                    if cancelled
                    else ProviderAmbiguousError("provider outcome is ambiguous")
                )
                self._store.finish_attempt(
                    _finish(
                        reserved,
                        "ambiguous",
                        policy=self._policy,
                        now=self._wall(),
                        error_code=interruption.code,
                    )
                )
                raise interruption
            self._commit_success(
                context,
                output,
                cache_key,
                _finish(
                    reserved,
                    "completed",
                    policy=self._policy,
                    now=self._wall(),
                    result=result,
                ),
            )
            _LOGGER.info(
                "generation stage completed",
                extra={
                    "event": "generation_stage_completed",
                    "run_id": str(context.request.run_id),
                    "stage": context.stage,
                    "attempts": attempt_number,
                },
            )
            return StructuredOutcome(
                output=output,
                marker=marker,
                disposition="completed",
                attempts=attempt_number,
                cache_key=cache_key,
                records=self._store.attempts(context.effect_key),
            )

    def recover(self, context: GenerationContext) -> StructuredOutcome | None:
        """Return a committed same-run result without needing live inputs."""

        existing = self._store.get_result(context.effect_key)
        if existing is None:
            self._resumable_attempts(context.effect_key)
            return None
        cache_key = existing.cache_key
        if context.unit is not None:
            if context.stage_input is None:
                raise StorageError("story plan recovery has no projection")
            cache_key = compute_cache_key(context)
            record = self._store.get_unit_by_effect_key(context.effect_key)
            if record is None:
                raise StorageError("story plan unit is not registered")
            if (
                record.kind != context.unit.kind
                or record.slot != context.unit.slot
                or record.input_digest != context.unit.input_digest
                or record.source_digest != context.unit.source_digest
                or record.spec_digest != context.unit.spec_digest
                or record.input_digests != context.unit.input_digests
            ):
                raise StorageError("story plan unit identity does not match")
            if record.cache_key != cache_key:
                raise StorageError("story plan unit cache identity does not match")
        return self._recover(context, existing, cache_key)

    def _resumable_attempts(self, effect_key: str) -> tuple[AttemptRecord, ...]:
        records = self._store.attempts(effect_key)
        if any(row.outcome in {"intent", "ambiguous"} for row in records):
            raise ProviderAmbiguousError("a dispatched generation attempt has no durable result")
        if not records or records[-1].outcome in {"invalid", "rate_limited"}:
            return records
        last = records[-1]
        if last.outcome == "cancelled":
            raise ProviderCancelledError(possibly_sent=False)
        error_type = {
            ProviderDeadlineError.code: ProviderDeadlineError,
            ProviderAuthError.code: ProviderAuthError,
            ProviderRejectedError.code: ProviderRejectedError,
            ProviderResponseError.code: ProviderResponseError,
            ProviderUnavailableError.code: ProviderUnavailableError,
            GenerationConfigError.code: GenerationConfigError,
            GenerationInputError.code: GenerationInputError,
        }.get(last.error_code or "", StorageError)
        raise error_type("generation attempt has a terminal outcome")

    def _exhausted(
        self,
        context: GenerationContext,
        records: tuple[AttemptRecord, ...],
        message: str,
    ) -> StructuredOutputExhaustedError:
        findings: tuple[dict[str, object], ...] = ()
        if context.unit is not None and records:
            last = records[-1]
            if last.outcome == "invalid":
                findings = self._store.unit_findings(context.effect_key, last.attempt_number)
        return StructuredOutputExhaustedError(message, findings=findings)

    def _validate_stored_output(self, context: GenerationContext, output: BaseModel) -> None:
        """Re-check a cached or recovered decision against its live projection."""

        if context.stage_input is None or context.spec.validate_normalized is None:
            return
        try:
            context.spec.validate_normalized(output, context.stage_input)
        except StageValidationError:
            raise StorageError("generation output does not match its projection") from None

    def _recover(
        self,
        context: GenerationContext,
        existing: GenerationResult,
        cache_key: str,
    ) -> StructuredOutcome:
        cache = self._store.get_cache(existing.cache_key)
        if cache is None:
            raise StorageError("generation result has no cache payload")
        if (
            cache.output_sha256 != existing.output_sha256
            or cache.schema_version != CONTRACT_VERSION
            or cache.contract_version != CONTRACT_VERSION
        ):
            raise StorageError("generation result digest does not match its cache")
        try:
            output = context.spec.output_model.model_validate(cache.decoded())
        except Exception:
            raise StorageError("generation cache record is corrupt") from None
        self._validate_stored_output(context, output)
        if (
            existing.cache_key != cache_key
            or existing.run_id != context.request.run_id
            or existing.stage != context.stage
        ):
            raise StorageError("generation result does not match its identity")
        # The reconstructed envelope must be byte-identical to a first success so
        # the recovered receipt matches the one a non-crash run would commit.
        records = self._store.attempts(context.effect_key)
        marker = self._marker(
            context, output, cache_key, disposition="completed" if records else "cache_hit"
        )
        _LOGGER.debug(
            "generation result recovered",
            extra={
                "event": "generation_result_recovered",
                "run_id": str(context.request.run_id),
                "stage": context.stage,
            },
        )
        return StructuredOutcome(
            output=output,
            marker=marker,
            disposition="recovered",
            attempts=0,
            cache_key=cache_key,
            records=records,
        )

    def _from_cache(
        self,
        context: GenerationContext,
        cached: GenerationCache,
        cache_key: str,
        *,
        lookup_ms: int,
    ) -> StructuredOutcome:
        if cached.schema_version != CONTRACT_VERSION or cached.contract_version != CONTRACT_VERSION:
            raise StorageError("generation cache contract is unsupported")
        try:
            output = context.spec.output_model.model_validate(cached.decoded())
        except Exception:
            raise StorageError("generation cache record is corrupt") from None
        self._validate_stored_output(context, output)
        marker = self._marker(context, output, cache_key, disposition="cache_hit")
        self._store.put_result(
            GenerationResult(
                effect_key=context.effect_key,
                run_id=context.request.run_id,
                stage=context.stage,
                cache_key=cache_key,
                output_sha256=cached.output_sha256,
                cache_lookup_ms=lookup_ms,
                elapsed_ms=lookup_ms,
            )
        )
        _LOGGER.info(
            "generation cache reused",
            extra={
                "event": "generation_cache_reused",
                "run_id": str(context.request.run_id),
                "stage": context.stage,
            },
        )
        return StructuredOutcome(
            output=output,
            marker=marker,
            disposition="cache_hit",
            attempts=0,
            cache_key=cache_key,
            cache_lookup_ms=lookup_ms,
        )

    def _validate(
        self,
        context: GenerationContext,
        result: StructuredLLMResult,
        messages: tuple[ChatMessage, ...],
    ) -> BaseModel:
        del messages
        stage_input = context.stage_input
        if stage_input is None:
            raise StageValidationError("missing_stage_input")
        if result.finish_reason == "length":
            raise StageValidationError("output_truncated")
        schema_name = context.spec.draft_model.__name__
        try:
            decoded = strict_json_object(result.text)
        except StageValidationError as error:
            error.schema_name = schema_name
            error.error_category = "json"
            raise
        version = decoded.get("schema_version")
        if type(version) is not int:
            raise StageValidationError(
                "schema_mismatch",
                schema_name=schema_name,
                field_path="schema_version",
                error_category="missing" if "schema_version" not in decoded else "type",
                expected="integer 1",
            )
        if version != 1:
            raise StageValidationError(
                "schema_mismatch",
                schema_name=schema_name,
                field_path="schema_version",
                error_category="enum",
                expected="1",
            )
        try:
            draft = context.spec.draft_model.model_validate(decoded)
        except PydanticValidationError as error:
            raise stage_validation_error_from_pydantic(
                error,
                schema_name=schema_name,
            ) from None
        except Exception:
            raise StageValidationError(
                "schema_mismatch",
                schema_name=schema_name,
                error_category="model",
            ) from None
        try:
            normalized = context.spec.normalize(draft, stage_input)
        except StageValidationError as error:
            if error.schema_name is None:
                error.schema_name = schema_name
            if error.error_category is None:
                error.error_category = "semantic"
            raise
        except Exception:
            raise StageValidationError(
                "contract_violation",
                schema_name=schema_name,
                error_category="normalize",
            ) from None
        try:
            return context.spec.output_model.model_validate(normalized.model_dump(mode="json"))
        except Exception:
            raise StageValidationError(
                "contract_violation",
                schema_name=context.spec.output_model.__name__,
                error_category="output_model",
            ) from None

    def _finding_record(self, error: StageValidationError) -> dict[str, object]:
        record: dict[str, object] = {
            "code": error.validation_class,
            "local_event_ids": list(error.event_ids),
        }
        if error.schema_name is not None:
            record["schema"] = error.schema_name
        if error.field_path is not None:
            record["field_path"] = error.field_path
        if error.error_category is not None:
            record["category"] = error.error_category
        if error.expected is not None:
            record["expected"] = error.expected
        if error.panel_index is not None:
            record["panel_index"] = error.panel_index
        if error.region_ordinal is not None:
            record["region_ordinal"] = error.region_ordinal
        if error.text_alias is not None:
            record["text_alias"] = error.text_alias
        if error.invariant is not None:
            record["invariant"] = error.invariant
        if error.expected_beat_range is not None:
            record["expected_beat_range"] = list(error.expected_beat_range)
        if error.actual_beat_aliases is not None:
            record["actual_beat_aliases"] = list(error.actual_beat_aliases)
        if error.segment_alias is not None:
            record["segment_alias"] = error.segment_alias
        if error.scene_alias is not None:
            record["scene_alias"] = error.scene_alias
        if error.page_number is not None:
            record["page_number"] = error.page_number
        if error.actual is not None:
            record["actual"] = error.actual
        if error.subject_alias is not None:
            record["subject_alias"] = error.subject_alias
        if error.target_alias is not None:
            record["target_alias"] = error.target_alias
        if error.expected_relationship is not None:
            record["expected_relationship"] = error.expected_relationship
        if error.actual_relationship is not None:
            record["actual_relationship"] = error.actual_relationship
        return record

    def _marker(
        self,
        context: GenerationContext,
        output: BaseModel,
        cache_key: str,
        *,
        disposition: str,
    ) -> dict[str, object]:
        header = _json_value(output)
        output_sha256 = hashlib.sha256(canonical_json_bytes(header)).hexdigest()
        marker: dict[str, object] = {
            "schema_version": 2,
            "kind": "structured_v1",
            "stage": context.stage,
            "run_id": str(context.request.run_id),
            "project_id": str(context.request.project_id),
            "chapter_id": str(context.request.chapter_id),
            "revision_id": str(context.request.revision_id),
            "storyboard_sha256": context.storyboard_sha256,
            "upstream": [str(ref.artifact_id) for ref in context.upstream],
            "output": header,
            "generation": {
                "contract_version": CONTRACT_VERSION,
                "cache_key": cache_key,
                "output_sha256": output_sha256,
                "disposition": disposition,
            },
        }
        if len(encode_effect_payload(marker)) > MAX_EFFECT_PAYLOAD_BYTES:
            raise StageValidationError("envelope_too_large")
        return marker

    def _commit_success(
        self,
        context: GenerationContext,
        output: BaseModel,
        cache_key: str,
        attempt: AttemptRecord,
    ) -> None:
        body = _json_value(output)
        payload = canonical_json_bytes(body)
        digest = hashlib.sha256(payload).hexdigest()
        self._store.commit_generation(
            attempt,
            GenerationCache(
                cache_key=cache_key,
                schema_version=CONTRACT_VERSION,
                contract_version=CONTRACT_VERSION,
                output_sha256=digest,
                payload=payload,
            ),
            GenerationResult(
                effect_key=context.effect_key,
                run_id=context.request.run_id,
                stage=context.stage,
                cache_key=cache_key,
                output_sha256=digest,
                elapsed_ms=self._stage_elapsed_ms(context.effect_key),
            ),
        )

    def _stage_elapsed_ms(self, effect_key: str) -> int | None:
        started = self._store.get_stage_start(effect_key)
        if started is None:
            return None
        try:
            opened_at = datetime.fromisoformat(started.started_at).timestamp()
        except (ValueError, OSError, OverflowError):
            return None
        return max(0, int(round((self._wall() - opened_at) * 1000)))

    def _messages(
        self,
        context: GenerationContext,
        hint: Mapping[str, object] | None,
        attempt_number: int,
        variant: str,
    ) -> tuple[tuple[ChatMessage, ...], int]:
        stage_input = context.stage_input
        if stage_input is None:
            raise GenerationInputError("generation context has no stage input")
        messages = list(stage_input.messages)
        if variant == "repair" and hint is not None:
            content = json.dumps(
                {
                    "repair": hint,
                    "instruction": REPAIR_INSTRUCTION,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
            messages.append(ChatMessage(role="user", content=content))
        rendered = tuple(messages)
        estimate = estimate_input_tokens(rendered)
        if estimate > self._policy.input_token_ceiling:
            raise GenerationInputError("stage input exceeds the configured token budget")
        if attempt_number > self._policy.max_attempts():
            raise StructuredOutputExhaustedError("structured attempt budget is exhausted")
        return rendered, estimate

    @staticmethod
    def _hint_from_error(error: StageValidationError) -> dict[str, object]:
        hint: dict[str, object] = {"validation_class": error.validation_class}
        fields: tuple[tuple[str, object], ...] = (
            ("category", error.error_category),
            ("field_path", error.field_path),
            ("panel_index", error.panel_index),
            ("region_ordinal", error.region_ordinal),
            ("text_alias", error.text_alias),
            (
                "expected_beat_range",
                None if error.expected_beat_range is None else list(error.expected_beat_range),
            ),
            (
                "actual_beat_aliases",
                None if error.actual_beat_aliases is None else list(error.actual_beat_aliases),
            ),
            ("segment_alias", error.segment_alias),
            ("invariant", error.invariant),
            ("page_number", error.page_number),
            ("actual", error.actual),
            ("subject_alias", error.subject_alias),
            ("target_alias", error.target_alias),
            ("expected_relationship", error.expected_relationship),
            ("actual_relationship", error.actual_relationship),
        )
        for key, value in fields:
            if value is not None:
                hint[key] = value
        return hint

    @staticmethod
    def _hint_from_finding(
        finding: Mapping[str, object],
        *,
        fallback: str,
    ) -> dict[str, object]:
        hint: dict[str, object] = {
            "validation_class": str(finding.get("code", fallback)),
        }
        for key in (
            "category",
            "field_path",
            "panel_index",
            "region_ordinal",
            "text_alias",
            "expected_beat_range",
            "actual_beat_aliases",
            "segment_alias",
            "invariant",
            "page_number",
            "actual",
            "subject_alias",
            "target_alias",
            "expected_relationship",
            "actual_relationship",
        ):
            value = finding.get(key)
            if value is not None:
                hint[key] = value
        return hint

    def _last_hint(
        self,
        context: GenerationContext,
        records: tuple[AttemptRecord, ...],
    ) -> dict[str, object] | None:
        for record in reversed(records):
            if record.outcome != "invalid" or record.error_code is None:
                continue
            if context.unit is not None:
                findings = self._store.unit_findings(
                    context.effect_key,
                    record.attempt_number,
                )
                if findings:
                    return self._hint_from_finding(findings[0], fallback=record.error_code)
            return {"validation_class": record.error_code}
        return None

    def _admit(
        self,
        context: GenerationContext,
        estimate: int,
        output_limit: int,
        deadline: float,
        execution: ExecutionControl,
    ) -> None:
        while True:
            if execution.cancelled():
                raise ProviderCancelledError(possibly_sent=False)
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise ProviderDeadlineError("generation deadline elapsed")
            now = self._wall()
            since = _iso(now - RATE_WINDOW_SECONDS)
            recent = self._store.recent_attempts(since)
            requests = len(recent) + 1
            tokens = (
                sum(row.reserved_input_tokens + row.reserved_output_tokens for row in recent)
                + estimate
                + output_limit
            )
            if requests <= self._policy.request_limit_per_minute and (
                tokens <= self._policy.token_limit_per_minute
            ):
                return
            _LOGGER.warning(
                "generation rate admission delayed",
                extra={
                    "event": "generation_rate_delayed",
                    "run_id": str(context.request.run_id),
                    "stage": context.stage,
                },
            )
            for row in recent:
                requests -= 1
                tokens -= row.reserved_input_tokens + row.reserved_output_tokens
                if requests <= self._policy.request_limit_per_minute and (
                    tokens <= self._policy.token_limit_per_minute
                ):
                    eligible_at = self._wall_timestamp(row.started_at) + RATE_WINDOW_SECONDS
                    wait = max(0.0, eligible_at - now) + 0.001
                    if wait >= remaining:
                        raise ProviderRateLimitedError(wait)
                    self._wait(wait, execution)
                    break
            else:
                raise ProviderRateLimitedError(None)

    def _deadline(
        self,
        context: GenerationContext,
        records: tuple[AttemptRecord, ...],
        execution: ExecutionControl,
    ) -> float:
        now = self._monotonic()
        wall_now = self._wall()
        deadline = now + self._policy.stage_timeout_seconds
        started = self._store.get_stage_start(context.effect_key)
        if started is not None:
            if (started.run_id, started.stage) != (context.request.run_id, context.stage):
                raise StorageError("generation stage start does not match its identity")
            opened_at = self._wall_timestamp(started.started_at)
            expires_at = self._wall_timestamp(started.deadline_at)
            if expires_at <= opened_at or wall_now < opened_at:
                raise ProviderDeadlineError("generation clock moved backward or expiry is invalid")
            for record in records:
                if self._wall_timestamp(record.started_at) < opened_at:
                    raise ProviderDeadlineError("generation stage progress moved backward")
                if (
                    record.finished_at is not None
                    and self._wall_timestamp(record.finished_at) < opened_at
                ):
                    raise ProviderDeadlineError("generation stage progress moved backward")
            deadline = min(deadline, now + (expires_at - wall_now))
        if records and records[0].deadline_at is not None:
            last = records[-1]
            if wall_now < self._wall_timestamp(last.finished_at or last.started_at):
                raise ProviderDeadlineError("generation clock moved backward")
            deadline = min(
                deadline, now + (self._wall_timestamp(records[0].deadline_at) - wall_now)
            )
        if execution.deadline is not None:
            deadline = min(deadline, execution.deadline)
        if deadline <= now:
            raise ProviderDeadlineError("generation deadline elapsed")
        if started is None:
            self._store.start_stage(
                GenerationStageStart(
                    effect_key=context.effect_key,
                    run_id=context.request.run_id,
                    stage=context.stage,
                    started_at=_iso(wall_now),
                    deadline_at=_iso(wall_now + (deadline - now)),
                    unit_slot=0 if context.unit is None else context.unit.slot,
                )
            )
        return deadline

    @staticmethod
    def _wall_timestamp(value: str) -> float:
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                raise ValueError
            return parsed.timestamp()
        except (ValueError, OSError, OverflowError):
            raise ProviderDeadlineError("generation deadline is invalid") from None

    def _retry_time(self, error: ProviderRateLimitedError) -> str:
        wait = error.retry_after_seconds
        if wait is None:
            wait = 1.0
        return _iso(self._wall() + wait)

    def _within(self, retry_at: str, deadline: float) -> bool:
        try:
            retry_wall = datetime.fromisoformat(retry_at).timestamp()
        except ValueError:
            return False
        remaining = retry_wall - self._wall()
        return remaining <= max(0.0, deadline - self._monotonic())

    def _sleep_until(self, retry_at: str, execution: ExecutionControl) -> None:
        wait = self._wall_timestamp(retry_at) - self._wall()
        remaining = execution.remaining(self._monotonic())
        if wait > 0:
            if remaining is not None and wait >= remaining:
                raise ProviderRateLimitedError(wait)
            self._wait(wait, execution)

    def _wait(self, seconds: float, execution: ExecutionControl) -> None:
        if execution.cancelled():
            raise ProviderCancelledError(possibly_sent=False)
        if self._sleep is None:
            execution.cancellation.wait(seconds)
        else:
            self._sleep(seconds)
        if execution.cancelled():
            raise ProviderCancelledError(possibly_sent=False)


def _finish(
    record: AttemptRecord,
    outcome: str,
    *,
    policy: GenerationPolicy,
    now: float,
    error_code: str | None = None,
    result: StructuredLLMResult | None = None,
    not_before: str | None = None,
) -> AttemptRecord:
    usage = result.usage if result is not None else None
    input_tokens = None if usage is None else usage.input_tokens
    output_tokens = None if usage is None else usage.output_tokens
    return AttemptRecord(
        effect_key=record.effect_key,
        attempt_number=record.attempt_number,
        run_id=record.run_id,
        stage=record.stage,
        variant=record.variant,
        retry_reason=record.retry_reason,
        request_sha256=record.request_sha256,
        reserved_input_tokens=record.reserved_input_tokens,
        reserved_output_tokens=record.reserved_output_tokens,
        started_at=record.started_at,
        outcome=outcome,
        deadline_at=record.deadline_at,
        not_before=not_before,
        latency_ms=None if result is None else result.latency_ms,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=None if usage is None else usage.total_tokens,
        estimated_cost_usd=policy.estimate_cost(input_tokens, output_tokens),
        finished_at=_iso(now),
        error_code=error_code,
        input_token_ceiling=record.input_token_ceiling,
    )


def _json_value(model: BaseModel) -> dict[str, object]:
    return cast(dict[str, object], model.model_dump(mode="json"))


def _required_str(payload: Mapping[str, object], key: str) -> str:
    value = payload[key]
    if not isinstance(value, str):
        raise ValueError("policy field is invalid")
    return value


def _required_int(payload: Mapping[str, object], key: str) -> int:
    value = payload[key]
    if type(value) is int:
        return value
    if isinstance(value, str):
        return int(value)
    raise ValueError("policy field is invalid")


def _required_float(payload: Mapping[str, object], key: str) -> float:
    value = payload[key]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        return float(value)
    raise ValueError("policy field is invalid")


def _optional_decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("price is invalid") from None
    if not parsed.is_finite() or parsed < 0:
        raise ValueError("price is invalid")
    return parsed


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("policy text is invalid")
    return value


def _thinking_mode(value: object) -> ThinkingMode:
    if value is None:
        return "disabled"
    if value == "enabled":
        return "enabled"
    if value == "disabled":
        return "disabled"
    raise ValueError("thinking mode is invalid")


def _stage_output_token_ceilings(value: object) -> tuple[tuple[str, int], ...]:
    if value is None:
        return ()
    if isinstance(value, Mapping):
        items: list[tuple[object, object]] = list(value.items())
    elif isinstance(value, list):
        items = []
        for item in value:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise ValueError("stage output ceiling entry is invalid")
            items.append((item[0], item[1]))
    else:
        raise ValueError("stage output ceilings are invalid")
    parsed: list[tuple[str, int]] = []
    for stage, limit in items:
        if not isinstance(stage, str) or not stage or type(limit) is not int:
            raise ValueError("stage output ceiling entry is invalid")
        parsed.append((stage, limit))
    return tuple(parsed)


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, tz=UTC).isoformat()


__all__ = [
    "CONTRACT_VERSION",
    "GENERATION_NAMESPACE",
    "GenerationContext",
    "GenerationPolicy",
    "StructuredGenerationGateway",
    "StructuredOutcome",
    "compute_cache_key",
    "strict_json_object",
]
