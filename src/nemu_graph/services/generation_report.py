"""Read-only per-stage usage and cost reporting from the durable ledger."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from uuid import UUID

from nemu_graph.services.workflow_effects import (
    AttemptRecord,
    GenerationBinding,
    GenerationResult,
)
from nemu_graph.services.workflow_runs import (
    AttemptUsage,
    GenerationMode,
    Stage,
    StageUsage,
    UsageCompleteness,
    UsageDisposition,
    WorkflowUsage,
)

REPORT_STAGES: tuple[Stage, ...] = ("script_parse", "narrative_plan", "continuity")


def build_usage_report(
    run_id: UUID,
    binding: GenerationBinding | None,
    attempts: tuple[AttemptRecord, ...],
    results: tuple[GenerationResult, ...],
    *,
    input_ceiling: int,
    output_ceiling: int,
) -> WorkflowUsage:
    mode: GenerationMode | None = None if binding is None else binding.generation_mode
    rows = tuple(
        _stage_row(
            stage,
            binding,
            tuple(item for item in attempts if item.stage == stage),
            tuple(item for item in results if item.stage == stage),
            input_ceiling=input_ceiling,
            output_ceiling=output_ceiling,
        )
        for stage in REPORT_STAGES
    )
    return WorkflowUsage(run_id=run_id, generation_mode=mode, stages=rows)


def _stage_row(
    stage: Stage,
    binding: GenerationBinding | None,
    attempts: tuple[AttemptRecord, ...],
    results: tuple[GenerationResult, ...],
    *,
    input_ceiling: int,
    output_ceiling: int,
) -> StageUsage:
    if binding is None:
        return StageUsage(
            stage=stage,
            disposition="unavailable",
            cache_hit=False,
            cache_lookup_ms=None,
            completeness="unavailable",
        )
    if not attempts:
        if results:
            return StageUsage(
                stage=stage,
                disposition="cache_hit",
                cache_hit=True,
                cache_lookup_ms=0,
                estimated_cost_usd="0",
                completeness="complete",
            )
        return StageUsage(
            stage=stage,
            disposition="not_started",
            cache_hit=False,
            cache_lookup_ms=None,
        )

    rows = tuple(
        AttemptUsage(
            ordinal=item.attempt_number,
            outcome=item.outcome,
            latency_ms=item.latency_ms,
            estimated_input_tokens=item.reserved_input_tokens,
            input_token_ceiling=(
                input_ceiling if item.input_token_ceiling is None else item.input_token_ceiling
            ),
            output_token_ceiling=item.reserved_output_tokens or output_ceiling,
            input_tokens=item.input_tokens,
            output_tokens=item.output_tokens,
            total_tokens=item.total_tokens,
            estimated_cost_usd=(
                None if item.estimated_cost_usd is None else str(item.estimated_cost_usd)
            ),
        )
        for item in attempts
    )
    open_attempt = any(item.outcome == "intent" for item in attempts)
    last = attempts[-1]
    if open_attempt:
        disposition: UsageDisposition = "unresolved"
    elif last.outcome == "completed":
        disposition = "completed"
    elif last.outcome == "in_progress":
        disposition = "in_progress"
    else:
        disposition = "failed"

    complete = all(
        item.input_tokens is not None
        and item.output_tokens is not None
        and item.total_tokens is not None
        and item.estimated_cost_usd is not None
        for item in attempts
    )
    completeness: UsageCompleteness = "complete" if complete else "partial"
    input_tokens = sum(item.input_tokens or 0 for item in attempts) if complete else None
    output_tokens = sum(item.output_tokens or 0 for item in attempts) if complete else None
    total_tokens = sum(item.total_tokens or 0 for item in attempts) if complete else None
    cost: str | None = None
    if complete:
        total = Decimal("0")
        try:
            for item in attempts:
                assert item.estimated_cost_usd is not None
                total += item.estimated_cost_usd
        except (AssertionError, InvalidOperation):
            cost = None
        else:
            cost = str(total)

    latencies = [item.latency_ms for item in attempts]
    elapsed_ms = (
        sum(latency for latency in latencies if latency is not None)
        if latencies and all(latency is not None for latency in latencies)
        else None
    )
    known_input = [item.input_tokens for item in attempts if item.input_tokens is not None]
    known_output = [item.output_tokens for item in attempts if item.output_tokens is not None]
    known_total = [item.total_tokens for item in attempts if item.total_tokens is not None]
    known_costs = [
        item.estimated_cost_usd for item in attempts if item.estimated_cost_usd is not None
    ]
    known_cost: str | None = None
    if known_costs:
        try:
            known_cost = str(sum(known_costs, Decimal("0")))
        except InvalidOperation:
            known_cost = None
    return StageUsage(
        stage=stage,
        disposition=disposition,
        cache_hit=False,
        cache_lookup_ms=None,
        attempts=rows,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        estimated_cost_usd=cost,
        completeness=completeness,
        attempts_count=len(attempts),
        elapsed_ms=elapsed_ms,
        known_input_tokens=sum(known_input) if known_input else None,
        known_output_tokens=sum(known_output) if known_output else None,
        known_total_tokens=sum(known_total) if known_total else None,
        known_estimated_cost_usd=known_cost,
    )


__all__ = ["REPORT_STAGES", "build_usage_report"]
