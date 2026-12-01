"""Versioned concept input, comparison, review, and dependency contracts."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import Annotated, Literal
from uuid import UUID, uuid5

from pydantic import ConfigDict, Field, ValidationError, model_validator

from nemu_graph.domain.assets import AssetManifest, CatalogBlobRef, ConceptAsset
from nemu_graph.domain.project_codec import decode_json_object, encode_json, validated_for_write
from nemu_graph.domain.revisions import ArtifactRef
from nemu_graph.domain.values import (
    FrozenDomainModel,
    NonBlankText,
    PositiveInt,
    Sha256,
    VersionRef,
    WorkspacePath,
)
from nemu_graph.domain.visual_bible import (
    ApprovalDecision,
    ConceptBrief,
    ConceptFactId,
    ConceptFactV1,
    ConceptSourcePinV1,
    ConceptSuggestionV1,
    ConceptText,
    ConceptTrack,
    ConceptVersion,
    DesignVariant,
    EntrySubject,
    EntrySubjectKind,
    SheetKind,
    StoryEventConceptSource,
    StyleGuide,
    VisualBibleEntry,
    validate_design_variant,
    validate_track,
)

CONCEPT_NAMESPACE = UUID("898528b6-9749-50a6-a167-a23aaee22fd3")
MAX_CONCEPT_INPUT_BYTES = 64 * 1024
MAX_CONCEPT_PACKAGE_BYTES = 256 * 1024
ConceptRound = Annotated[int, Field(strict=True, ge=0, le=2)]
ConceptAction = Literal["approve", "reject", "revise"]
ConceptCandidateStatus = Literal["draft", "candidate", "approved", "superseded", "rejected"]


class _ConceptDocument(FrozenDomainModel):
    model_config = ConfigDict(strict=True)
    schema_version: ConceptVersion = 1


class AuthoredConceptFactV1(FrozenDomainModel):
    id: ConceptFactId
    text: ConceptText
    event_id: PositiveInt | None = None


class ConceptRequirementBindingV1(FrozenDomainModel):
    requirement_index: Annotated[int, Field(strict=True, ge=0)]
    event_ids: Annotated[tuple[PositiveInt, ...], Field(min_length=1, max_length=24)]

    @model_validator(mode="after")
    def _ordered_event_ids(self) -> ConceptRequirementBindingV1:
        _require_sorted_unique(self.event_ids)
        return self


class ConceptInputV1(_ConceptDocument):
    story_plan_id: Sha256
    track: ConceptTrack
    subject: EntrySubject
    sheet_kinds: Annotated[tuple[SheetKind, ...], Field(min_length=1, max_length=3)]
    scene_ids: Annotated[tuple[ConceptText, ...], Field(max_length=24)] = ()
    facts: Annotated[tuple[AuthoredConceptFactV1, ...], Field(max_length=24)] = ()
    constraints: Annotated[tuple[ConceptText, ...], Field(max_length=12)] = ()
    catalog_fields: Annotated[
        tuple[Literal["name", "label", "description"], ...], Field(max_length=3)
    ] = ()
    requirement_bindings: Annotated[
        tuple[ConceptRequirementBindingV1, ...], Field(max_length=24)
    ] = ()
    reference_subjects: tuple[EntrySubject, ...] = Field(default=(), max_length=8)
    reference_assets: tuple[VersionRef, ...] = Field(default=(), max_length=8)

    @model_validator(mode="after")
    def _validate_input(self) -> ConceptInputV1:
        validate_track(self.track, self.subject.kind, self.sheet_kinds)
        _require_sorted_unique(tuple(fact.id for fact in self.facts))
        _require_sorted_unique(self.constraints)
        _require_sorted_unique(self.scene_ids)
        _require_sorted_unique(self.catalog_fields)
        _require_sorted_unique(
            tuple(binding.requirement_index for binding in self.requirement_bindings)
        )
        _require_sorted_unique(tuple(version_key(reference) for reference in self.reference_assets))
        _require_sorted_unique(
            tuple(
                f"{subject.kind}:{subject.ref.id}:{subject.ref.version}"
                if subject.ref is not None
                else subject.kind
                for subject in self.reference_subjects
            )
        )
        if self.catalog_fields and self.subject.ref is None:
            raise ValueError("concept_input: style_has_no_catalog_fields")
        return self


class ConceptAlternativeV1(FrozenDomainModel):
    key: UUID
    label: ConceptText
    description: ConceptText


class ConceptArtistRoundV1(FrozenDomainModel):
    round: ConceptRound
    alternatives: Annotated[tuple[ConceptAlternativeV1, ...], Field(min_length=1, max_length=3)]

    @model_validator(mode="after")
    def _validate_keys(self) -> ConceptArtistRoundV1:
        keys = tuple(item.key for item in self.alternatives)
        if keys != tuple(sorted(set(keys))):
            raise ValueError("concept: unordered_artist_keys")
        return self


class ArtistSheetInputV1(FrozenDomainModel):
    kind: SheetKind
    path: WorkspacePath
    sha256: Sha256


class ArtistAlternativeInputV1(ConceptAlternativeV1):
    sheets: tuple[ArtistSheetInputV1, ...] = Field(default=(), max_length=3)


class ArtistRoundInputV1(FrozenDomainModel):
    round: ConceptRound
    alternatives: Annotated[tuple[ArtistAlternativeInputV1, ...], Field(min_length=1, max_length=3)]


class ArtistMediaManifestV1(_ConceptDocument):
    rounds: Annotated[tuple[ArtistRoundInputV1, ...], Field(min_length=1, max_length=3)]

    @model_validator(mode="after")
    def _validate_manifest(self) -> ArtistMediaManifestV1:
        if tuple(item.round for item in self.rounds) != tuple(range(len(self.rounds))):
            raise ValueError("concept: noncontiguous_artist_rounds")
        for item in self.rounds:
            if len({alternative.key for alternative in item.alternatives}) != len(
                item.alternatives
            ):
                raise ValueError("concept: duplicate_artist_key")
            for alternative in item.alternatives:
                if len({sheet.kind for sheet in alternative.sheets}) != len(alternative.sheets):
                    raise ValueError("concept: duplicate_artist_sheet")
        return self


class ConceptSheetSnapshotV1(FrozenDomainModel):
    round: ConceptRound
    alternative_key: UUID
    kind: SheetKind
    blob: CatalogBlobRef
    width: PositiveInt
    height: PositiveInt
    size_bytes: PositiveInt


class ArtistMediaSnapshotV1(_ConceptDocument):
    manifest_sha256: Sha256
    rounds: Annotated[tuple[ConceptArtistRoundV1, ...], Field(min_length=1, max_length=3)]
    sheets: tuple[ConceptSheetSnapshotV1, ...] = Field(default=(), max_length=27)

    @model_validator(mode="after")
    def _validate_snapshot(self) -> ArtistMediaSnapshotV1:
        if tuple(item.round for item in self.rounds) != tuple(range(len(self.rounds))):
            raise ValueError("concept: noncontiguous_artist_rounds")
        keys = {(round.round, item.key) for round in self.rounds for item in round.alternatives}
        sheet_keys = {(item.round, item.alternative_key, item.kind) for item in self.sheets}
        if len(sheet_keys) != len(self.sheets) or any(
            (item.round, item.alternative_key) not in keys for item in self.sheets
        ):
            raise ValueError("concept: invalid_sheet_snapshot")
        return self


class ConceptReferenceV1(FrozenDomainModel):
    role: Literal["artist_reference", "approved_design"]
    asset: VersionRef
    blob_id: UUID
    sha256: Sha256
    entry: VersionRef | None = None
    approval: VersionRef | None = None

    @model_validator(mode="after")
    def _validate_approval_pins(self) -> ConceptReferenceV1:
        if self.role == "approved_design" and (self.entry is None or self.approval is None):
            raise ValueError("concept: approved_reference_required")
        if self.role == "artist_reference" and (
            self.entry is not None or self.approval is not None
        ):
            raise ValueError("concept: artist_reference_has_approval")
        return self


class ConceptStagedSheetV1(FrozenDomainModel):
    asset: VersionRef
    kind: SheetKind
    width: PositiveInt
    height: PositiveInt
    size_bytes: PositiveInt
    request_sha256: Sha256 | None = None
    references: tuple[ConceptReferenceV1, ...] = Field(default=(), max_length=8)


class ConceptAlternativeReplyV1(FrozenDomainModel):
    key: UUID | None = None
    label: ConceptText | None = None
    pitch: ConceptText
    uncertainties: tuple[ConceptSuggestionV1, ...] = Field(default=(), max_length=8)
    style_guide: StyleGuide | None = None


class ConceptBriefReplyV1(FrozenDomainModel):
    schema_version: ConceptVersion = 1
    title: ConceptText
    summary: ConceptText
    uncertainties: tuple[ConceptSuggestionV1, ...] = Field(default=(), max_length=8)
    proposals: tuple[ConceptSuggestionV1, ...] = Field(default=(), max_length=8)
    alternatives: Annotated[
        tuple[ConceptAlternativeReplyV1, ...], Field(min_length=1, max_length=3)
    ]


class ConceptFixtureRepliesV1(_ConceptDocument):
    rounds: Annotated[tuple[ConceptBriefReplyV1, ...], Field(min_length=1, max_length=3)]


class ConceptRequirementV1(FrozenDomainModel):
    source_id: ConceptFactId
    origin: Literal["catalog", "literal"]
    claim: NonBlankText
    event_ids: Annotated[tuple[PositiveInt, ...], Field(min_length=1)]
    source: StoryEventConceptSource


class ConceptSceneSummaryV1(FrozenDomainModel):
    scene_id: ConceptText
    heading: NonBlankText | None
    event_start: PositiveInt
    event_end: PositiveInt
    beat_count: Annotated[int, Field(strict=True, ge=0)]


class ConceptPlanningSeedV1(_ConceptDocument):
    project_id: UUID
    chapter_id: UUID
    story_plan_id: Sha256
    story_plan_base: UUID
    storyboard_sha256: Sha256
    input_sha256: Sha256
    track: ConceptTrack
    subject: EntrySubject
    sheet_kinds: Annotated[tuple[SheetKind, ...], Field(min_length=1, max_length=3)]
    facts: tuple[ConceptFactV1, ...] = Field(default=(), max_length=24)
    constraints: tuple[ConceptText, ...] = Field(default=(), max_length=12)
    sources: tuple[ConceptSourcePinV1, ...] = Field(default=(), max_length=24)
    requirements: tuple[ConceptRequirementV1, ...] = ()
    scenes: tuple[ConceptSceneSummaryV1, ...] = ()
    reference_fingerprints: tuple[Sha256, ...] = Field(default=(), max_length=8)
    approved_references: tuple[ApplicableConceptV1, ...] = Field(default=(), max_length=8)
    artist_references: tuple[ConceptMediaPinV1, ...] = Field(default=(), max_length=8)
    artist_rounds: tuple[ConceptArtistRoundV1, ...] = Field(default=(), max_length=3)
    fixture: ConceptFixtureRepliesV1 | None = None

    @model_validator(mode="after")
    def _validate_seed(self) -> ConceptPlanningSeedV1:
        validate_track(self.track, self.subject.kind, self.sheet_kinds)
        _require_sorted_unique(self.reference_fingerprints)
        if tuple(item.round for item in self.artist_rounds) != tuple(
            range(len(self.artist_rounds))
        ):
            raise ValueError("concept: noncontiguous_artist_rounds")
        return self


class ConceptFeedbackV1(FrozenDomainModel):
    decision_sha256: Sha256
    candidate_sha256: Sha256
    candidate: VersionRef
    summary: ConceptText
    note: NonBlankText

    @model_validator(mode="after")
    def _bound_note(self) -> ConceptFeedbackV1:
        if len(self.note.encode("utf-8")) > 1024:
            raise ValueError("concept: feedback_too_large")
        return self


class ConceptBriefProjectionV1(FrozenDomainModel):
    story_plan_id: Sha256
    track: ConceptTrack
    subject: EntrySubject
    sheet_kinds: tuple[SheetKind, ...]
    facts: tuple[ConceptFactV1, ...]
    sources: tuple[ConceptSourcePinV1, ...]
    constraints: tuple[ConceptText, ...]
    reference_fingerprints: tuple[Sha256, ...]
    requirements: tuple[ConceptRequirementV1, ...]
    scenes: tuple[ConceptSceneSummaryV1, ...]
    media: Literal["artist", "fixture"]
    alternative_keys: tuple[ConceptAlternativeV1, ...] = ()
    feedback: ConceptFeedbackV1 | None = None
    allowed_source_ids: tuple[ConceptFactId, ...]
    omitted_records: Annotated[int, Field(strict=True, ge=0)]


class ConceptRoundInputV1(_ConceptDocument):
    round: ConceptRound
    projection: ConceptBriefProjectionV1
    template_version: Literal["concept-brief-v1"] = "concept-brief-v1"
    projection_sha256: Sha256
    schema_sha256: Sha256
    cache_key: Sha256
    effect_key: Sha256


class ConceptRegistrationV1(_ConceptDocument):
    seed: ConceptPlanningSeedV1
    artist_media: ArtistMediaSnapshotV1 | None = None

    @model_validator(mode="after")
    def _bind_artist_rounds(self) -> ConceptRegistrationV1:
        rounds = () if self.artist_media is None else self.artist_media.rounds
        if self.seed.artist_rounds != rounds:
            raise ValueError("concept: artist_rounds_do_not_match_snapshot")
        if self.artist_media is not None and any(
            sheet.kind not in self.seed.sheet_kinds for sheet in self.artist_media.sheets
        ):
            raise ValueError("concept: unrequested_snapshot_sheet")
        return self


class PlannedAlternativeV1(FrozenDomainModel):
    key: UUID
    label: ConceptText
    description: ConceptText
    advice: ConceptText | None = None
    uncertainties: tuple[ConceptSuggestionV1, ...] = Field(default=(), max_length=8)
    style_guide: StyleGuide | None = None


class PlannedBriefV1(_ConceptDocument):
    brief: ConceptBrief
    alternatives: Annotated[tuple[PlannedAlternativeV1, ...], Field(min_length=1, max_length=3)]


class DesignCandidate(FrozenDomainModel):
    ref: VersionRef
    brief: VersionRef
    variant: VersionRef
    revises_candidate: VersionRef | None = None
    round: ConceptRound
    alternative_key: UUID

    @model_validator(mode="after")
    def _revision_link(self) -> DesignCandidate:
        if (self.revises_candidate is None) != (self.round == 0):
            raise ValueError("candidate: revision_link")
        if self.revises_candidate == self.ref:
            raise ValueError("candidate: self_revision")
        return self


class CandidatePackageV1(_ConceptDocument):
    round: ConceptRound
    brief: ConceptBrief
    candidates: Annotated[tuple[DesignCandidate, ...], Field(min_length=1, max_length=3)]
    variants: Annotated[tuple[DesignVariant, ...], Field(min_length=1, max_length=3)]
    assets: Annotated[tuple[ConceptAsset, ...], Field(max_length=9)] = ()
    alternatives: tuple[PlannedAlternativeV1, ...] = Field(default=(), max_length=3)
    media: tuple[ConceptStagedSheetV1, ...] = Field(default=(), max_length=9)

    @model_validator(mode="after")
    def _validate_links(self) -> CandidatePackageV1:
        if self.brief.design is None:
            raise ValueError("candidates: unstructured_brief")
        brief_ref = VersionRef(id=self.brief.id, version=self.brief.version)
        _require_sorted_unique(tuple(version_key(candidate.ref) for candidate in self.candidates))
        keys = {candidate.alternative_key for candidate in self.candidates}
        if len(keys) != len(self.candidates):
            raise ValueError("candidates: duplicate_alternative")
        if self.alternatives and (
            len(self.alternatives) != len(keys) or {item.key for item in self.alternatives} != keys
        ):
            raise ValueError("candidates: alternative_set")
        variants = {(variant.id, variant.version): variant for variant in self.variants}
        if len(variants) != len(self.variants) or len(variants) != len(self.candidates):
            raise ValueError("candidates: variant_count")
        selected_variants = {version_key(candidate.variant) for candidate in self.candidates}
        if selected_variants != variants.keys():
            raise ValueError("candidates: variant_set")
        for candidate in self.candidates:
            if candidate.round != self.round or candidate.brief != brief_ref:
                raise ValueError("candidates: brief_or_round_mismatch")
        self._validate_assets(brief_ref)
        return self

    def _validate_assets(self, brief_ref: VersionRef) -> None:
        design = self.brief.design
        if design is None:
            raise ValueError("candidates: unstructured_brief")
        assets = {(asset.id, asset.version): asset for asset in self.assets}
        selected_assets: list[tuple[UUID, int]] = []
        for variant in self.variants:
            if variant.brief != brief_ref:
                raise ValueError("candidates: variant_brief_mismatch")
            validate_design_variant(variant, self.brief)
            selected_assets.extend(version_key(ref) for ref in variant.concept_assets)
        if (
            len(assets) != len(self.assets)
            or set(selected_assets) != assets.keys()
            or len(selected_assets) != len(assets)
        ):
            raise ValueError("candidates: asset_set")
        if any(asset.brief != brief_ref for asset in self.assets):
            raise ValueError("candidates: asset_brief_mismatch")
        if self.media:
            sheet_kinds = {
                version_key(sheet.asset): sheet.kind
                for variant in self.variants
                for sheet in variant.sheets
            }
            if (
                len(self.media) != len(assets)
                or {version_key(item.asset): item.kind for item in self.media} != sheet_kinds
            ):
                raise ValueError("candidates: media_set")
            for record in self.media:
                asset = assets[version_key(record.asset)]
                if asset.origin == "generated" and (
                    asset.generation is None
                    or record.request_sha256 != asset.source.source_sha256
                    or (record.width, record.height)
                    != (asset.generation.width_px, asset.generation.height_px)
                ):
                    raise ValueError("candidates: media_provenance")
                if asset.origin == "artist" and (
                    record.request_sha256 is not None or record.references
                ):
                    raise ValueError("candidates: artist_media_provenance")

    def review_set(self) -> tuple[DesignCandidate, ...]:
        design = self.brief.design
        if design is None:
            raise ValueError("candidates: unstructured_brief")
        complete = {
            (variant.id, variant.version)
            for variant in self.variants
            if len(variant.sheets) == len(design.sheet_kinds)
        }
        return tuple(
            candidate for candidate in self.candidates if version_key(candidate.variant) in complete
        )

    def candidate_status(
        self,
        candidate: DesignCandidate,
        manifest: AssetManifest,
        *,
        closed: bool,
        rejected_candidate: VersionRef | None = None,
    ) -> ConceptCandidateStatus:
        if candidate not in self.candidates:
            raise ValueError("candidate: outside_package")
        if candidate not in self.review_set():
            return "draft"
        subject = (
            EntrySubject(kind="project_style")
            if self.brief.subject is None
            else EntrySubject(kind=self.brief.subject.kind, ref=self.brief.subject.ref)
        )
        _, applicable = resolve_dependency(manifest, subject)
        if applicable is not None and applicable.variant == candidate.variant:
            return "approved"
        if rejected_candidate == candidate.ref:
            return "rejected"
        if closed:
            return "superseded"
        return "candidate"


RevisionNote = Annotated[NonBlankText, Field(max_length=1024)]


class ConceptReviewCommandV1(_ConceptDocument):
    decision_id: UUID
    review_id: UUID
    expected_head: UUID
    expected_entry: VersionRef | None
    candidate: VersionRef
    action: ConceptAction
    reviewer_id: UUID
    note: RevisionNote | None = None

    @model_validator(mode="after")
    def _validate_note(self) -> ConceptReviewCommandV1:
        if self.action == "revise" and self.note is None:
            raise ValueError("decision: revise_requires_note")
        if self.note is not None and len(self.note.encode("utf-8")) > 1024:
            raise ValueError("decision: note_too_large")
        return self


class ConceptDecisionResultV1(_ConceptDocument):
    decision_id: UUID
    review_id: UUID
    round: ConceptRound
    action: ConceptAction
    outcome: Literal["applied", "conflict"]
    entry: VersionRef | None = None
    revision_id: UUID | None = None

    @model_validator(mode="after")
    def _result_shape(self) -> ConceptDecisionResultV1:
        published = self.action == "approve" and self.outcome == "applied"
        if (self.entry is not None) != published or (self.revision_id is not None) != published:
            raise ValueError("concept: decision_publication_mismatch")
        return self


class ConceptDecisionRecordV1(_ConceptDocument):
    run_id: UUID
    round: ConceptRound
    interrupt_id: ConceptText
    command: ConceptReviewCommandV1
    result: ConceptDecisionResultV1 | None = None
    rejection: ApprovalDecision | None = None

    @model_validator(mode="after")
    def _validate_result(self) -> ConceptDecisionRecordV1:
        result = self.result
        if result is not None and (
            (result.decision_id, result.review_id, result.round, result.action)
            != (self.command.decision_id, self.command.review_id, self.round, self.command.action)
        ):
            raise ValueError("concept: decision_result_mismatch")
        rejected = result is not None and result.action == "reject" and result.outcome == "applied"
        if rejected != (self.rejection is not None):
            raise ValueError("concept: rejection_record_mismatch")
        if self.rejection is not None and (
            self.rejection.decision != "rejected"
            or self.rejection.id != self.command.decision_id
            or self.rejection.reviewer_id != self.command.reviewer_id
            or self.rejection.note != self.command.note
        ):
            raise ValueError("concept: rejection does not match its command")
        return self


class ConceptApprovalPublication(FrozenDomainModel):
    command_sha256: Sha256
    decision_id: UUID
    variant: VersionRef
    old_entry: VersionRef | None
    new_entry: VersionRef


def approval_revision_id(decision_id: UUID) -> UUID:
    return uuid5(CONCEPT_NAMESPACE, f"approval:{decision_id}")


def managed_approval_entries(manifest: AssetManifest) -> tuple[VisualBibleEntry, ...]:
    bible = manifest.visual_bible
    structured = {(item.id, item.version) for item in bible.briefs if item.design is not None}
    variants = {
        (item.id, item.version) for item in bible.variants if version_key(item.brief) in structured
    }
    approvals = {
        (item.id, item.version)
        for item in bible.approvals
        if item.decision == "approved" and version_key(item.variant) in variants
    }
    return tuple(
        item
        for item in bible.entries
        if item.approval is not None and version_key(item.approval) in approvals
    )


class _ReviewIdentity(FrozenDomainModel):
    run_id: UUID
    round: ConceptRound
    package_id: Sha256


def concept_review_id(run_id: UUID, round: int, package_id: str) -> UUID:
    return concept_id(
        "concept-review", _ReviewIdentity(run_id=run_id, round=round, package_id=package_id)
    )


class ConceptSlotV1(FrozenDomainModel):
    kind: EntrySubjectKind
    id: UUID | None

    @model_validator(mode="after")
    def _validate_id(self) -> ConceptSlotV1:
        if (self.id is None) != (self.kind == "project_style"):
            raise ValueError("slot: invalid_id")
        return self


class ConceptDependencyV1(_ConceptDocument):
    slot: ConceptSlotV1
    subject: VersionRef | None
    fingerprint: Sha256

    @model_validator(mode="after")
    def _validate_subject(self) -> ConceptDependencyV1:
        if self.slot.id != (None if self.subject is None else self.subject.id):
            raise ValueError("dependency: slot_subject_mismatch")
        return self


class ConceptMediaPinV1(FrozenDomainModel):
    asset: VersionRef
    blob_id: UUID
    sha256: Sha256


class ApplicableConceptV1(FrozenDomainModel):
    applicable_entry: VersionRef
    approval: VersionRef
    variant: VersionRef
    media: tuple[ConceptMediaPinV1, ...]
    style_guide: StyleGuide | None


class _AbsentConcept(FrozenDomainModel):
    outcome: Literal["absent"] = "absent"
    subject: EntrySubject


class PropCatalogBindingV1(FrozenDomainModel):
    prop_id: UUID
    catalog: VersionRef


class VisualPropBindingsV1(_ConceptDocument):
    props: tuple[PropCatalogBindingV1, ...] = Field(max_length=128)

    @model_validator(mode="after")
    def _validate_prop_ids(self) -> VisualPropBindingsV1:
        if len({item.prop_id for item in self.props}) != len(self.props):
            raise ValueError("visual projection: duplicate prop binding")
        return self


class VisualSnapshotKeyV1(FrozenDomainModel):
    scene_id: NonBlankText
    phase: Literal["entry", "exit", "panel"]
    event_id: PositiveInt
    panel_id: UUID | None = None

    @model_validator(mode="after")
    def _validate_panel(self) -> VisualSnapshotKeyV1:
        if (self.panel_id is not None) != (self.phase == "panel"):
            raise ValueError("visual projection: snapshot shape")
        return self


class VisualSnapshotV1(FrozenDomainModel):
    snapshot: VisualSnapshotKeyV1
    base_context: str
    guidance: str
    references: tuple[ConceptReferenceV1, ...] = Field(default=(), max_length=8)
    dependencies: tuple[ConceptDependencyV1, ...] = Field(max_length=16)
    omitted_subjects: Annotated[int, Field(strict=True, ge=0)] = 0

    @model_validator(mode="after")
    def _validate_budgets(self) -> VisualSnapshotV1:
        if any(len(text.encode("utf-8")) > 2048 for text in (self.base_context, self.guidance)):
            raise ValueError("visual projection: text budget")
        keys = tuple(dependency_key(item) for item in self.dependencies)
        if keys != tuple(sorted(set(keys))):
            raise ValueError("visual projection: unordered dependencies")
        return self


def dependency_key(dependency: ConceptDependencyV1) -> tuple[str, str, int]:
    subject = dependency.subject
    return (
        dependency.slot.kind,
        "" if subject is None else str(subject.id),
        0 if subject is None else subject.version,
    )


class VisualProjectionV1(_ConceptDocument):
    kind: Literal["scene", "panel_direction", "panel_render"]
    project_id: UUID
    chapter_id: UUID
    continuity_id: Sha256
    continuity_base: UUID
    snapshots: tuple[VisualSnapshotV1, ...] = Field(min_length=1, max_length=2)
    dependencies: tuple[ConceptDependencyV1, ...] = Field(max_length=32)
    include_references: bool = False
    direction_id: Sha256 | None = None
    render: ArtifactRef | None = None
    render_request_sha256: Sha256 | None = None

    @model_validator(mode="after")
    def _validate_projection(self) -> VisualProjectionV1:
        phases = tuple(item.snapshot.phase for item in self.snapshots)
        if phases != (("entry", "exit") if self.kind == "scene" else ("panel",)):
            raise ValueError("visual projection: unexpected snapshot phases")
        if len({item.snapshot.scene_id for item in self.snapshots}) != 1:
            raise ValueError("visual projection: mixed scenes")
        wanted = {
            dependency_key(item): item
            for snapshot in self.snapshots
            for item in snapshot.dependencies
        }
        if self.dependencies != tuple(wanted[key] for key in sorted(wanted)) or any(
            wanted[dependency_key(item)] != item
            for snapshot in self.snapshots
            for item in snapshot.dependencies
        ):
            raise ValueError("visual projection: dependencies do not match snapshots")
        render_fields = (self.direction_id, self.render, self.render_request_sha256)
        if (self.kind == "panel_render" and any(item is None for item in render_fields)) or (
            self.kind != "panel_render" and any(item is not None for item in render_fields)
        ):
            raise ValueError("visual projection: render fields are inconsistent")
        if self.render is not None and self.render.kind != "render":
            raise ValueError("visual projection: invalid render artifact")
        return self


def logical_slot(subject: EntrySubject) -> ConceptSlotV1:
    return ConceptSlotV1(kind=subject.kind, id=None if subject.ref is None else subject.ref.id)


def active_entries(entries: Sequence[VisualBibleEntry]) -> tuple[VisualBibleEntry, ...]:
    latest: dict[UUID, VisualBibleEntry] = {}
    for entry in entries:
        current = latest.get(entry.id)
        if current is None or entry.version > current.version:
            latest[entry.id] = entry
    return tuple(entry for entry in latest.values() if entry.status == "approved")


def resolve_dependency(
    manifest: AssetManifest, subject: EntrySubject
) -> tuple[ConceptDependencyV1, ApplicableConceptV1 | None]:
    """Resolve only the requested exact slot in the pinned catalog."""
    bible = manifest.visual_bible
    entry = next(
        (record for record in active_entries(bible.entries) if record.subject == subject), None
    )
    applicable: ApplicableConceptV1 | None = None
    if entry is not None:
        if entry.approval is None:
            raise ValueError("dependency: missing_approval")
        approval = next(
            (
                record
                for record in bible.approvals
                if (record.id, record.version) == version_key(entry.approval)
            ),
            None,
        )
        if approval is None or approval.decision != "approved":
            raise ValueError("dependency: missing_approval")
        variant = next(
            (
                record
                for record in bible.variants
                if (record.id, record.version) == version_key(approval.variant)
            ),
            None,
        )
        if variant is None:
            raise ValueError("dependency: missing_variant")
        indexed_assets = {(asset.id, asset.version): asset for asset in manifest.concepts}
        refs = (
            tuple(sheet.asset for sheet in variant.sheets)
            if variant.sheets
            else tuple(sorted(variant.concept_assets, key=version_key))
        )
        if not refs:
            raise ValueError("dependency: missing_media")
        media = []
        for ref in refs:
            asset = indexed_assets.get(version_key(ref))
            if asset is None or asset.brief != variant.brief:
                raise ValueError("dependency: missing_media")
            media.append(
                ConceptMediaPinV1(asset=ref, blob_id=asset.blob.blob_id, sha256=asset.blob.sha256)
            )
        applicable = ApplicableConceptV1(
            applicable_entry=VersionRef(id=entry.id, version=entry.version),
            approval=entry.approval,
            variant=approval.variant,
            media=tuple(media),
            style_guide=variant.style_guide,
        )
    fingerprint = concept_digest(encode_json(applicable or _AbsentConcept(subject=subject)))
    return ConceptDependencyV1(
        slot=logical_slot(subject), subject=subject.ref, fingerprint=fingerprint
    ), applicable


def version_key(ref: VersionRef) -> tuple[UUID, int]:
    return ref.id, ref.version


def _require_sorted_unique[Item: (str, int, tuple[UUID, int])](items: tuple[Item, ...]) -> None:
    if items != tuple(sorted(set(items))):
        raise ValueError("concept: unordered_or_duplicate")


def concept_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def concept_id(namespace_key: str, identity: FrozenDomainModel) -> UUID:
    return uuid5(CONCEPT_NAMESPACE, f"{namespace_key}:{concept_digest(encode_json(identity))}")


def encode_concept(document: _ConceptDocument, *, limit: int = MAX_CONCEPT_PACKAGE_BYTES) -> bytes:
    payload = encode_json(validated_for_write(document))
    if len(payload) > limit:
        raise ValueError("concept: document_too_large")
    return payload


def decode_concept[Document: _ConceptDocument](
    data: bytes,
    model: type[Document],
    *,
    expected_sha256: str | None = None,
    limit: int = MAX_CONCEPT_INPUT_BYTES,
) -> Document:
    if len(data) > limit:
        raise ValueError("concept: document_too_large")
    if expected_sha256 is not None and concept_digest(data) != expected_sha256:
        raise ValueError("concept: digest_mismatch")
    try:
        if type(decode_json_object(data).get("schema_version")) is not int:
            raise ValueError("concept: schema_version_required")
        document = model.model_validate_json(data)
    except (ValidationError, ValueError, RecursionError):
        raise ValueError("concept: invalid_document") from None
    if expected_sha256 is not None and encode_concept(document, limit=limit) != data:
        raise ValueError("concept: noncanonical_document")
    return document
