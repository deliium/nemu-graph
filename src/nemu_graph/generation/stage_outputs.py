"""Strict, bounded structured outputs for the three generation stages.

Draft models are the provider-facing contract. Normalized models add locally
assigned stable keys and are the only payload persisted in the effect receipt.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from nemu_graph.domain.values import DomainModel, NonBlankText

SpanId = Annotated[str, Field(pattern=r"^sp[0-9]{4}$")]
SceneKey = Annotated[str, Field(pattern=r"^s[0-9]{3}$")]
CandidateKey = Annotated[str, Field(pattern=r"^s[0-9]{3}b[0-9]{3}$")]
PlanBeatKey = Annotated[str, Field(pattern=r"^p[0-9]{3}$")]
Severity = Literal["info", "warning", "error"]
IssueKind = Literal["missing_state", "contradiction", "unresolved_reference", "other"]
StateAttribute = Literal["location", "possession", "knowledge", "condition"]

IntentText = Annotated[NonBlankText, Field(max_length=500)]
LabelText = Annotated[NonBlankText, Field(max_length=120)]
StateValueText = Annotated[NonBlankText, Field(max_length=200)]
SuggestionText = Annotated[NonBlankText, Field(max_length=500)]

MAX_SCENES = 32
MAX_CANDIDATES = 16
MAX_BEATS = 64
MAX_ISSUES = 16
MAX_LABELS = 8
MAX_STATE_FACTS = 8


class BeatCandidateDraft(DomainModel):
    intent: IntentText
    source_span_ids: tuple[SpanId, ...] = Field(default=(), max_length=8)


class SceneDraft(DomainModel):
    intent: IntentText
    source_span_ids: tuple[SpanId, ...] = Field(default=(), max_length=8)
    location_label: LabelText | None = None
    character_labels: tuple[LabelText, ...] = Field(default=(), max_length=MAX_LABELS)
    beat_candidates: tuple[BeatCandidateDraft, ...] = Field(default=(), max_length=MAX_CANDIDATES)


class ParsedScriptDraftV1(DomainModel):
    schema_version: Literal[1]
    scenes: tuple[SceneDraft, ...] = Field(default=(), max_length=MAX_SCENES)


class BeatCandidate(DomainModel):
    candidate_key: CandidateKey
    intent: IntentText
    source_span_ids: tuple[SpanId, ...] = ()


class ParsedScene(DomainModel):
    scene_key: SceneKey
    intent: IntentText
    source_span_ids: tuple[SpanId, ...] = ()
    location_label: LabelText | None = None
    location_id: UUID | None = None
    character_labels: tuple[LabelText, ...] = ()
    character_ids: tuple[UUID, ...] = ()
    beat_candidates: tuple[BeatCandidate, ...] = ()


class ParsedScriptV1(DomainModel):
    schema_version: Literal[1]
    scenes: tuple[ParsedScene, ...] = ()


class StateFact(DomainModel):
    subject_id: UUID | None = None
    attribute: StateAttribute
    value: StateValueText


class PlanBeatDraft(DomainModel):
    candidate_key: CandidateKey
    objective: IntentText
    character_ids: tuple[UUID, ...] = Field(default=(), max_length=MAX_LABELS)
    location_id: UUID | None = None
    state_before: tuple[StateFact, ...] = Field(default=(), max_length=MAX_STATE_FACTS)
    state_after: tuple[StateFact, ...] = Field(default=(), max_length=MAX_STATE_FACTS)


class NarrativePlanDraftV1(DomainModel):
    schema_version: Literal[1]
    beats: tuple[PlanBeatDraft, ...] = Field(default=(), max_length=MAX_BEATS)


class PlanBeat(DomainModel):
    beat_key: PlanBeatKey
    candidate_key: CandidateKey
    objective: IntentText
    character_ids: tuple[UUID, ...] = ()
    location_id: UUID | None = None
    state_before: tuple[StateFact, ...] = ()
    state_after: tuple[StateFact, ...] = ()


class NarrativePlanV1(DomainModel):
    schema_version: Literal[1]
    beats: tuple[PlanBeat, ...] = ()


class ContinuityIssue(DomainModel):
    beat_key: PlanBeatKey
    severity: Severity
    kind: IssueKind
    suggestion: SuggestionText


class ContinuityReportV1(DomainModel):
    schema_version: Literal[1]
    issues: tuple[ContinuityIssue, ...] = Field(default=(), max_length=MAX_ISSUES)


__all__ = [
    "BeatCandidate",
    "BeatCandidateDraft",
    "CandidateKey",
    "ContinuityIssue",
    "ContinuityReportV1",
    "MAX_BEATS",
    "MAX_CANDIDATES",
    "MAX_ISSUES",
    "MAX_LABELS",
    "MAX_SCENES",
    "MAX_STATE_FACTS",
    "NarrativePlanDraftV1",
    "NarrativePlanV1",
    "ParsedScene",
    "ParsedScriptDraftV1",
    "ParsedScriptV1",
    "PlanBeat",
    "PlanBeatDraft",
    "PlanBeatKey",
    "SceneDraft",
    "SceneKey",
    "SpanId",
    "StateFact",
]
