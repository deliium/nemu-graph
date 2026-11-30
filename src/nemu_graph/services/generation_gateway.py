"""Bounded structured-generation orchestration.

The gateway owns validation, cache identity, repair/throttle credits, usage,
and accounting. Providers are injected and perform exactly one attempt.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Literal, cast

from pydantic import BaseModel

from nemu_graph.domain.execution import ExecutionControl
from nemu_graph.errors import (
    GenerationInputError,
    NemuError,
    ProviderAmbiguousError,
    ProviderCancelledError,
    ProviderDeadlineError,
    ProviderRateLimitedError,
    StorageError,
    StructuredOutputExhaustedError,
)
from nemu_graph.generation.models import (
    MAX_RESPONSE_BYTES,
    ChatMessage,
    StructuredLLMRequest,
    StructuredLLMResult,
)
from nemu_graph.generation.stages import (
    SPEC_VERSION,
    StageInput,
    StageSpec,
    StageValidationError,
    canonical_json_bytes,
    estimate_input_tokens,
)
from nemu_graph.services.ports import StructuredLLMProvider
from nemu_graph.services.workflow_effects import (
    MAX_EFFECT_PAYLOAD_BYTES,
    AttemptRecord,
    GenerationBinding,
    GenerationCache,
    GenerationResult,
    GenerationStore,
    Stage,
    StartWorkflow,
    UpstreamRef,
)

_LOGGER = logging.getLogger("nemu_graph.services.generation_gateway")

CONTRACT_VERSION = 1
GENERATION_NAMESPACE = "nemu-graph/structured-generation/v1"
RATE_WINDOW_SECONDS = 60.0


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

    def __post_init__(self) -> None:
        if self.repair_credits < 0 or self.throttle_credits < 0:
            raise ValueError("generation credits must be non-negative")
        if self.stage_timeout_seconds <= 0:
            raise ValueError("generation timeout must be positive")

    def max_attempts(self) -> int:
        """One initial attempt plus the configured repair and throttle credits."""

        return min(1 + self.repair_credits + self.throttle_credits, 8)

    def fingerprint(self) -> str:
        return hashlib.sha256(
            canonical_json_bytes(
                {
                    "backend": self.backend,
                    "endpoint": self.endpoint_fingerprint or self.backend,
                    "model": self.model,
                    "input_token_ceiling": self.input_token_ceiling,
                    "output_token_ceiling": self.output_token_ceiling,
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
        if not cost.is_finite():
            return None
        return cost.quantize(Decimal("0.000001"))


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

    try:
        decoded = json.loads(text, object_pairs_hook=pairs, parse_constant=constant)
    except (TypeError, ValueError):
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
        sleep: Callable[[float], None] = time.sleep,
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
        existing = self._store.get_result(context.effect_key)
        if existing is not None:
            return self._recover(context, existing, cache_key)

        lookup_started = self._monotonic()
        cached = self._store.get_cache(cache_key)
        if cached is not None:
            lookup_ms = int(round((self._monotonic() - lookup_started) * 1000))
            return self._from_cache(context, cached, cache_key, lookup_ms=lookup_ms)

        if context.stage_input is None:
            raise GenerationInputError("generation context has no stage input")

        records = self._store.attempts(context.effect_key)
        open_record = next((row for row in records if row.outcome == "intent"), None)
        if open_record is not None:
            raise ProviderAmbiguousError("a dispatched generation attempt has no durable result")

        control = execution if execution is not None else ExecutionControl()
        deadline = self._deadline(context, records, control)
        attempt_number = len(records) + 1
        last = records[-1] if records else None
        repair_used = sum(1 for row in records if row.retry_reason == "repair")
        throttle_used = sum(1 for row in records if row.retry_reason == "throttle")
        has_invalid = any(row.outcome == "invalid" for row in records)
        variant: Literal["primary", "repair"] = "repair" if has_invalid else "primary"
        retry_reason: Literal["repair", "throttle"] | None = None

        if last is not None and last.outcome == "invalid":
            if repair_used >= self._policy.repair_credits:
                raise StructuredOutputExhaustedError("structured repair budget is exhausted")
            variant = "repair"
            retry_reason = "repair"
        elif last is not None and last.outcome == "rate_limited":
            if throttle_used >= self._policy.throttle_credits:
                raise ProviderRateLimitedError(None)
            retry_reason = "throttle"
            variant = "repair" if has_invalid else "primary"
        elif has_invalid:
            if repair_used >= self._policy.repair_credits:
                raise StructuredOutputExhaustedError("structured repair budget is exhausted")
            retry_reason = "repair"

        hint = self._last_hint(records) if variant == "repair" else None
        if last is not None and last.not_before is not None:
            self._wait_until(last.not_before, deadline)

        while True:
            if attempt_number > self._policy.max_attempts():
                raise StructuredOutputExhaustedError("structured attempt budget is exhausted")
            if control.cancelled():
                raise ProviderCancelledError(possibly_sent=False)
            messages, estimate = self._messages(context, hint, attempt_number, variant)
            self._admit(context, estimate, deadline, control)

            record = AttemptRecord(
                effect_key=context.effect_key,
                attempt_number=attempt_number,
                run_id=context.request.run_id,
                stage=context.stage,
                variant=variant,
                retry_reason=retry_reason,
                request_sha256=_messages_digest(messages),
                reserved_input_tokens=estimate,
                reserved_output_tokens=self._policy.output_token_ceiling,
                started_at=_iso(self._wall()),
                deadline_at=_iso(self._wall() + max(0.0, deadline - self._monotonic())),
                input_token_ceiling=self._policy.input_token_ceiling,
            )
            reserved = self._store.reserve_attempt(record)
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
                max_output_tokens=self._policy.output_token_ceiling,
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
                _LOGGER.warning(
                    "generation output invalid",
                    extra={
                        "event": "generation_output_invalid",
                        "run_id": str(context.request.run_id),
                        "stage": context.stage,
                        "error_code": error.validation_class,
                    },
                )
                if repair_used >= self._policy.repair_credits:
                    raise StructuredOutputExhaustedError(
                        "structured repair budget is exhausted"
                    ) from None
                repair_used += 1
                variant = "repair"
                retry_reason = "repair"
                hint = error.validation_class
                attempt_number += 1
                continue

            self._commit_success(context, output, cache_key)
            self._store.finish_attempt(
                _finish(
                    reserved,
                    "completed",
                    policy=self._policy,
                    now=self._wall(),
                    result=result,
                )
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
            return None
        return self._recover(context, existing, existing.cache_key)

    def _recover(
        self,
        context: GenerationContext,
        existing: GenerationResult,
        cache_key: str,
    ) -> StructuredOutcome:
        cache = self._store.get_cache(existing.cache_key)
        if cache is None:
            raise StorageError("generation result has no cache payload")
        if cache.output_sha256 != existing.output_sha256:
            raise StorageError("generation result digest does not match its cache")
        try:
            output = context.spec.output_model.model_validate(cache.decoded())
        except Exception:
            raise StorageError("generation cache record is corrupt") from None
        if existing.cache_key != cache_key:
            raise StorageError("generation result does not match its identity")
        # The reconstructed envelope must be byte-identical to a first success so
        # the recovered receipt matches the one a non-crash run would commit.
        marker = self._marker(context, output, cache_key, disposition="completed")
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
            records=self._store.attempts(context.effect_key),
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
        marker = self._marker(context, output, cache_key, disposition="cache_hit")
        self._store.put_result(
            GenerationResult(
                effect_key=context.effect_key,
                run_id=context.request.run_id,
                stage=context.stage,
                cache_key=cache_key,
                output_sha256=cached.output_sha256,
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
        if result.finish_reason == "content_filter":
            raise StageValidationError("output_filtered")
        try:
            decoded = strict_json_object(result.text)
        except StageValidationError:
            raise
        try:
            draft = context.spec.draft_model.model_validate(decoded)
        except Exception:
            raise StageValidationError("schema_mismatch") from None
        try:
            normalized = context.spec.normalize(draft, stage_input)
        except StageValidationError:
            raise
        except Exception:
            raise StageValidationError("contract_violation") from None
        try:
            return context.spec.output_model.model_validate(normalized.model_dump(mode="json"))
        except Exception:
            raise StageValidationError("contract_violation") from None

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
        if len(canonical_json_bytes(marker)) > MAX_EFFECT_PAYLOAD_BYTES:
            raise StageValidationError("envelope_too_large")
        return marker

    def _commit_success(
        self,
        context: GenerationContext,
        output: BaseModel,
        cache_key: str,
    ) -> None:
        body = _json_value(output)
        payload = canonical_json_bytes(body)
        digest = hashlib.sha256(payload).hexdigest()
        self._store.put_cache(
            GenerationCache(
                cache_key=cache_key,
                schema_version=CONTRACT_VERSION,
                contract_version=CONTRACT_VERSION,
                output_sha256=digest,
                payload=payload,
            )
        )
        self._store.put_result(
            GenerationResult(
                effect_key=context.effect_key,
                run_id=context.request.run_id,
                stage=context.stage,
                cache_key=cache_key,
                output_sha256=digest,
            )
        )

    def _messages(
        self,
        context: GenerationContext,
        hint: str | None,
        attempt_number: int,
        variant: str,
    ) -> tuple[tuple[ChatMessage, ...], int]:
        stage_input = context.stage_input
        if stage_input is None:
            raise GenerationInputError("generation context has no stage input")
        messages = list(stage_input.messages)
        if variant == "repair" and hint is not None:
            messages.append(
                ChatMessage(
                    role="user",
                    content=(
                        '{"repair":{"validation_class":"'
                        f"{hint}"
                        '"},"instruction":"Return exactly one JSON object that '
                        'satisfies the supplied JSON Schema. Do not include prose."}'
                    ),
                )
            )
        rendered = tuple(messages)
        estimate = estimate_input_tokens(rendered)
        if estimate > self._policy.input_token_ceiling:
            raise GenerationInputError("stage input exceeds the configured token budget")
        if attempt_number > self._policy.max_attempts():
            raise StructuredOutputExhaustedError("structured attempt budget is exhausted")
        return rendered, estimate

    def _last_hint(self, records: tuple[AttemptRecord, ...]) -> str | None:
        for record in reversed(records):
            if record.outcome == "invalid" and record.error_code is not None:
                return record.error_code
        return None

    def _admit(
        self,
        context: GenerationContext,
        estimate: int,
        deadline: float,
        execution: ExecutionControl,
    ) -> None:
        for _ in range(2):
            if execution.cancelled():
                raise ProviderCancelledError(possibly_sent=False)
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise ProviderDeadlineError("generation deadline elapsed")
            since = _iso(self._wall() - RATE_WINDOW_SECONDS)
            recent = self._store.recent_attempts(since)
            requests = len(recent) + 1
            tokens = (
                sum(row.reserved_input_tokens + row.reserved_output_tokens for row in recent)
                + estimate
                + self._policy.output_token_ceiling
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
            if remaining <= RATE_WINDOW_SECONDS:
                raise ProviderRateLimitedError(RATE_WINDOW_SECONDS)
            # Sleep slightly past the window so the boundary attempt ages out.
            self._sleep(RATE_WINDOW_SECONDS + 0.05)
        raise ProviderRateLimitedError(RATE_WINDOW_SECONDS)

    def _deadline(
        self,
        context: GenerationContext,
        records: tuple[AttemptRecord, ...],
        execution: ExecutionControl,
    ) -> float:
        del context
        if execution.deadline is not None:
            return execution.deadline
        if records and records[0].deadline_at is not None:
            try:
                wall = datetime.fromisoformat(records[0].deadline_at).timestamp()
            except ValueError:
                raise ProviderDeadlineError("generation deadline is invalid") from None
            remaining = wall - self._wall()
            if remaining <= 0:
                raise ProviderDeadlineError("generation deadline elapsed")
            return self._monotonic() + remaining
        return self._monotonic() + self._policy.stage_timeout_seconds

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

    def _wait_until(self, retry_at: str, deadline: float) -> None:
        try:
            retry_wall = datetime.fromisoformat(retry_at).timestamp()
        except ValueError:
            raise ProviderRateLimitedError(None) from None
        remaining = retry_wall - self._wall()
        if remaining > 0:
            if remaining > max(0.0, deadline - self._monotonic()):
                raise ProviderRateLimitedError(remaining)
            self._sleep(remaining)

    def _sleep_until(self, retry_at: str, execution: ExecutionControl) -> None:
        try:
            remaining = datetime.fromisoformat(retry_at).timestamp() - self._wall()
        except ValueError:
            raise ProviderRateLimitedError(None) from None
        if remaining <= 0:
            return
        if execution.cancelled():
            raise ProviderCancelledError(possibly_sent=False)
        self._sleep(remaining)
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
