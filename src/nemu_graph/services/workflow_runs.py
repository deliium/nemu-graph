"""Transport-neutral workflow-run requests, results, and service protocol.

These DTOs are deliberately independent of LangGraph, SQLite, and provider
libraries so that a CLI or a future editor adapter can share them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal, Protocol
from uuid import UUID

from nemu_graph.domain.execution import CancellationToken
from nemu_graph.errors import InvalidDataError

WORKFLOW_SCHEMA_VERSION = 1
STAGE_CONTRACT_VERSION = 1
MAX_HISTORY_LIMIT = 20
MAX_RETRY_BUDGET = 3
MAX_WARNING_CODES = 16

Stage = Literal[
    "load",
    "script_parse",
    "narrative_plan",
    "continuity",
    "concept",
    "concept_approval",
    "direction",
    "layout",
    "render",
    "compose",
    "review",
    "export",
]
StageStatus = Literal["pending", "done", "skipped", "retry_pending", "failed", "rejected"]
RunStatus = Literal["ready", "interrupted", "recoverable", "completed", "rejected", "failed"]
WorkflowMode = Literal["structural", "comfyui"]
GenerationMode = Literal["offline", "structured"]
ApprovalDecision = Literal["approve", "reject"]
UsageDisposition = Literal[
    "unavailable",
    "offline",
    "not_started",
    "cache_hit",
    "completed",
    "failed",
    "unresolved",
    "in_progress",
]
UsageCompleteness = Literal["complete", "partial", "unavailable"]
USAGE_SCHEMA_VERSION = 1

STAGES: tuple[Stage, ...] = (
    "load",
    "script_parse",
    "narrative_plan",
    "continuity",
    "concept",
    "concept_approval",
    "direction",
    "layout",
    "render",
    "compose",
    "review",
    "export",
)
ARTIFACT_STAGES: tuple[Stage, ...] = (
    "script_parse",
    "narrative_plan",
    "continuity",
    "concept",
    "direction",
    "layout",
    "render",
    "compose",
    "review",
    "export",
)


def canonical_uuid(value: object) -> UUID:
    """Return a UUID from a canonical UUID instance or lowercase string form."""

    if isinstance(value, UUID):
        return value
    if not isinstance(value, str):
        raise InvalidDataError("identifier is invalid")
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError, TypeError):
        raise InvalidDataError("identifier is invalid") from None
    if str(parsed) != value:
        raise InvalidDataError("identifier is not canonical")
    return parsed


@dataclass(frozen=True, slots=True)
class ArtifactPointer:
    """A stable reference to an effect artifact outside checkpoint state."""

    artifact_id: UUID
    revision_id: UUID


@dataclass(frozen=True, slots=True)
class StartWorkflow:
    """Immutable caller inputs for one chapter run."""

    run_id: UUID
    project_id: UUID
    chapter_id: UUID
    revision_id: UUID
    mode: WorkflowMode = "structural"
    develop_concept: bool = False
    require_concept_approval: bool = False
    retry_budget: int = 1
    generation_mode: GenerationMode = "offline"

    def __post_init__(self) -> None:
        for name in ("run_id", "project_id", "chapter_id", "revision_id"):
            canonical_uuid(getattr(self, name))
        if self.mode not in ("structural", "comfyui"):
            raise InvalidDataError("workflow mode is invalid")
        if self.generation_mode not in ("offline", "structured"):
            raise InvalidDataError("generation mode is invalid")
        if type(self.develop_concept) is not bool:
            raise InvalidDataError("concept selector is invalid")
        if type(self.require_concept_approval) is not bool:
            raise InvalidDataError("approval selector is invalid")
        if self.require_concept_approval and not self.develop_concept:
            raise InvalidDataError("approval requires concept development")
        if type(self.retry_budget) is not int:
            raise InvalidDataError("retry budget is invalid")
        if not 0 <= self.retry_budget <= MAX_RETRY_BUDGET:
            raise InvalidDataError("retry budget is invalid")


@dataclass(frozen=True, slots=True)
class ApprovalResume:
    """A human decision targeted at one active interrupt."""

    interrupt_id: str
    decision: ApprovalDecision

    def __post_init__(self) -> None:
        if not isinstance(self.interrupt_id, str) or not self.interrupt_id:
            raise InvalidDataError("interrupt id is invalid")
        if self.decision not in ("approve", "reject"):
            raise InvalidDataError("approval decision is invalid")


@dataclass(frozen=True, slots=True)
class ContinueRun:
    """Explicit continuation without a human approval payload."""


@dataclass(frozen=True, slots=True)
class ApprovalPrompt:
    interrupt_id: str
    kind: Literal["concept_approval"]
    concept: ArtifactPointer


@dataclass(frozen=True, slots=True)
class CheckpointSummary:
    checkpoint_id: str
    next_stages: tuple[str, ...]
    status: RunStatus


@dataclass(frozen=True, slots=True)
class AttemptUsage:
    """One durable attempt as a diagnostic row; never repaired on read."""

    ordinal: int
    outcome: str
    latency_ms: int | None
    estimated_input_tokens: int
    input_token_ceiling: int
    output_token_ceiling: int
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    estimated_cost_usd: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "ordinal": self.ordinal,
            "outcome": self.outcome,
            "latency_ms": self.latency_ms,
            "estimated_input_tokens": self.estimated_input_tokens,
            "input_token_ceiling": self.input_token_ceiling,
            "output_token_ceiling": self.output_token_ceiling,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "estimated_cost_usd": self.estimated_cost_usd,
        }


@dataclass(frozen=True, slots=True)
class StageUsage:
    stage: Stage
    disposition: UsageDisposition
    cache_hit: bool
    cache_lookup_ms: int | None
    attempts: tuple[AttemptUsage, ...] = ()
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    estimated_cost_usd: str | None = None
    completeness: UsageCompleteness = "unavailable"
    attempts_count: int = 0
    elapsed_ms: int | None = None
    known_input_tokens: int | None = None
    known_output_tokens: int | None = None
    known_total_tokens: int | None = None
    known_estimated_cost_usd: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "stage": self.stage,
            "disposition": self.disposition,
            "cache_hit": self.cache_hit,
            "cache_lookup_ms": self.cache_lookup_ms,
            "attempts": [attempt.to_dict() for attempt in self.attempts],
            "attempts_count": self.attempts_count,
            "elapsed_ms": self.elapsed_ms,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "estimated_cost_usd": self.estimated_cost_usd,
            "known_input_tokens": self.known_input_tokens,
            "known_output_tokens": self.known_output_tokens,
            "known_total_tokens": self.known_total_tokens,
            "known_estimated_cost_usd": self.known_estimated_cost_usd,
            "completeness": self.completeness,
        }


@dataclass(frozen=True, slots=True)
class WorkflowUsage:
    """Per-stage usage and cost report for one durable run."""

    run_id: UUID
    generation_mode: GenerationMode | None
    stages: tuple[StageUsage, ...]
    schema_version: int = USAGE_SCHEMA_VERSION
    stage_order: tuple[Stage, ...] = field(default=("script_parse", "narrative_plan", "continuity"))

    def to_dict(self) -> dict[str, object]:
        order = {stage: index for index, stage in enumerate(self.stage_order)}
        rows = sorted(self.stages, key=lambda row: order.get(row.stage, len(order)))
        return {
            "schema_version": self.schema_version,
            "run_id": str(self.run_id),
            "generation_mode": self.generation_mode,
            "stages": [row.to_dict() for row in rows],
        }


@dataclass(frozen=True, slots=True)
class WorkflowStatus:
    """A safe projection of one durable workflow thread."""

    schema_version: int
    run_id: UUID
    project_id: UUID
    chapter_id: UUID
    revision_id: UUID
    mode: WorkflowMode
    develop_concept: bool
    require_concept_approval: bool
    status: RunStatus
    next_stages: tuple[str, ...]
    stage_statuses: Mapping[Stage, StageStatus]
    retries_remaining: int
    artifact_refs: Mapping[Stage, ArtifactPointer]
    warning_codes: tuple[str, ...]
    error_code: str | None
    approval: ApprovalPrompt | None = None
    history: tuple[CheckpointSummary, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Render the stable JSON shape used by the CLI."""

        payload: dict[str, object] = {
            "schema_version": self.schema_version,
            "run_id": str(self.run_id),
            "project_id": str(self.project_id),
            "chapter_id": str(self.chapter_id),
            "revision_id": str(self.revision_id),
            "mode": self.mode,
            "develop_concept": self.develop_concept,
            "require_concept_approval": self.require_concept_approval,
            "status": self.status,
            "next_stages": list(self.next_stages),
            "stage_statuses": {
                stage: self.stage_statuses[stage]
                for stage in STAGES
                if stage in self.stage_statuses
            },
            "retries_remaining": self.retries_remaining,
            "artifact_refs": {
                stage: {
                    "artifact_id": str(pointer.artifact_id),
                    "revision_id": str(pointer.revision_id),
                }
                for stage, pointer in self.artifact_refs.items()
            },
            "warning_codes": list(self.warning_codes),
            "error_code": self.error_code,
            "approval": (
                None
                if self.approval is None
                else {
                    "interrupt_id": self.approval.interrupt_id,
                    "kind": self.approval.kind,
                    "concept": {
                        "artifact_id": str(self.approval.concept.artifact_id),
                        "revision_id": str(self.approval.concept.revision_id),
                    },
                }
            ),
            "history": [
                {
                    "checkpoint_id": entry.checkpoint_id,
                    "next_stages": list(entry.next_stages),
                    "status": entry.status,
                }
                for entry in self.history
            ],
        }
        return payload


def validate_history_limit(history_limit: int) -> int:
    if type(history_limit) is not int:
        raise InvalidDataError("history limit is invalid")
    if not 0 <= history_limit <= MAX_HISTORY_LIMIT:
        raise InvalidDataError("history limit is invalid")
    return history_limit


class WorkflowRunService(Protocol):
    """Reusable in-process service surface for callers such as the CLI."""

    def start(
        self,
        request: StartWorkflow,
        *,
        script_path: str | None = None,
        cancellation: CancellationToken | None = None,
    ) -> WorkflowStatus: ...

    def status(self, run_id: UUID, *, history_limit: int = 0) -> WorkflowStatus: ...

    def resume(
        self,
        run_id: UUID,
        request: ApprovalResume | ContinueRun,
        *,
        script_path: str | None = None,
        cancellation: CancellationToken | None = None,
    ) -> WorkflowStatus: ...

    def usage(self, run_id: UUID) -> WorkflowUsage: ...


__all__ = [
    "ApprovalDecision",
    "ApprovalPrompt",
    "ApprovalResume",
    "ArtifactPointer",
    "AttemptUsage",
    "CheckpointSummary",
    "ContinueRun",
    "ARTIFACT_STAGES",
    "GenerationMode",
    "MAX_HISTORY_LIMIT",
    "MAX_RETRY_BUDGET",
    "MAX_WARNING_CODES",
    "RunStatus",
    "STAGES",
    "STAGE_CONTRACT_VERSION",
    "Stage",
    "StageStatus",
    "StageUsage",
    "StartWorkflow",
    "USAGE_SCHEMA_VERSION",
    "UsageCompleteness",
    "UsageDisposition",
    "WORKFLOW_SCHEMA_VERSION",
    "WorkflowMode",
    "WorkflowRunService",
    "WorkflowStatus",
    "WorkflowUsage",
    "canonical_uuid",
    "validate_history_limit",
]
