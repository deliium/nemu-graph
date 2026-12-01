"""Read-only per-stage usage and cost reporting from the durable ledger."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from uuid import UUID

from nemu_graph.services.workflow_effects import (
    AttemptRecord,
    GenerationBinding,
    GenerationResult,
    GenerationUnitRecord,
)
from nemu_graph.services.workflow_runs import (
    AttemptUsage,
    GenerationMode,
    Stage,
    StageUsage,
    UnitUsage,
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
    slot: int | None = None,
) -> StageUsage:
    if binding is None:
        return StageUsage(
            stage=stage,
            disposition="unavailable",
            cache_hit=False,
            cache_lookup_ms=None,
            completeness="unavailable",
        )
    if binding.generation_mode == "offline":
        return StageUsage(
            stage=stage,
            disposition="offline",
            cache_hit=False,
            cache_lookup_ms=None,
            completeness="unavailable",
        )
    if not attempts:
        if results:
            result = results[0]
            return StageUsage(
                stage=stage,
                disposition="cache_hit",
                cache_hit=True,
                cache_lookup_ms=result.cache_lookup_ms,
                estimated_cost_usd="0",
                completeness="complete",
                elapsed_ms=result.elapsed_ms,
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
            slot=slot,
        )
        for item in attempts
    )
    open_attempt = any(item.outcome in {"intent", "ambiguous"} for item in attempts)
    last = attempts[-1]
    if open_attempt:
        disposition: UsageDisposition = "unresolved"
    elif last.outcome == "completed":
        disposition = "completed"
    elif last.outcome == "in_progress":
        disposition = "in_progress"
    else:
        disposition = "failed"

    latencies = [item.latency_ms for item in attempts]
    observed_elapsed = (
        sum(latency for latency in latencies if latency is not None)
        if latencies and all(latency is not None for latency in latencies)
        else None
    )
    elapsed_ms = results[0].elapsed_ms if results else observed_elapsed
    cache_lookup_ms = results[0].cache_lookup_ms if results else None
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
    count = len(attempts)
    input_tokens = sum(known_input) if len(known_input) == count else None
    output_tokens = sum(known_output) if len(known_output) == count else None
    total_tokens = sum(known_total) if len(known_total) == count else None
    cost = known_cost if len(known_costs) == count else None
    complete = None not in (input_tokens, output_tokens, total_tokens, cost)
    completeness: UsageCompleteness = "complete" if complete else "partial"
    return StageUsage(
        stage=stage,
        disposition=disposition,
        cache_hit=False,
        cache_lookup_ms=cache_lookup_ms,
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


__all__ = ["REPORT_STAGES", "build_story_plan_usage", "build_usage_report"]


def build_story_plan_usage(
    run_id: UUID,
    binding: GenerationBinding,
    units: tuple[GenerationUnitRecord, ...],
    attempts: tuple[AttemptRecord, ...],
    results: tuple[GenerationResult, ...],
    *,
    input_ceiling: int,
    output_ceiling: int,
    stage_order: tuple[Stage, ...] = REPORT_STAGES,
) -> WorkflowUsage:
    """Report paid planning units with recipe-specific stage rollups."""

    ordered = tuple(
        sorted(units, key=lambda unit: (stage_order.index(unit.graph_stage), unit.slot))
    )
    unit_rows: list[UnitUsage] = []
    for unit in ordered:
        unit_attempts = tuple(item for item in attempts if item.effect_key == unit.effect_key)
        unit_results = tuple(item for item in results if item.effect_key == unit.effect_key)
        unit_rows.append(
            UnitUsage(
                stage=unit.graph_stage,
                slot=unit.slot,
                kind=unit.kind,
                usage=_stage_row(
                    unit.graph_stage,
                    binding,
                    unit_attempts,
                    unit_results,
                    input_ceiling=input_ceiling,
                    output_ceiling=output_ceiling,
                    slot=unit.slot,
                ),
            )
        )

    stages: list[StageUsage] = []
    for stage in stage_order:
        rows = tuple(row for row in unit_rows if row.stage == stage)
        if not rows:
            stages.append(
                StageUsage(
                    stage=stage,
                    disposition="not_started",
                    cache_hit=False,
                    cache_lookup_ms=None,
                )
            )
            continue
        stages.append(_rollup_stage(stage, rows))
    return WorkflowUsage(
        run_id=run_id,
        generation_mode=binding.generation_mode,
        stages=tuple(stages),
        stage_order=stage_order,
        units=tuple(unit_rows),
    )


_DISPOSITION_PRIORITY = {
    "unresolved": 6,
    "failed": 5,
    "in_progress": 4,
    "completed": 3,
    "cache_hit": 2,
    "not_started": 1,
}


def _rollup_stage(stage: Stage, rows: tuple[UnitUsage, ...]) -> StageUsage:
    disposition: UsageDisposition = "not_started"
    for row in rows:
        candidate = row.usage.disposition
        if (
            candidate in _DISPOSITION_PRIORITY
            and _DISPOSITION_PRIORITY[candidate] > (_DISPOSITION_PRIORITY[disposition])
        ):
            disposition = candidate
    cache_hit = any(row.usage.cache_hit for row in rows)
    observed = [row.usage for row in rows if row.usage.disposition != "not_started"]
    latencies = [row.cache_lookup_ms for row in observed]
    cache_lookup_ms = (
        sum(latency for latency in latencies if latency is not None)
        if latencies and all(latency is not None for latency in latencies)
        else None
    )
    elapsed_values = [row.elapsed_ms for row in observed]
    elapsed_ms = (
        sum(value for value in elapsed_values if value is not None)
        if elapsed_values and all(value is not None for value in elapsed_values)
        else None
    )
    input_tokens = _complete_sum(observed, "input_tokens")
    output_tokens = _complete_sum(observed, "output_tokens")
    total_tokens = _complete_sum(observed, "total_tokens")
    costs = [row.estimated_cost_usd for row in observed]
    cost: str | None = None
    if costs and all(value is not None for value in costs):
        try:
            cost = str(sum((Decimal(str(value)) for value in costs), Decimal("0")))
        except InvalidOperation:
            cost = None
    complete = None not in (input_tokens, output_tokens, total_tokens, cost)
    completeness: UsageCompleteness = "complete" if complete else "partial"
    attempts = tuple(attempt for row in rows for attempt in row.usage.attempts)
    return StageUsage(
        stage=stage,
        disposition=disposition,
        cache_hit=cache_hit,
        cache_lookup_ms=cache_lookup_ms,
        attempts=attempts,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        estimated_cost_usd=cost,
        completeness=completeness,
        attempts_count=sum(row.attempts_count for row in observed),
        elapsed_ms=elapsed_ms,
        known_input_tokens=_known_sum(observed, "known_input_tokens"),
        known_output_tokens=_known_sum(observed, "known_output_tokens"),
        known_total_tokens=_known_sum(observed, "known_total_tokens"),
        known_estimated_cost_usd=_known_cost(observed),
    )


def _complete_sum(rows: list[StageUsage], field_name: str) -> int | None:
    values = [getattr(row, field_name) for row in rows]
    if not values or any(value is None for value in values):
        return None
    return sum(int(value) for value in values)


def _known_sum(rows: list[StageUsage], field_name: str) -> int | None:
    values = [getattr(row, field_name) for row in rows if getattr(row, field_name) is not None]
    return sum(int(value) for value in values) if values else None


def _known_cost(rows: list[StageUsage]) -> str | None:
    values = [row.known_estimated_cost_usd for row in rows if row.known_estimated_cost_usd]
    if not values:
        return None
    try:
        return str(sum((Decimal(str(value)) for value in values), Decimal("0")))
    except InvalidOperation:
        return None
