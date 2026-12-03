"""Read-only per-stage usage report: unresolved, partial, failed, and cached."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from nemu_graph.services.generation_report import build_usage_report
from nemu_graph.services.workflow_effects import (
    AttemptRecord,
    GenerationBinding,
    GenerationResult,
)

RUN_ID = UUID("d0000000-0000-4000-8000-000000000301")


def _binding() -> GenerationBinding:
    return GenerationBinding(
        run_id=RUN_ID,
        generation_mode="structured",
        source_kind="revision",
        source_sha256="a" * 64,
        policy_fingerprint="b" * 64,
    )


def _attempt(number: int, **overrides: object) -> AttemptRecord:
    values: dict[str, object] = {
        "effect_key": "e" * 64,
        "attempt_number": number,
        "run_id": RUN_ID,
        "stage": "script_parse",
        "variant": "primary",
        "request_sha256": "c" * 64,
        "reserved_input_tokens": 100,
        "reserved_output_tokens": 64,
        "started_at": "2026-11-30T10:00:00+00:00",
        "input_token_ceiling": 4096,
        "deadline_at": "2026-11-30T10:00:30+00:00",
    }
    values.update(overrides)
    return AttemptRecord(**values)  # type: ignore[arg-type]


def _row(report, stage: str):
    return next(row for row in report.stages if row.stage == stage)


def test_unresolved_intent_has_null_usage_and_latency() -> None:
    report = build_usage_report(
        RUN_ID,
        _binding(),
        (_attempt(1, outcome="intent"),),
        (),
        input_ceiling=4096,
        output_ceiling=1024,
    )

    row = _row(report, "script_parse")
    assert row.disposition == "unresolved"
    assert row.completeness == "partial"
    assert row.attempts[0].latency_ms is None
    assert row.attempts[0].estimated_cost_usd is None
    assert row.input_tokens is None
    assert row.known_input_tokens is None
    assert row.elapsed_ms is None


def test_partial_usage_keeps_known_attempt_subtotals() -> None:
    report = build_usage_report(
        RUN_ID,
        _binding(),
        (
            _attempt(
                1,
                outcome="completed",
                latency_ms=10,
                input_tokens=100,
                output_tokens=None,
                total_tokens=None,
                estimated_cost_usd=Decimal("0.000100"),
            ),
            _attempt(2, outcome="invalid", latency_ms=20, input_tokens=50),
        ),
        (),
        input_ceiling=4096,
        output_ceiling=1024,
    )

    row = _row(report, "script_parse")
    assert row.disposition == "failed"
    assert row.completeness == "partial"
    assert row.input_tokens == 150
    assert row.output_tokens is None
    assert row.estimated_cost_usd is None
    assert row.known_input_tokens == 150
    assert row.known_output_tokens is None
    assert row.known_estimated_cost_usd == "0.000100"
    assert row.elapsed_ms == 30
    assert row.attempts_count == 2


def test_complete_usage_totals_are_summed() -> None:
    report = build_usage_report(
        RUN_ID,
        _binding(),
        (
            _attempt(
                1,
                outcome="completed",
                latency_ms=10,
                input_tokens=100,
                output_tokens=20,
                total_tokens=120,
                estimated_cost_usd=Decimal("0.000120"),
            ),
        ),
        (),
        input_ceiling=4096,
        output_ceiling=1024,
    )

    row = _row(report, "script_parse")
    assert row.disposition == "completed"
    assert row.completeness == "complete"
    assert row.input_tokens == 100
    assert row.output_tokens == 20
    assert row.total_tokens == 120
    assert row.estimated_cost_usd == "0.000120"
    assert row.known_input_tokens == 100


def test_cache_hit_has_no_attempts_and_zero_cost() -> None:
    report = build_usage_report(
        RUN_ID,
        _binding(),
        (),
        (
            GenerationResult(
                effect_key="e" * 64,
                run_id=RUN_ID,
                stage="narrative_plan",
                cache_key="f" * 64,
                output_sha256="d" * 64,
            ),
        ),
        input_ceiling=4096,
        output_ceiling=1024,
    )

    row = _row(report, "narrative_plan")
    assert row.disposition == "cache_hit"
    assert row.cache_hit is True
    assert row.attempts == ()
    assert row.attempts_count == 0
    assert row.estimated_cost_usd == "0"
    assert row.input_tokens is None
    assert _row(report, "script_parse").disposition == "not_started"


def test_legacy_report_is_unavailable_not_a_hit() -> None:
    report = build_usage_report(RUN_ID, None, (), (), input_ceiling=4096, output_ceiling=1024)

    assert report.generation_mode is None
    assert [row.disposition for row in report.stages] == [
        "unavailable",
        "unavailable",
        "unavailable",
    ]
    assert [row.estimated_cost_usd for row in report.stages] == [None, None, None]


def test_cache_hit_reports_persisted_lookup_and_stage_elapsed() -> None:
    report = build_usage_report(
        RUN_ID,
        _binding(),
        (),
        (
            GenerationResult(
                effect_key="e" * 64,
                run_id=RUN_ID,
                stage="script_parse",
                cache_key="f" * 64,
                output_sha256="d" * 64,
                cache_lookup_ms=7,
                elapsed_ms=9,
            ),
        ),
        input_ceiling=4096,
        output_ceiling=1024,
    )
    row = _row(report, "script_parse")
    assert row.cache_lookup_ms == 7
    assert row.elapsed_ms == 9


def test_fresh_offline_binding_is_distinct_from_historical_absence() -> None:
    from dataclasses import replace

    offline = replace(_binding(), generation_mode="offline")
    report = build_usage_report(RUN_ID, offline, (), (), input_ceiling=4096, output_ceiling=1024)
    assert report.generation_mode == "offline"
    assert [row.disposition for row in report.stages] == ["offline", "offline", "offline"]


def test_aggregate_timing_includes_provider_and_cache_lookup() -> None:
    from nemu_graph.services.workflow_runs import StageUsage, WorkflowUsage

    stage = StageUsage(
        stage="script_parse",
        disposition="generated",
        cache_hit=False,
        cache_lookup_ms=3,
        attempts_count=1,
        elapsed_ms=11,
    )
    payload = WorkflowUsage(run_id=RUN_ID, generation_mode="structured", stages=(stage,)).to_dict()
    assert payload["aggregate"]["timing_ms"] == {
        "stage": 11,
        "provider": 11,
        "cache_lookup": 3,
    }
