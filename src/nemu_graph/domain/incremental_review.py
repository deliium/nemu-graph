"""Version-bound review and incremental-edit contracts (IO-free).

A review command binds an explicit human decision to the exact target, round,
candidate, creative head, and incremental parent the reviewer actually saw.
Nothing here touches SQLite, LangGraph, providers, or the filesystem.
"""

from __future__ import annotations

import hashlib
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from nemu_graph.domain.project_codec import encode_json
from nemu_graph.domain.story_plan import Emphasis
from nemu_graph.domain.structural_nemu import NormalizedEdgesV1, TextAnchor
from nemu_graph.domain.values import (
    FrozenDomainModel,
    NonBlankText,
    NonNegativeInt,
    PositiveInt,
    Sha256,
    VersionRef,
    WorkspacePath,
)

INCREMENTAL_REVIEW_SCHEMA_VERSION = 1
MAX_EDIT_ROUNDS = 2
MAX_RETRY_BUDGET = 3
MAX_EDIT_ENTRIES = 32
MAX_OVERRIDE_ENTRIES = 8
MAX_PARTITION_ENTRIES = 32
MAX_PAGE_ASSIGNMENTS = 100

ReviewTargetKind = Literal["concept", "scene", "page", "panel"]
DecisionAction = Literal["approve", "reject", "revise"]
EditKind = Literal[
    "dialogue_placement",
    "layout",
    "panel_regeneration",
    "story_beat",
    "artist_paint",
]
PromptField = Literal[
    "action_focus",
    "emotional_intent",
    "shot_scale",
    "camera_angle",
    "emphasis",
    "pacing",
    "turn_out",
    "reveal",
]


class ConceptReviewTargetV1(FrozenDomainModel):
    """One exact v1-07 concept decision target."""

    kind: Literal["concept"] = "concept"
    slot: NonBlankText
    entry: VersionRef
    approval: VersionRef
    candidate_id: UUID


class SceneReviewTargetV1(FrozenDomainModel):
    """One chapter-scoped story scene."""

    kind: Literal["scene"] = "scene"
    scene_id: NonBlankText


class PageReviewTargetV1(FrozenDomainModel):
    """One stable structural page identity."""

    kind: Literal["page"] = "page"
    page_id: UUID


class PanelReviewTargetV1(FrozenDomainModel):
    """One stable direction panel identity inside its owning page."""

    kind: Literal["panel"] = "panel"
    page_id: UUID
    panel_id: UUID


ReviewTargetV1 = Annotated[
    ConceptReviewTargetV1 | SceneReviewTargetV1 | PageReviewTargetV1 | PanelReviewTargetV1,
    Field(discriminator="kind"),
]


class PublishedBaselineV1(FrozenDomainModel):
    """Exact published direction, structural layout and optional export lineage."""

    kind: Literal["published"] = "published"
    direction_id: Sha256
    layout_id: Sha256
    export_id: Sha256 | None = None
    preset: Literal["manga", "compact"] = "compact"
    direction_binding: Literal["fixture", "structured"] = "fixture"


class AcceptedBaselineV1(FrozenDomainModel):
    """The current accepted incremental manifest for the chapter."""

    kind: Literal["accepted"] = "accepted"
    accepted_revision_id: UUID
    manifest_digest: Sha256


BaselineSelectorV1 = Annotated[
    PublishedBaselineV1 | AcceptedBaselineV1,
    Field(discriminator="kind"),
]


class ReviewRenderOptionsV1(FrozenDomainModel):
    """Pinned render configuration for one review-scoped panel regeneration."""

    recipe_id: NonBlankText
    model: NonBlankText
    model_version: NonBlankText
    seed: NonNegativeInt
    width: PositiveInt
    height: PositiveInt


class RevisionReviewStartV1(FrozenDomainModel):
    """A review run registration bound to one verified baseline."""

    schema_version: Literal[1] = 1
    run_id: UUID
    project_id: UUID
    chapter_id: UUID
    expected_creative_head: UUID
    accepted_incremental_revision_id: UUID | None = None
    target: ReviewTargetV1
    baseline: BaselineSelectorV1
    requester_id: UUID
    retry_budget: int = Field(default=1, strict=True, ge=0, le=MAX_RETRY_BUDGET)
    render: ReviewRenderOptionsV1 | None = None
    concept_run_id: UUID | None = None
    concept_decision_id: UUID | None = None
    concept_slot: NonBlankText | None = None

    @model_validator(mode="after")
    def _concept_refs_are_paired(self) -> RevisionReviewStartV1:
        refs = (self.concept_run_id, self.concept_decision_id, self.concept_slot)
        if any(item is None for item in refs) and any(item is not None for item in refs):
            raise ValueError("concept: incomplete_refs")
        return self

    @model_validator(mode="after")
    def _baseline_matches_parent(self) -> RevisionReviewStartV1:
        if isinstance(self.baseline, AcceptedBaselineV1):
            if self.baseline.accepted_revision_id != self.accepted_incremental_revision_id:
                raise ValueError("baseline: accepted_parent")
        elif self.accepted_incremental_revision_id is not None:
            raise ValueError("baseline: published_parent")
        return self


class PromptOverrideV1(FrozenDomainModel):
    """One bounded typed override over an existing direction projection."""

    field: PromptField
    value: NonBlankText


class PanelRegenerationEditV1(FrozenDomainModel):
    """Regenerate one panel from typed prompt/seed overrides only."""

    kind: Literal["panel_regeneration"] = "panel_regeneration"
    page_id: UUID
    panel_id: UUID
    overrides: tuple[PromptOverrideV1, ...] = Field(default=(), max_length=MAX_OVERRIDE_ENTRIES)
    seed: NonNegativeInt | None = None

    @model_validator(mode="after")
    def _has_a_change(self) -> PanelRegenerationEditV1:
        if not self.overrides and self.seed is None:
            raise ValueError("edit: no_change")
        fields = [override.field for override in self.overrides]
        if len(set(fields)) != len(fields):
            raise ValueError("edit: duplicate_override")
        if self.seed is not None and self.seed > 2**63 - 1:
            raise ValueError("edit: seed_range")
        return self


class DialoguePlacementEditV1(FrozenDomainModel):
    """Move one existing dialogue reservation without touching its text."""

    kind: Literal["dialogue_placement"] = "dialogue_placement"
    page_id: UUID
    panel_id: UUID
    text_id: UUID
    box: NormalizedEdgesV1
    anchor: TextAnchor


class CropWindowV1(FrozenDomainModel):
    """One explicit normalized crop request for a single panel."""

    panel_id: UUID
    edges: NormalizedEdgesV1


class LayoutEditV1(FrozenDomainModel):
    """Select an explicit template and optionally explicit panel crops."""

    kind: Literal["layout"] = "layout"
    page_id: UUID
    template_id: NonBlankText
    crops: tuple[CropWindowV1, ...] = Field(default=(), max_length=MAX_EDIT_ENTRIES)

    @model_validator(mode="after")
    def _crops_are_unique(self) -> LayoutEditV1:
        ids = [crop.panel_id for crop in self.crops]
        if len(set(ids)) != len(ids):
            raise ValueError("edit: duplicate_crop")
        return self


class BeatPartitionV1(FrozenDomainModel):
    """One replacement contiguous partition of existing scene events."""

    beat_id: NonBlankText
    event_ids: tuple[PositiveInt, ...] = Field(min_length=1)
    emphasis: Emphasis | None = None

    @model_validator(mode="after")
    def _events_are_ordered(self) -> BeatPartitionV1:
        if tuple(sorted(set(self.event_ids))) != self.event_ids:
            raise ValueError("edit: partition_order")
        return self


class PageAssignmentV1(FrozenDomainModel):
    """One explicit page assignment for changed beats."""

    page_number: PositiveInt
    beat_ids: tuple[NonBlankText, ...] = Field(min_length=1)


class StoryBeatEditV1(FrozenDomainModel):
    """Change one scene beat's emphasis or repartition its existing events."""

    kind: Literal["story_beat"] = "story_beat"
    scene_id: NonBlankText
    beat_id: NonBlankText
    emphasis: Emphasis | None = None
    partition: tuple[BeatPartitionV1, ...] = Field(default=(), max_length=MAX_PARTITION_ENTRIES)
    page_assignments: tuple[PageAssignmentV1, ...] = Field(
        default=(), max_length=MAX_PAGE_ASSIGNMENTS
    )

    @model_validator(mode="after")
    def _exactly_one_form(self) -> StoryBeatEditV1:
        if (self.emphasis is None) == (not self.partition):
            raise ValueError("edit: story_beat_form")
        if self.partition:
            if not self.page_assignments:
                raise ValueError("edit: page_assignments_required")
            beat_ids = [entry.beat_id for entry in self.partition]
            if len(set(beat_ids)) != len(beat_ids):
                raise ValueError("edit: duplicate_partition_beat")
            assigned = [beat for page in self.page_assignments for beat in page.beat_ids]
            if len(set(assigned)) != len(assigned):
                raise ValueError("edit: duplicate_page_beat")
            if set(assigned) != set(beat_ids):
                raise ValueError("edit: page_assignment_coverage")
            numbers = [page.page_number for page in self.page_assignments]
            if numbers != sorted(set(numbers)):
                raise ValueError("edit: page_assignment_order")
        elif self.page_assignments:
            raise ValueError("edit: unexpected_page_assignments")
        return self


class ArtistPaintEditV1(FrozenDomainModel):
    """An explicit artist PNG snapshot that machine output must never replace."""

    kind: Literal["artist_paint"] = "artist_paint"
    scope: Literal["page", "panel"]
    page_id: UUID
    panel_id: UUID | None = None
    page_slot: NonBlankText
    artist_layer_tag: UUID | None = None
    artist_save_id: UUID
    png_path: WorkspacePath
    png_sha256: Sha256

    @model_validator(mode="after")
    def _ownership_matches_scope(self) -> ArtistPaintEditV1:
        if self.scope == "panel":
            if self.panel_id is None or self.artist_layer_tag is None:
                raise ValueError("edit: panel_ownership")
        elif self.panel_id is not None or self.artist_layer_tag is not None:
            raise ValueError("edit: page_ownership")
        return self


RevisionEditV1 = Annotated[
    DialoguePlacementEditV1
    | LayoutEditV1
    | PanelRegenerationEditV1
    | StoryBeatEditV1
    | ArtistPaintEditV1,
    Field(discriminator="kind"),
]


class RevisionDecisionV1(FrozenDomainModel):
    """One exact human decision over one reviewed candidate."""

    schema_version: Literal[1] = 1
    decision_id: UUID
    review_id: UUID
    round: int = Field(strict=True, ge=0, le=MAX_EDIT_ROUNDS)
    expected_creative_head: UUID
    expected_incremental_revision_id: UUID | None = None
    candidate_id: UUID
    candidate_digest: Sha256
    actor_id: UUID
    action: DecisionAction
    edit: RevisionEditV1 | None = None

    @model_validator(mode="after")
    def _action_matches_edit(self) -> RevisionDecisionV1:
        if self.action == "revise":
            if self.edit is None:
                raise ValueError("decision: edit_required")
            if self.round >= MAX_EDIT_ROUNDS:
                raise ValueError("decision: round_exhausted")
        elif self.edit is not None:
            raise ValueError("decision: edit_forbidden")
        return self


class CandidateRefV1(FrozenDomainModel):
    """One immutable candidate identity and digest."""

    candidate_id: UUID
    digest: Sha256


class OverlaySnapshotV1(FrozenDomainModel):
    """One immutable author overlay snapshot with explicit ownership."""

    slot: NonBlankText
    scope: Literal["page", "panel"]
    page_id: UUID
    panel_id: UUID | None
    owner: Literal["artist", "generated"]
    artifact_id: UUID
    sha256: Sha256
    artist_save_id: UUID | None = None
    artist_layer_tag: UUID | None = None


class CandidateMemberV1(FrozenDomainModel):
    """One content-addressed member of a sealed candidate."""

    member_id: NonBlankText
    kind: Literal["manifest", "preview", "png", "pdf", "ora", "json"]
    sha256: Sha256
    size_bytes: NonNegativeInt
    media_type: NonBlankText


class CandidateManifestV1(FrozenDomainModel):
    """The immutable preview a human approves or rejects."""

    schema_version: Literal[1] = 1
    candidate_id: UUID
    run_id: UUID
    round: int = Field(strict=True, ge=0, le=MAX_EDIT_ROUNDS)
    project_id: UUID
    chapter_id: UUID
    creative_head: UUID
    accepted_parent: UUID | None
    materialization_parent: UUID | None
    baseline_digest: Sha256
    target_kind: ReviewTargetKind
    target_digest: Sha256
    required_nodes: tuple[NonBlankText, ...] = ()
    reused_nodes: tuple[NonBlankText, ...] = ()
    removed_nodes: tuple[NonBlankText, ...] = ()
    members: tuple[CandidateMemberV1, ...] = Field(min_length=1)
    overlays: tuple[OverlaySnapshotV1, ...] = ()
    preview_member_id: NonBlankText

    @model_validator(mode="after")
    def _preview_member_exists(self) -> CandidateManifestV1:
        if self.preview_member_id not in {member.member_id for member in self.members}:
            raise ValueError("candidate: preview_member")
        return self


class StageReceiptV1(FrozenDomainModel):
    """One durable stage disposition and verified output reference."""

    run_id: UUID
    round: int = Field(strict=True, ge=0, le=MAX_EDIT_ROUNDS)
    node_stage: NonBlankText
    node_scope: NonBlankText
    content_key: Sha256
    artifact_id: UUID
    digest: Sha256
    disposition: Literal["required", "reused"]


class AttemptRecordV1(FrozenDomainModel):
    """One bounded provider attempt keyed by effect identity and ordinal."""

    run_id: UUID
    round: int = Field(strict=True, ge=0, le=MAX_EDIT_ROUNDS)
    effect_key: Sha256
    ordinal: PositiveInt
    stage: NonBlankText
    node_scope: NonBlankText
    state: Literal["reserved", "completed", "failed", "ambiguous"]
    credit_consumed: bool
    input_tokens: NonNegativeInt | None = None
    output_tokens: NonNegativeInt | None = None
    latency_ms: NonNegativeInt | None = None
    error_code: NonBlankText | None = None


class GenerationRequirementV1(FrozenDomainModel):
    """One external render requirement, distinct from a human review gate."""

    requirement_id: UUID
    run_id: UUID
    round: int = Field(strict=True, ge=0, le=MAX_EDIT_ROUNDS)
    effect_key: Sha256
    panel_scope: NonBlankText
    draft_id: UUID
    binding: NonBlankText
    status: Literal["waiting", "published", "failed", "cancelled", "stale"]
    media_digest: Sha256 | None = None


class ReviewRunRecordV1(FrozenDomainModel):
    """Durable registration for one review thread."""

    schema_version: Literal[1] = 1
    run_id: UUID
    project_id: UUID
    chapter_id: UUID
    request_digest: Sha256
    requester_id: UUID
    target: ReviewTargetV1
    creative_head: UUID
    accepted_parent: UUID | None
    baseline_kind: Literal["published", "accepted"]
    retry_budget: int = Field(strict=True, ge=0, le=MAX_RETRY_BUDGET)
    render: ReviewRenderOptionsV1 | None = None
    status: Literal["running", "interrupted", "completed", "rejected", "failed"]


class RoundRecordV1(FrozenDomainModel):
    """One reviewed candidate round."""

    run_id: UUID
    round: int = Field(strict=True, ge=0, le=MAX_EDIT_ROUNDS)
    review_id: UUID
    candidate_id: UUID
    candidate_digest: Sha256
    status: Literal["prepared", "reviewing", "approved", "rejected", "superseded"]
    materialization_parent: UUID | None
    accepted_parent: UUID | None


class DecisionRecordV1(FrozenDomainModel):
    """One journaled decision and its recorded outcome."""

    decision_id: UUID
    run_id: UUID
    round: int = Field(strict=True, ge=0, le=MAX_EDIT_ROUNDS)
    command_digest: Sha256
    actor_id: UUID
    intent_digest: Sha256
    expected_head: UUID
    expected_parent: UUID | None
    candidate_id: UUID
    candidate_digest: Sha256
    action: DecisionAction
    outcome: Literal["applied", "conflict"] | None
    interrupt_id: NonBlankText | None
    edit: RevisionEditV1 | None = None


class AcceptedRevisionV1(FrozenDomainModel):
    """The current accepted incremental pointer for one chapter."""

    chapter_id: UUID
    revision_id: UUID
    run_id: UUID
    round: int = Field(strict=True, ge=0, le=MAX_EDIT_ROUNDS)
    manifest_digest: Sha256
    accepted_parent: UUID | None


def canonical_review_bytes(model: FrozenDomainModel) -> bytes:
    """Canonical JSON bytes for review contracts and identity digests."""

    return encode_json(model)


def review_digest(model: FrozenDomainModel) -> str:
    return hashlib.sha256(canonical_review_bytes(model)).hexdigest()


def normalized_intent_digest(decision: RevisionDecisionV1) -> str:
    """Digest only the typed intent, never reviewer notes or file bytes."""

    payload = {
        "action": decision.action,
        "round": decision.round,
        "edit": None if decision.edit is None else decision.edit.model_dump(mode="json"),
    }
    encoded = encode_json(
        _JsonEnvelope.model_validate({"type": "revision_intent", "payload": payload})
    )
    return hashlib.sha256(encoded).hexdigest()


class _JsonEnvelope(FrozenDomainModel):
    type: Literal["revision_intent"] = "revision_intent"
    payload: dict[str, object]


__all__ = [
    "AcceptedBaselineV1",
    "AcceptedRevisionV1",
    "ArtistPaintEditV1",
    "BaselineSelectorV1",
    "BeatPartitionV1",
    "CandidateRefV1",
    "ConceptReviewTargetV1",
    "CropWindowV1",
    "DecisionAction",
    "DecisionRecordV1",
    "DialoguePlacementEditV1",
    "EditKind",
    "INCREMENTAL_REVIEW_SCHEMA_VERSION",
    "LayoutEditV1",
    "MAX_EDIT_ROUNDS",
    "MAX_RETRY_BUDGET",
    "PageAssignmentV1",
    "PageReviewTargetV1",
    "PanelRegenerationEditV1",
    "PanelReviewTargetV1",
    "PromptOverrideV1",
    "PublishedBaselineV1",
    "ReviewRenderOptionsV1",
    "ReviewRunRecordV1",
    "ReviewTargetV1",
    "RevisionDecisionV1",
    "RevisionEditV1",
    "RevisionReviewStartV1",
    "RoundRecordV1",
    "SceneReviewTargetV1",
    "StoryBeatEditV1",
    "canonical_review_bytes",
    "normalized_intent_digest",
    "review_digest",
]
