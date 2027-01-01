"""Bounded structured gateway: repair, throttle, cache, cost, and recovery."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from decimal import Decimal
from uuid import UUID

import pytest
import support

from nemu_graph.domain.execution import CancellationToken, ExecutionControl
from nemu_graph.errors import (
    ProviderAmbiguousError,
    ProviderCancelledError,
    ProviderDeadlineError,
    ProviderRateLimitedError,
    StorageError,
    StructuredOutputExhaustedError,
)
from nemu_graph.generation.models import (
    ChatMessage,
    StructuredLLMResult,
    TokenUsage,
)
from nemu_graph.generation.stages import (
    CONTINUITY_SPEC,
    NARRATIVE_PLAN_SPEC,
    SCRIPT_PARSE_SPEC,
    StageInput,
)
from nemu_graph.integrations.fixtures import FixtureLLMProvider
from nemu_graph.services.generation_gateway import (
    GenerationContext,
    GenerationPolicy,
    StructuredGenerationGateway,
    compute_cache_key,
)
from nemu_graph.services.workflow_effects import (
    AttemptRecord,
    GenerationBinding,
    GenerationCache,
    GenerationProgress,
    GenerationResult,
    GenerationStageStart,
)
from nemu_graph.services.workflow_runs import StartWorkflow

RUN_ID = UUID("d0000000-0000-4000-8000-000000000201")
OTHER_RUN = UUID("d0000000-0000-4000-8000-000000000202")


class MemoryGenerationStore:
    def __init__(self) -> None:
        self.bindings: dict[UUID, GenerationBinding] = {}
        self._attempts: dict[tuple[str, int], AttemptRecord] = {}
        self.cache: dict[str, GenerationCache] = {}
        self.results: dict[str, GenerationResult] = {}
        self.stage_starts: dict[str, GenerationStageStart] = {}

    def get_stage_start(self, effect_key: str) -> GenerationStageStart | None:
        return self.stage_starts.get(effect_key)

    def start_stage(self, record: GenerationStageStart) -> None:
        self.stage_starts[record.effect_key] = record

    def get_binding(self, run_id: UUID) -> GenerationBinding | None:
        return self.bindings.get(run_id)

    def bind(self, binding: GenerationBinding) -> GenerationBinding:
        existing = self.bindings.get(binding.run_id)
        if existing is not None and existing != binding:
            raise StorageError("binding conflict")
        self.bindings[binding.run_id] = binding
        return binding

    def get_cache(self, cache_key: str) -> GenerationCache | None:
        record = self.cache.get(cache_key)
        if (
            record is not None
            and hashlib.sha256(record.payload).hexdigest() != record.output_sha256
        ):
            raise StorageError("cache is corrupt")
        return record

    def put_cache(self, record: GenerationCache) -> GenerationCache:
        existing = self.cache.get(record.cache_key)
        if existing is not None and existing != record:
            raise StorageError("cache conflict")
        self.cache[record.cache_key] = record
        return record

    def get_result(self, effect_key: str) -> GenerationResult | None:
        return self.results.get(effect_key)

    def put_result(self, result: GenerationResult) -> GenerationResult:
        existing = self.results.get(result.effect_key)
        if existing is not None and existing != result:
            raise StorageError("result conflict")
        self.results[result.effect_key] = result
        return result

    def get_attempt(self, effect_key: str, attempt_number: int) -> AttemptRecord | None:
        return self._attempts.get((effect_key, attempt_number))

    def open_attempt(self, effect_key: str) -> AttemptRecord | None:
        for (key, _), record in sorted(self._attempts.items()):
            if key == effect_key and record.outcome == "intent":
                return record
        return None

    def attempts(self, effect_key: str) -> tuple[AttemptRecord, ...]:
        return tuple(
            record for (key, _), record in sorted(self._attempts.items()) if key == effect_key
        )

    def attempts_for_run(self, run_id: UUID) -> tuple[AttemptRecord, ...]:
        return tuple(record for record in self._attempts.values() if record.run_id == run_id)

    def results_for_run(self, run_id: UUID) -> tuple[GenerationResult, ...]:
        return tuple(result for result in self.results.values() if result.run_id == run_id)

    def reserve_attempt(
        self,
        record: AttemptRecord,
        *,
        request_limit: int | None = None,
        token_limit: int | None = None,
        window_start: str | None = None,
        window_seconds: float = 60.0,
        now: float | None = None,
    ) -> AttemptRecord:
        if request_limit is not None and token_limit is not None and window_start:
            recent = [row for row in self._attempts.values() if row.started_at >= window_start]
            tokens = (
                sum(row.reserved_input_tokens + row.reserved_output_tokens for row in recent)
                + record.reserved_input_tokens
                + record.reserved_output_tokens
            )
            if len(recent) + 1 > request_limit or tokens > token_limit:
                raise ProviderRateLimitedError(1.0)
        existing = self._attempts.get((record.effect_key, record.attempt_number))
        if existing is not None:
            raise StorageError("attempt conflict")
        self._attempts[(record.effect_key, record.attempt_number)] = record
        return record

    def finish_attempt(self, record: AttemptRecord) -> AttemptRecord:
        existing = self._attempts.get((record.effect_key, record.attempt_number))
        if existing is None:
            raise StorageError("attempt missing")
        self._attempts[(record.effect_key, record.attempt_number)] = record
        return record

    def commit_generation(
        self, attempt: AttemptRecord, cache: GenerationCache, result: GenerationResult
    ) -> None:
        self.put_cache(cache)
        self.put_result(result)
        self.finish_attempt(attempt)

    def recent_attempts(self, since: str) -> tuple[AttemptRecord, ...]:
        return tuple(record for record in self._attempts.values() if record.started_at >= since)

    def has_generation_progress(self, run_id: UUID) -> bool:
        return bool(self.attempts_for_run(run_id) or self.results_for_run(run_id))

    def progress(self, run_id: UUID) -> tuple[GenerationProgress, ...]:
        stages = {record.stage for record in self.attempts_for_run(run_id)}
        return tuple(GenerationProgress(run_id=run_id, stage=stage) for stage in stages)


def _policy(**overrides: object) -> GenerationPolicy:
    values: dict[str, object] = {
        "backend": "fixture",
        "model": "fixture-model",
        "input_token_ceiling": 4096,
        "output_token_ceiling": 256,
        "stage_timeout_seconds": 30.0,
        "request_limit_per_minute": 100,
        "token_limit_per_minute": 1_000_000,
        "repair_credits": 1,
        "throttle_credits": 1,
    }
    values.update(overrides)
    return GenerationPolicy(**values)  # type: ignore[arg-type]


def _binding(run_id: UUID = RUN_ID) -> GenerationBinding:
    return GenerationBinding(
        run_id=run_id,
        generation_mode="structured",
        source_kind="revision",
        source_sha256="a" * 64,
        policy_fingerprint="b" * 64,
        policy_json="{}",
    )


def _input(*, upstream_keys: tuple[str, ...] = ()) -> StageInput:
    return StageInput(
        payload={"locale": "ja-JP"},
        messages=(ChatMessage(role="system", content="s"), ChatMessage(role="user", content="u")),
        digest="c" * 64,
        estimated_input_tokens=10,
        upstream_keys=upstream_keys,
    )


def _context(
    *,
    spec=SCRIPT_PARSE_SPEC,
    run_id: UUID = RUN_ID,
    effect: str = "e" * 64,
    stage_input: StageInput | None = None,
    upstream_digests: tuple[str, ...] = (),
    policy: GenerationPolicy | None = None,
) -> GenerationContext:
    return GenerationContext(
        request=StartWorkflow(
            run_id=run_id,
            project_id=support.PROJECT_ID,
            chapter_id=support.CHAPTER_ID,
            revision_id=support.REVISION_ID,
            generation_mode="structured",
        ),
        stage=spec.stage,  # type: ignore[arg-type]
        spec=spec,
        effect_key=effect,
        storyboard_sha256="d" * 64,
        upstream=(),
        binding=_binding(run_id),
        policy=policy or _policy(),
        stage_input=stage_input if stage_input is not None else _input(),
        upstream_digests=upstream_digests,
    )


def _reply(
    body: object, *, input_tokens: int = 100, output_tokens: int = 20
) -> StructuredLLMResult:
    return StructuredLLMResult(
        text=json.dumps(body, ensure_ascii=False),
        finish_reason="stop",
        usage=TokenUsage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=input_tokens + output_tokens,
        ),
        latency_ms=7,
    )


def _valid_script() -> StructuredLLMResult:
    return _reply({"schema_version": 1, "scenes": []})


def _gateway(store: MemoryGenerationStore, provider, policy: GenerationPolicy | None = None):
    return StructuredGenerationGateway(
        store,
        provider,
        policy or _policy(),
        wall_clock=lambda: 1_000_000.0,
        monotonic_clock=lambda: 500.0,
        sleep=lambda seconds: None,
    )


def test_invalid_then_valid_repair_completes() -> None:
    store = MemoryGenerationStore()
    provider = FixtureLLMProvider([_reply({"schema_version": 2}), _valid_script()])

    outcome = _gateway(store, provider).generate(_context())

    assert outcome.disposition == "completed"
    assert outcome.attempts == 2
    assert provider.call_count == 2
    assert [record.outcome for record in store.attempts("e" * 64)] == ["invalid", "completed"]
    assert store.attempts("e" * 64)[1].variant == "repair"


def test_persistent_invalid_output_exhausts_the_repair_budget() -> None:
    store = MemoryGenerationStore()
    provider = FixtureLLMProvider([_reply({"bad": 1}), _reply({"also": "bad"})])

    with pytest.raises(StructuredOutputExhaustedError):
        _gateway(store, provider).generate(_context())

    assert provider.call_count == 2
    assert [record.outcome for record in store.attempts("e" * 64)] == ["invalid", "invalid"]


def test_finish_reason_length_is_not_retried_into_the_same_limit() -> None:
    store = MemoryGenerationStore()
    truncated = replace(
        _valid_script(),
        text='{"schema_version":1,"scenes":[',
        finish_reason="length",
        usage=TokenUsage(input_tokens=100, output_tokens=256),
    )
    provider = FixtureLLMProvider([truncated, _valid_script()])

    with pytest.raises(StructuredOutputExhaustedError) as excinfo:
        _gateway(store, provider).generate(_context())

    assert provider.call_count == 1
    assert [record.outcome for record in store.attempts("e" * 64)] == ["invalid"]
    assert store.attempts("e" * 64)[0].error_code == "output_truncated"
    assert store.results == {}
    assert excinfo.value.findings == ({"code": "output_truncated", "local_event_ids": []},)


def test_truncated_json_with_stop_reason_consumes_repair_credit() -> None:
    store = MemoryGenerationStore()
    malformed = replace(
        _valid_script(),
        text='{"schema_version":1,"scenes":[',
        finish_reason="stop",
    )
    provider = FixtureLLMProvider([malformed, _valid_script()])

    outcome = _gateway(store, provider).generate(_context())

    assert outcome.disposition == "completed"
    assert provider.call_count == 2
    assert [record.outcome for record in store.attempts("e" * 64)] == ["invalid", "completed"]
    assert store.attempts("e" * 64)[0].error_code == "invalid_json"


def test_large_narrative_plan_uses_its_stage_output_ceiling() -> None:
    store = MemoryGenerationStore()
    candidates = tuple(f"s001b{index:03d}" for index in range(1, 65))
    body = {
        "schema_version": 1,
        "beats": [
            {
                "candidate_key": candidate,
                "objective": "x" * 400,
            }
            for candidate in candidates
        ],
    }
    provider = FixtureLLMProvider([_reply(body, output_tokens=4096)])
    policy = _policy(
        output_token_ceiling=256,
        stage_output_token_ceilings=(("narrative_plan", 4096),),
    )

    outcome = _gateway(store, provider, policy).generate(
        _context(
            spec=NARRATIVE_PLAN_SPEC,
            stage_input=_input(upstream_keys=candidates),
            policy=policy,
        )
    )

    assert outcome.disposition == "completed"
    assert provider.call_count == 1
    assert provider.requests[0].max_output_tokens == 4096
    assert len(outcome.output.beats) == 64  # type: ignore[attr-defined]
    assert store.attempts("e" * 64)[0].reserved_output_tokens == 4096


def test_policy_stage_limits_and_thinking_round_trip() -> None:
    policy = _policy(
        output_token_ceiling=512,
        stage_output_token_ceilings=(("narrative_plan", 4096),),
        thinking_mode="enabled",
    )

    restored = GenerationPolicy.from_payload(policy.to_payload())

    assert restored == policy
    assert restored.output_token_limit("narrative_plan") == 4096
    assert restored.output_token_limit("continuity") == 512


def test_rate_limited_then_success_uses_one_throttle_credit() -> None:
    store = MemoryGenerationStore()
    provider = FixtureLLMProvider([ProviderRateLimitedError(0.0), _valid_script()])

    outcome = _gateway(store, provider).generate(_context())

    assert outcome.disposition == "completed"
    assert provider.call_count == 2
    assert [record.outcome for record in store.attempts("e" * 64)] == ["rate_limited", "completed"]
    assert store.attempts("e" * 64)[1].retry_reason == "throttle"


def test_excessive_retry_after_does_not_retry() -> None:
    store = MemoryGenerationStore()
    provider = FixtureLLMProvider([ProviderRateLimitedError(120.0)])

    with pytest.raises(ProviderRateLimitedError):
        _gateway(store, provider).generate(_context())

    assert provider.call_count == 1
    assert store.attempts("e" * 64)[0].outcome == "rate_limited"
    assert store.attempts("e" * 64)[0].not_before is not None


def test_ambiguous_and_deadline_failures_never_retry() -> None:
    for error, code in (
        (ProviderAmbiguousError("ambiguous"), "ambiguous"),
        (ProviderDeadlineError("deadline"), "deadline"),
    ):
        store = MemoryGenerationStore()
        provider = FixtureLLMProvider([error])
        with pytest.raises(type(error)):
            _gateway(store, provider).generate(_context())
        assert provider.call_count == 1
        assert store.attempts("e" * 64)[0].outcome == code


def test_cancellation_before_dispatch_records_no_send() -> None:
    store = MemoryGenerationStore()
    provider = FixtureLLMProvider([_valid_script()])
    token = CancellationToken()
    token.cancel()

    with pytest.raises(ProviderCancelledError) as excinfo:
        _gateway(store, provider).generate(_context(), ExecutionControl(cancellation=token))

    assert excinfo.value.possibly_sent is False
    assert provider.call_count == 0
    assert store.attempts("e" * 64) == ()


def test_cache_hit_skips_dispatch_and_costs_zero() -> None:
    store = MemoryGenerationStore()
    provider = FixtureLLMProvider([_valid_script()])
    gateway = _gateway(store, provider)

    first = gateway.generate(_context())
    assert first.disposition == "completed"

    second = gateway.generate(_context(run_id=OTHER_RUN, effect="f" * 64))
    assert second.disposition == "cache_hit"
    assert provider.call_count == 1
    assert second.records == ()


def test_same_run_recovery_skips_dispatch_without_live_input() -> None:
    store = MemoryGenerationStore()
    provider = FixtureLLMProvider([_valid_script()])
    gateway = _gateway(store, provider)

    first = gateway.generate(_context())
    recovered_context = replace(_context(), stage_input=None)
    second = gateway.recover(recovered_context)

    assert second is not None
    assert second.disposition == "recovered"
    assert provider.call_count == 1
    assert second.output == first.output
    assert second.marker == first.marker


def test_unresolved_intent_blocks_dispatch() -> None:
    store = MemoryGenerationStore()
    provider = FixtureLLMProvider([_valid_script()])
    gateway = _gateway(store, provider)
    context = _context()
    store.reserve_attempt(
        AttemptRecord(
            effect_key=context.effect_key,
            attempt_number=1,
            run_id=RUN_ID,
            stage="script_parse",
            variant="primary",
            request_sha256="a" * 64,
            reserved_input_tokens=10,
            reserved_output_tokens=10,
            started_at="2026-11-30T10:00:00+00:00",
        )
    )

    with pytest.raises(ProviderAmbiguousError):
        gateway.generate(context)
    assert provider.call_count == 0


def test_cache_key_mutations_are_independent() -> None:
    base = _context()
    keys = {
        compute_cache_key(base),
        compute_cache_key(replace(base, stage_input=replace(_input(), digest="9" * 64))),
        compute_cache_key(replace(base, upstream_digests=("a" * 64,))),
        compute_cache_key(replace(base, policy=_policy(model="other-model"))),
        compute_cache_key(replace(base, policy=_policy(output_token_ceiling=512))),
        compute_cache_key(
            replace(
                base,
                policy=_policy(stage_output_token_ceilings=(("script_parse", 512),)),
            )
        ),
        compute_cache_key(replace(base, policy=_policy(thinking_mode="enabled"))),
    }
    assert len(keys) == 7


def test_cost_uses_decimal_prices_without_inventing_usage() -> None:
    store = MemoryGenerationStore()
    policy = _policy(
        input_price_usd_per_million=Decimal("1"),
        output_price_usd_per_million=Decimal("2"),
    )
    provider = FixtureLLMProvider(
        [_reply({"schema_version": 1, "scenes": []}, input_tokens=1_000_000, output_tokens=500_000)]
    )

    outcome = _gateway(store, provider, policy).generate(_context(policy=policy))

    record = store.attempts("e" * 64)[0]
    assert outcome.disposition == "completed"
    assert record.estimated_cost_usd == Decimal("2.000000")

    unknown = MemoryGenerationStore()
    provider = FixtureLLMProvider(
        [replace(_valid_script(), usage=TokenUsage(input_tokens=5, output_tokens=None))]
    )
    _gateway(unknown, provider, policy).generate(_context(policy=policy))
    assert unknown.attempts("e" * 64)[0].estimated_cost_usd is None


def test_oversized_receipt_envelope_is_invalid_not_committed() -> None:
    store = MemoryGenerationStore()
    huge = {
        "schema_version": 1,
        "issues": [
            {
                "beat_key": "p001",
                "severity": "info",
                "kind": "other",
                "suggestion": "x" * 70000,
            }
        ],
    }
    provider = FixtureLLMProvider([_reply(huge), _reply(huge)])

    with pytest.raises(StructuredOutputExhaustedError):
        _gateway(store, provider).generate(
            _context(spec=CONTINUITY_SPEC, stage_input=_input(upstream_keys=("p001",)))
        )

    assert store.attempts("e" * 64)[0].outcome == "invalid"
    assert store.results == {}


def test_restart_with_exhausted_credit_does_not_dispatch() -> None:
    store = MemoryGenerationStore()
    exhausted_policy = _policy(repair_credits=0)
    first_provider = FixtureLLMProvider([_reply({"bad": 1})])
    with pytest.raises(StructuredOutputExhaustedError):
        _gateway(store, first_provider, exhausted_policy).generate(
            _context(policy=exhausted_policy)
        )
    assert first_provider.call_count == 1

    second_provider = FixtureLLMProvider([_valid_script()])
    with pytest.raises(StructuredOutputExhaustedError):
        _gateway(store, second_provider, exhausted_policy).generate(
            _context(policy=exhausted_policy)
        )
    assert second_provider.call_count == 0


def test_corrupt_cache_is_storage_error_without_paid_refill() -> None:
    store = MemoryGenerationStore()
    provider = FixtureLLMProvider([_valid_script()])
    gateway = _gateway(store, provider)
    gateway.generate(_context())

    cache_key = next(iter(store.cache))
    record = store.cache[cache_key]
    store.cache[cache_key] = replace(
        record,
        payload=b"tampered",
        output_sha256=hashlib.sha256(b"tampered").hexdigest(),
    )

    provider2 = FixtureLLMProvider([_valid_script()])
    with pytest.raises(StorageError):
        _gateway(store, provider2).generate(_context(run_id=OTHER_RUN, effect="f" * 64))
    assert provider2.call_count == 0


def test_strict_json_rejects_duplicate_keys_and_non_finite_values() -> None:
    from nemu_graph.generation.stages import StageValidationError
    from nemu_graph.services.generation_gateway import strict_json_object

    with pytest.raises(StageValidationError):
        strict_json_object('{"a":1,"a":2}')
    with pytest.raises(StageValidationError):
        strict_json_object('{"a":NaN}')
    with pytest.raises(StageValidationError):
        strict_json_object('{"a":1e999}')
    assert strict_json_object('{"a":1}') == {"a": 1}


def _reserve(store: MemoryGenerationStore, number: int, **overrides: object) -> AttemptRecord:
    values: dict[str, object] = {
        "effect_key": "e" * 64,
        "attempt_number": number,
        "run_id": RUN_ID,
        "stage": "script_parse",
        "variant": "primary",
        "request_sha256": "a" * 64,
        "reserved_input_tokens": 10,
        "reserved_output_tokens": 10,
        "started_at": "2026-11-30T10:00:00+00:00",
    }
    values.update(overrides)
    record = AttemptRecord(**values)  # type: ignore[arg-type]
    store.reserve_attempt(record)
    if record.outcome != "intent":
        store.finish_attempt(record)
    return record


@pytest.mark.parametrize("outcome", ["intent", "ambiguous"])
def test_indeterminate_attempt_takes_precedence_over_shared_cache(outcome: str) -> None:
    store = MemoryGenerationStore()
    provider = FixtureLLMProvider([_valid_script()])
    gateway = _gateway(store, provider)
    gateway.generate(_context(run_id=OTHER_RUN, effect="f" * 64))
    _reserve(store, 1, outcome=outcome)

    with pytest.raises(ProviderAmbiguousError):
        gateway.generate(_context())
    with pytest.raises(ProviderAmbiguousError):
        gateway.recover(replace(_context(), stage_input=None))

    assert provider.call_count == 1
    assert store.get_result("e" * 64) is None


def test_cache_hit_recovery_rebuilds_the_same_receipt() -> None:
    store = MemoryGenerationStore()
    provider = FixtureLLMProvider([_valid_script()])
    gateway = _gateway(store, provider)
    gateway.generate(_context(run_id=OTHER_RUN, effect="f" * 64))
    hit = gateway.generate(_context())

    recovered = gateway.recover(replace(_context(), stage_input=None))

    assert hit.disposition == "cache_hit"
    assert recovered is not None and recovered.marker == hit.marker
    assert provider.call_count == 1


@pytest.mark.parametrize("credits", [0, 1])
def test_restart_after_rate_limit_respects_throttle_credits(credits: int) -> None:
    store = MemoryGenerationStore()
    _reserve(store, 1, outcome="rate_limited")
    _reserve(
        store,
        2,
        outcome="rate_limited",
        retry_reason="throttle" if credits == 1 else None,
    )
    provider = FixtureLLMProvider([_valid_script()])

    with pytest.raises(ProviderRateLimitedError):
        _gateway(store, provider, _policy(throttle_credits=credits)).generate(_context())

    assert provider.call_count == 0


def test_restart_after_rate_limit_uses_one_remaining_throttle_credit() -> None:
    store = MemoryGenerationStore()
    _reserve(store, 1, outcome="rate_limited")
    provider = FixtureLLMProvider([_valid_script()])

    outcome = _gateway(store, provider, _policy(throttle_credits=1)).generate(_context())

    assert outcome.disposition == "completed"
    assert provider.call_count == 1
    assert store.attempts("e" * 64)[1].retry_reason == "throttle"


def test_restart_after_throttled_repair_respects_repair_credits() -> None:
    store = MemoryGenerationStore()
    _reserve(store, 1, outcome="invalid", error_code="schema_mismatch")
    _reserve(store, 2, variant="repair", outcome="rate_limited", retry_reason="throttle")
    provider = FixtureLLMProvider([_valid_script()])

    with pytest.raises(ProviderRateLimitedError):
        _gateway(store, provider, _policy()).generate(_context())

    assert provider.call_count == 0


def test_retry_after_beyond_the_deadline_does_not_dispatch() -> None:
    store = MemoryGenerationStore()
    future = "2026-12-01T00:00:00+00:00"
    _reserve(store, 1, outcome="rate_limited", not_before=future)
    provider = FixtureLLMProvider([_valid_script()])

    with pytest.raises(ProviderRateLimitedError):
        _gateway(store, provider, _policy()).generate(_context())

    assert provider.call_count == 0


def test_missing_retry_after_uses_the_bounded_fallback_wait() -> None:
    store = MemoryGenerationStore()
    sleeps: list[float] = []
    provider = FixtureLLMProvider([ProviderRateLimitedError(None), _valid_script()])
    gateway = StructuredGenerationGateway(
        store,
        provider,
        _policy(),
        wall_clock=lambda: 1_000_000.0,
        monotonic_clock=lambda: 500.0,
        sleep=sleeps.append,
    )

    outcome = gateway.generate(_context())

    assert outcome.disposition == "completed"
    assert sleeps == [1.0]


def test_cancellation_between_intent_and_transport_is_not_sent() -> None:
    token = CancellationToken()

    class _CancellingStore(MemoryGenerationStore):
        def reserve_attempt(
            self,
            record: AttemptRecord,
            **kwargs: object,
        ) -> AttemptRecord:
            reserved = super().reserve_attempt(record, **kwargs)  # type: ignore[arg-type]
            token.cancel()
            return reserved

    store = _CancellingStore()
    provider = FixtureLLMProvider([_valid_script()])

    with pytest.raises(ProviderCancelledError) as excinfo:
        _gateway(store, provider).generate(_context(), ExecutionControl(cancellation=token))

    assert excinfo.value.possibly_sent is False
    assert provider.call_count == 0
    assert [record.outcome for record in store.attempts("e" * 64)] == ["cancelled"]


def test_local_admission_limit_stops_before_dispatch() -> None:
    store = MemoryGenerationStore()
    provider = FixtureLLMProvider([_valid_script(), _valid_script()])
    gateway = StructuredGenerationGateway(
        store,
        provider,
        _policy(request_limit_per_minute=1),
        wall_clock=lambda: 1_000_000.0,
        monotonic_clock=lambda: 500.0,
        sleep=lambda seconds: None,
    )

    assert gateway.generate(_context()).disposition == "completed"
    with pytest.raises(ProviderRateLimitedError):
        gateway.generate(_context(effect="f" * 64, stage_input=replace(_input(), digest="9" * 64)))

    assert provider.call_count == 1


def test_restart_before_first_attempt_keeps_original_stage_deadline() -> None:
    wall_now = 1_000_000.0
    store = MemoryGenerationStore()
    provider = FixtureLLMProvider([_valid_script(), _valid_script()])
    policy = _policy(request_limit_per_minute=1)
    gateway = StructuredGenerationGateway(
        store, provider, policy, wall_clock=lambda: wall_now, monotonic_clock=lambda: 500.0
    )
    gateway.generate(_context())
    waiting = _context(run_id=OTHER_RUN, effect="f" * 64, upstream_digests=("9" * 64,))
    with pytest.raises(ProviderRateLimitedError):
        gateway.generate(waiting)
    assert store.get_stage_start(waiting.effect_key) is not None
    assert store.attempts(waiting.effect_key) == ()

    wall_now += 61.0
    reopened = StructuredGenerationGateway(
        store, provider, policy, wall_clock=lambda: wall_now, monotonic_clock=lambda: 10.0
    )
    with pytest.raises(ProviderDeadlineError):
        reopened.generate(waiting)
    assert provider.call_count == 1


def test_corrupt_or_backward_stage_clock_fails_before_dispatch() -> None:
    store = MemoryGenerationStore()
    context = _context()
    store.start_stage(
        GenerationStageStart(
            effect_key=context.effect_key,
            run_id=RUN_ID,
            stage="script_parse",
            started_at="not-a-timestamp",
            deadline_at="2026-11-30T10:00:30+00:00",
        )
    )
    provider = FixtureLLMProvider([_valid_script()])
    with pytest.raises(ProviderDeadlineError):
        _gateway(store, provider).generate(context)
    assert provider.call_count == 0

    store = MemoryGenerationStore()
    store.start_stage(
        GenerationStageStart(
            effect_key=context.effect_key,
            run_id=RUN_ID,
            stage="script_parse",
            started_at="2026-11-30T10:00:00+00:00",
            deadline_at="2026-11-30T10:00:30+00:00",
        )
    )
    provider = FixtureLLMProvider([_valid_script()])
    with pytest.raises(ProviderDeadlineError):
        _gateway(store, provider).generate(context)
    assert provider.call_count == 0


def test_success_and_cache_hit_persist_lookup_and_elapsed_metrics() -> None:
    store = MemoryGenerationStore()
    provider = FixtureLLMProvider([_valid_script()])
    gateway = _gateway(store, provider)
    outcome = gateway.generate(_context())
    first = store.get_result("e" * 64)
    assert first is not None
    assert first.elapsed_ms is not None
    assert outcome.disposition == "completed"

    second = gateway.generate(_context(run_id=OTHER_RUN, effect="f" * 64))
    hit = store.get_result("f" * 64)
    assert second.disposition == "cache_hit"
    assert hit is not None
    assert hit.cache_lookup_ms is not None
    assert hit.elapsed_ms == hit.cache_lookup_ms


def test_receipt_bytes_are_newline_terminated_and_bounded() -> None:
    from nemu_graph.services.workflow_effects import (
        MAX_EFFECT_PAYLOAD_BYTES,
        canonical_json_bytes,
    )

    store = MemoryGenerationStore()
    provider = FixtureLLMProvider([_valid_script()])
    outcome = _gateway(store, provider).generate(_context())

    encoded = canonical_json_bytes(outcome.marker)
    assert encoded.endswith(b"\n")
    assert len(encoded) <= MAX_EFFECT_PAYLOAD_BYTES


def test_committed_success_is_authoritative_after_cancellation() -> None:
    token = CancellationToken()

    class _CancellingStore(MemoryGenerationStore):
        def commit_generation(
            self,
            attempt: AttemptRecord,
            cache: GenerationCache,
            result: GenerationResult,
        ) -> None:
            super().commit_generation(attempt, cache, result)
            token.cancel()

    store = _CancellingStore()
    provider = FixtureLLMProvider([_valid_script()])

    outcome = _gateway(store, provider).generate(_context(), ExecutionControl(cancellation=token))

    assert token.is_cancelled()
    assert outcome.disposition == "completed"
    assert store.attempts("e" * 64)[0].outcome == "completed"
    assert store.get_result("e" * 64) is not None
