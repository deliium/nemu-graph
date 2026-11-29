"""Transport-neutral workflow-run requests, results, and service protocol.

These DTOs are deliberately independent of LangGraph, SQLite, and provider
libraries so that a CLI or a future editor adapter can share them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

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
ApprovalDecision = Literal["approve", "reject"]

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

    def __post_init__(self) -> None:
        for name in ("run_id", "project_id", "chapter_id", "revision_id"):
            canonical_uuid(getattr(self, name))
        if self.mode not in ("structural", "comfyui"):
            raise InvalidDataError("workflow mode is invalid")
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

    def start(self, request: StartWorkflow) -> WorkflowStatus: ...

    def status(self, run_id: UUID, *, history_limit: int = 0) -> WorkflowStatus: ...

    def resume(
        self,
        run_id: UUID,
        request: ApprovalResume | ContinueRun,
    ) -> WorkflowStatus: ...


__all__ = [
    "ApprovalDecision",
    "ApprovalPrompt",
    "ApprovalResume",
    "ArtifactPointer",
    "CheckpointSummary",
    "ContinueRun",
    "ARTIFACT_STAGES",
    "MAX_HISTORY_LIMIT",
    "MAX_RETRY_BUDGET",
    "MAX_WARNING_CODES",
    "RunStatus",
    "STAGES",
    "STAGE_CONTRACT_VERSION",
    "Stage",
    "StageStatus",
    "StartWorkflow",
    "WORKFLOW_SCHEMA_VERSION",
    "WorkflowMode",
    "WorkflowRunService",
    "WorkflowStatus",
    "canonical_uuid",
    "validate_history_limit",
]
