"""Transport-neutral workflow-run requests, results, and service protocol.

These DTOs are deliberately independent of LangGraph, SQLite, and provider
libraries so that a CLI or a future editor adapter can share them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Literal, Protocol
from uuid import UUID

from pydantic import Field, model_validator

from nemu_graph.domain.concepts import (
    ConceptDecisionResultV1,
    ConceptRegistrationV1,
    ConceptReviewCommandV1,
)
from nemu_graph.domain.continuity import (
    CONTINUITY_RECIPE_VERSION,
    CONTINUITY_SCHEMA_VERSION,
    ContinuityArtifactV1,
)
from nemu_graph.domain.execution import CancellationToken
from nemu_graph.domain.panel_direction import PageDirectionV1, PanelDirectionManifestV1
from nemu_graph.domain.story_plan import StoryPlan, StoryPlanOptions
from nemu_graph.domain.values import FrozenDomainModel, PositiveInt, Sha256, VersionRef
from nemu_graph.domain.visual_bible import (
    ConceptTrack,
    ConceptVersion,
    EntrySubject,
    SheetKind,
    validate_track,
)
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
    "concept_brief",
    "concept_candidates",
    "concept_review",
]
StageStatus = Literal["pending", "done", "skipped", "retry_pending", "failed", "rejected"]
RunStatus = Literal["ready", "interrupted", "recoverable", "completed", "rejected", "failed"]
WorkflowMode = Literal["structural", "comfyui"]
GenerationMode = Literal[
    "offline",
    "structured",
    "story-plan",
    "visual-continuity",
    "visual-development",
    "panel-direction",
]
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
StoryPlanUnitKind = Literal["segmentation", "scene", "direction_page"]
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
CONCEPT_STAGES: tuple[Stage, ...] = (
    "load",
    "concept_brief",
    "concept_candidates",
    "concept_review",
)
CONCEPT_ARTIFACT_STAGES: tuple[Stage, ...] = ("concept_brief", "concept_candidates")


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
class ContinuityRunInputs:
    """Immutable selectors binding one continuity run to its pinned inputs."""

    story_plan_run_id: UUID
    story_plan_id: str
    input_sha256: str
    storyboard_sha256: str
    catalog_sha256: str
    recipe_version: int = CONTINUITY_RECIPE_VERSION

    def __post_init__(self) -> None:
        canonical_uuid(self.story_plan_run_id)
        for name in (
            "story_plan_id",
            "input_sha256",
            "storyboard_sha256",
            "catalog_sha256",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not _SHA256.fullmatch(value):
                raise InvalidDataError("continuity input digest is invalid")
        if type(self.recipe_version) is not int or self.recipe_version != CONTINUITY_RECIPE_VERSION:
            raise InvalidDataError("continuity recipe version is unsupported")


ConceptPlanner = Literal["structured", "fixture"]
ConceptMedia = Literal["artist", "fixture"]


class ConceptRunInputsV1(FrozenDomainModel):
    """Immutable public selectors for the standalone concept recipe."""

    recipe_version: ConceptVersion = 1
    story_plan_id: Sha256
    story_plan_base: UUID
    storyboard_sha256: Sha256
    track: ConceptTrack
    subject: EntrySubject
    sheet_kinds: tuple[SheetKind, ...]
    input_sha256: Sha256
    planner: ConceptPlanner
    media: ConceptMedia
    fixture_replies_sha256: Sha256 | None = None
    artist_manifest_sha256: Sha256 | None = None
    reference_fingerprints: tuple[Sha256, ...] = Field(default=(), max_length=8)

    @model_validator(mode="after")
    def _validate_selectors(self) -> ConceptRunInputsV1:
        validate_track(self.track, self.subject.kind, self.sheet_kinds)
        if (self.planner == "fixture") != (self.fixture_replies_sha256 is not None):
            raise ValueError("concept: fixture_planner_digest")
        if (self.media == "artist") != (self.artist_manifest_sha256 is not None):
            raise ValueError("concept: artist_media_digest")
        if self.reference_fingerprints != tuple(sorted(set(self.reference_fingerprints))):
            raise ValueError("concept: unordered_reference_fingerprints")
        return self


@dataclass(frozen=True, slots=True)
class DirectionSeedRefV1:
    """One one-based page reference to an immutable registered seed digest."""

    page_number: int
    seed_sha256: str

    def __post_init__(self) -> None:
        if type(self.page_number) is not int or self.page_number < 1:
            raise InvalidDataError("direction page number is invalid")
        if not isinstance(self.seed_sha256, str) or not _SHA256.fullmatch(self.seed_sha256):
            raise InvalidDataError("direction seed digest is invalid")


class DirectionRunInputsV1(FrozenDomainModel):
    """Immutable selectors for one panel-direction recipe run."""

    recipe_version: Literal[1] = 1
    story_plan_id: Sha256
    continuity_id: Sha256
    visual_revision_id: UUID
    seed_digests: tuple[DirectionSeedRefV1, ...] = Field(min_length=1, max_length=100)
    parent_direction_id: Sha256 | None = None
    redirected_page_number: PositiveInt | None = None
    redirect_input_digest: Sha256 | None = None
    continuity_run_id: UUID | None = None
    script_sha256: Sha256 | None = None
    continuity_input_sha256: Sha256 | None = None

    @model_validator(mode="after")
    def _selectors_are_consistent(self) -> DirectionRunInputsV1:
        pages = [item.page_number for item in self.seed_digests]
        if pages != list(range(1, len(pages) + 1)):
            raise ValueError("direction: seed_order")
        redirect_fields = (
            self.parent_direction_id,
            self.redirected_page_number,
            self.redirect_input_digest,
        )
        if any(item is None for item in redirect_fields) and not all(
            item is None for item in redirect_fields
        ):
            raise ValueError("direction: redirect_pairing")
        if self.redirected_page_number is not None and self.redirected_page_number > len(pages):
            raise ValueError("direction: redirected_page")
        pinned = (
            self.continuity_run_id,
            self.script_sha256,
            self.continuity_input_sha256,
        )
        if any(item is None for item in pinned) and not all(item is None for item in pinned):
            raise ValueError("direction: pinned_inputs")
        return self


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
    story_options: StoryPlanOptions | None = None
    continuity: ContinuityRunInputs | None = None
    concept: ConceptRunInputsV1 | None = None
    direction: DirectionRunInputsV1 | None = None

    def __post_init__(self) -> None:
        for name in ("run_id", "project_id", "chapter_id", "revision_id"):
            canonical_uuid(getattr(self, name))
        if self.mode not in ("structural", "comfyui"):
            raise InvalidDataError("workflow mode is invalid")
        if self.generation_mode not in (
            "offline",
            "structured",
            "story-plan",
            "visual-continuity",
            "visual-development",
            "panel-direction",
        ):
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
        if self.generation_mode == "story-plan":
            if self.mode != "structural":
                raise InvalidDataError("story plan mode requires structural composition")
            if self.develop_concept or self.require_concept_approval:
                raise InvalidDataError("story plan mode forbids concept selectors")
            if self.continuity is not None:
                raise InvalidDataError("continuity inputs require the continuity mode")
        elif self.story_options is not None:
            raise InvalidDataError("story plan options require the story-plan mode")
        if self.generation_mode == "visual-continuity":
            if self.mode != "structural":
                raise InvalidDataError("continuity mode requires structural composition")
            if self.develop_concept or self.require_concept_approval:
                raise InvalidDataError("continuity mode forbids concept selectors")
            if self.continuity is None:
                raise InvalidDataError("continuity inputs are required")
        elif self.continuity is not None:
            raise InvalidDataError("continuity inputs require the continuity mode")
        if self.generation_mode == "visual-development":
            if self.mode != "structural":
                raise InvalidDataError("visual development requires structural composition")
            if self.develop_concept or self.require_concept_approval:
                raise InvalidDataError("visual development forbids legacy concept selectors")
            if not isinstance(self.concept, ConceptRunInputsV1):
                raise InvalidDataError("visual development inputs are required")
        elif self.concept is not None:
            raise InvalidDataError("visual development inputs require the visual-development mode")
        if self.generation_mode == "panel-direction":
            if self.mode != "structural":
                raise InvalidDataError("panel direction requires structural composition")
            if self.develop_concept or self.require_concept_approval:
                raise InvalidDataError("panel direction forbids concept selectors")
            if not isinstance(self.direction, DirectionRunInputsV1):
                raise InvalidDataError("panel direction inputs are required")
        elif self.direction is not None:
            raise InvalidDataError("panel direction inputs require the panel-direction mode")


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
class ConceptReviewPrompt:
    interrupt_id: str
    review_id: UUID
    round: int
    package_id: str
    expected_head: UUID
    expected_entry: VersionRef | None

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": "visual_development_review",
            "interrupt_id": self.interrupt_id,
            "review_id": str(self.review_id),
            "round": self.round,
            "package_id": self.package_id,
            "expected_head": str(self.expected_head),
            "expected_entry": (
                None if self.expected_entry is None else self.expected_entry.model_dump(mode="json")
            ),
        }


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
    slot: int | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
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
        if self.slot is not None:
            payload["slot"] = self.slot
        return payload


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
        completed = sum(1 for attempt in self.attempts if attempt.outcome == "completed")
        missing = sum(
            1
            for attempt in self.attempts
            if attempt.input_tokens is None or attempt.output_tokens is None
        )
        hits = 1 if self.cache_hit else 0
        misses = 1 if self.attempts_count and not self.cache_hit else 0
        denominator = hits + misses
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
            "dispatch_attempts": self.attempts_count,
            "provider_attempts_completed": completed,
            "input_tokens_known": self.known_input_tokens,
            "output_tokens_known": self.known_output_tokens,
            "usage_missing_attempts": missing,
            "tokens_complete": (
                None not in (self.input_tokens, self.output_tokens)
                and self.completeness == "complete"
            ),
            "cache_hits": hits,
            "cache_misses": misses,
            "cache_hit_rate": (hits / denominator) if denominator else None,
            "replayed_units": 0,
            "reused_units": 0,
            "timing_ms": {
                "stage": self.elapsed_ms,
                "provider": self.elapsed_ms,
                "cache_lookup": self.cache_lookup_ms,
            },
        }


@dataclass(frozen=True, slots=True)
class UnitUsage:
    """One story-planning unit's accounting row, ordered by stage then slot."""

    stage: Stage
    slot: int
    kind: StoryPlanUnitKind | Literal["concept_brief"]
    usage: StageUsage

    def to_dict(self) -> dict[str, object]:
        payload = self.usage.to_dict()
        payload["slot"] = self.slot
        payload["kind"] = self.kind
        return payload


@dataclass(frozen=True, slots=True)
class WorkflowUsage:
    """Per-stage usage and cost report for one durable run."""

    run_id: UUID
    generation_mode: GenerationMode | None
    stages: tuple[StageUsage, ...]
    schema_version: int = USAGE_SCHEMA_VERSION
    stage_order: tuple[Stage, ...] = field(default=("script_parse", "narrative_plan", "continuity"))
    units: tuple[UnitUsage, ...] = ()

    def to_dict(self) -> dict[str, object]:
        order = {stage: index for index, stage in enumerate(self.stage_order)}
        rows = sorted(self.stages, key=lambda row: order.get(row.stage, len(order)))
        payload: dict[str, object] = {
            "schema_version": self.schema_version,
            "run_id": str(self.run_id),
            "generation_mode": self.generation_mode,
            "stages": [row.to_dict() for row in rows],
        }
        stage_rows = [row.to_dict() for row in rows]
        payload["aggregate"] = {
            "dispatch_attempts": sum(_int_row(row, "dispatch_attempts") for row in stage_rows),
            "provider_attempts_completed": sum(
                _int_row(row, "provider_attempts_completed") for row in stage_rows
            ),
            "input_tokens_known": _sum_optional(stage_rows, "input_tokens_known"),
            "output_tokens_known": _sum_optional(stage_rows, "output_tokens_known"),
            "usage_missing_attempts": sum(
                _int_row(row, "usage_missing_attempts") for row in stage_rows
            ),
            "tokens_complete": bool(stage_rows)
            and all(bool(row["tokens_complete"]) for row in stage_rows),
            "estimated_cost_usd": _sum_cost(stage_rows),
            "cache_hits": sum(_int_row(row, "cache_hits") for row in stage_rows),
            "cache_misses": sum(_int_row(row, "cache_misses") for row in stage_rows),
            "cache_hit_rate": _rate(stage_rows),
            "replayed_units": 0,
            "reused_units": sum(_int_row(row, "reused_units") for row in stage_rows),
            "timing_ms": {
                "stage": _sum_optional(stage_rows, "elapsed_ms"),
                "provider": _sum_optional(stage_rows, "elapsed_ms"),
                "cache_lookup": _sum_optional(stage_rows, "cache_lookup_ms"),
            },
        }
        if self.units:
            payload["units"] = [
                row.to_dict()
                for row in sorted(
                    self.units, key=lambda row: (order.get(row.stage, len(order)), row.slot)
                )
            ]
        return payload


def _int_row(row: dict[str, object], key: str) -> int:
    value = row.get(key)
    return value if isinstance(value, int) else 0


def _sum_optional(rows: list[dict[str, object]], key: str) -> int | None:
    values = [row.get(key) for row in rows]
    if any(value is None for value in values):
        return None
    total = 0
    for value in values:
        if isinstance(value, int):
            total += value
    return total


def _sum_cost(rows: list[dict[str, object]]) -> str | None:
    values = [row.get("estimated_cost_usd") for row in rows]
    if any(value is None for value in values):
        return None
    try:
        return str(sum((Decimal(str(value)) for value in values), Decimal("0")))
    except (InvalidOperation, ValueError):
        return None


def _rate(rows: list[dict[str, object]]) -> float | None:
    hits = sum(_int_row(row, "cache_hits") for row in rows)
    misses = sum(_int_row(row, "cache_misses") for row in rows)
    return hits / (hits + misses) if hits + misses else None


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
    concept_review: ConceptReviewPrompt | None = None
    concept_round: int | None = None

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
                for stage in (STAGES if self.concept_round is None else CONCEPT_STAGES)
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
        if self.concept_round is not None:
            payload["concept_round"] = self.concept_round
            payload["concept_review"] = (
                None if self.concept_review is None else self.concept_review.to_dict()
            )
        return payload


def validate_history_limit(history_limit: int) -> int:
    if type(history_limit) is not int:
        raise InvalidDataError("history limit is invalid")
    if not 0 <= history_limit <= MAX_HISTORY_LIMIT:
        raise InvalidDataError("history limit is invalid")
    return history_limit


@dataclass(frozen=True, slots=True)
class StoryPlanResult:
    """One independently readable published StoryPlan."""

    plan_id: str
    revision_id: UUID
    plan: StoryPlan

    def to_dict(self) -> dict[str, object]:
        return {
            "plan_id": self.plan_id,
            "story_plan": self.plan.model_dump(mode="json"),
        }


@dataclass(frozen=True, slots=True)
class ContinuityResult:
    """One independently readable published continuity artifact."""

    continuity_id: str
    schema_version: int = CONTINUITY_SCHEMA_VERSION
    artifact: ContinuityArtifactV1 = field(kw_only=True)

    def to_dict(self) -> dict[str, object]:
        return {
            "continuity_id": self.continuity_id,
            "continuity": self.artifact.model_dump(mode="json"),
        }


@dataclass(frozen=True, slots=True)
class DirectionResult:
    """One verified direction manifest, optionally with one selected page."""

    direction_id: str
    manifest: PanelDirectionManifestV1
    page: PageDirectionV1 | None = None
    page_sha256: str | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "direction_id": self.direction_id,
            "manifest": self.manifest.model_dump(mode="json"),
        }
        if self.page is not None:
            payload["page_number"] = self.page.page_number
            payload["page_sha256"] = self.page_sha256
            payload["page"] = self.page.model_dump(mode="json")
        return payload


class WorkflowRunService(Protocol):
    """Reusable in-process service surface for callers such as the CLI."""

    def start(
        self,
        request: StartWorkflow,
        *,
        script_path: str | None = None,
        continuity_input_path: str | None = None,
        concept_registration: ConceptRegistrationV1 | None = None,
        direction_registration: object | None = None,
        cancellation: CancellationToken | None = None,
    ) -> WorkflowStatus: ...

    def status(self, run_id: UUID, *, history_limit: int = 0) -> WorkflowStatus: ...

    def resume(
        self,
        run_id: UUID,
        request: ApprovalResume | ContinueRun,
        *,
        script_path: str | None = None,
        continuity_input_path: str | None = None,
        cancellation: CancellationToken | None = None,
    ) -> WorkflowStatus: ...

    def usage(self, run_id: UUID) -> WorkflowUsage: ...

    def registered_request(self, run_id: UUID) -> StartWorkflow | None: ...

    def concept_decide(
        self,
        run_id: UUID,
        interrupt_id: str,
        command: ConceptReviewCommandV1,
        *,
        cancellation: CancellationToken | None = None,
    ) -> ConceptDecisionResultV1: ...

    def story_plan(
        self,
        *,
        run_id: UUID | None = None,
        plan_id: str | None = None,
    ) -> StoryPlanResult: ...

    def continuity(
        self,
        *,
        run_id: UUID,
    ) -> ContinuityResult: ...

    def direction(
        self,
        *,
        run_id: UUID | None = None,
        direction_id: str | None = None,
        page: int | None = None,
    ) -> DirectionResult: ...


__all__ = [
    "ApprovalDecision",
    "ApprovalPrompt",
    "ApprovalResume",
    "ArtifactPointer",
    "AttemptUsage",
    "CheckpointSummary",
    "ConceptRunInputsV1",
    "ContinueRun",
    "ContinuityResult",
    "ContinuityRunInputs",
    "ARTIFACT_STAGES",
    "DirectionResult",
    "DirectionRunInputsV1",
    "DirectionSeedRefV1",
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
    "StoryPlanResult",
    "StoryPlanUnitKind",
    "UnitUsage",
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
