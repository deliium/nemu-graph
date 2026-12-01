"""Immutable visual-bible entity, version, and approval contracts (IO-free)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

from nemu_graph.domain.values import (
    CreativeProvenance,
    DomainModel,
    FrozenDomainModel,
    NonBlankText,
    PositiveInt,
    Sha256,
    SourceProvenance,
    VersionRef,
    WorkspacePath,
)

RecordKind = Literal["character", "location", "brief"]
SubjectKind = Literal["character", "appearance", "location", "prop"]
EntrySubjectKind = Literal["project_style", "character", "appearance", "location", "prop"]
Decision = Literal["approved", "rejected"]
EntryStatus = Literal["draft", "approved", "retired"]
ConceptTrack = Literal["character", "location", "prop", "style"]
SheetKind = Literal["turnaround", "expressions", "costume", "environment", "object", "style_sample"]
TRACK_SHEETS: Mapping[ConceptTrack, tuple[SheetKind, ...]] = {
    "character": ("turnaround", "expressions", "costume"),
    "location": ("environment",),
    "prop": ("object",),
    "style": ("style_sample",),
}
_TRACK_SUBJECTS: Mapping[ConceptTrack, tuple[EntrySubjectKind, ...]] = {
    "character": ("character", "appearance"),
    "location": ("location",),
    "prop": ("prop",),
    "style": ("project_style",),
}


def _short_text(value: str) -> str:
    if len(value.encode("utf-8")) > 256:
        raise ValueError("text: too_long")
    return value


ConceptText = Annotated[NonBlankText, AfterValidator(_short_text)]
ConceptFactId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")]
ConceptVersion = Annotated[int, Field(strict=True, ge=1, le=1)]


def validate_track(
    track: ConceptTrack, subject: EntrySubjectKind, kinds: tuple[SheetKind, ...]
) -> None:
    if subject not in _TRACK_SUBJECTS[track]:
        raise ValueError("design: subject_track_mismatch")
    if not kinds or kinds != tuple(kind for kind in TRACK_SHEETS[track] if kind in kinds):
        raise ValueError("design: invalid_sheet_order")


class _VersionedCatalogRecord(DomainModel):
    id: UUID
    version: PositiveInt
    source: SourceProvenance


class Character(_VersionedCatalogRecord):
    source: CreativeProvenance
    name: NonBlankText
    description: NonBlankText


class AppearanceVariant(_VersionedCatalogRecord):
    source: CreativeProvenance
    character: VersionRef
    label: NonBlankText
    description: NonBlankText


class Location(_VersionedCatalogRecord):
    source: CreativeProvenance
    name: NonBlankText
    description: NonBlankText


class Prop(_VersionedCatalogRecord):
    source: CreativeProvenance
    name: NonBlankText
    description: NonBlankText


class SubjectRef(DomainModel):
    kind: SubjectKind
    ref: VersionRef


class EntrySubject(DomainModel):
    kind: EntrySubjectKind
    ref: VersionRef | None = None

    @model_validator(mode="after")
    def _ref_matches_kind(self) -> EntrySubject:
        if self.kind == "project_style":
            if self.ref is not None:
                raise ValueError("subject: project_style_ref")
        elif self.ref is None:
            raise ValueError("subject: ref_required")
        return self


class CatalogConceptSource(FrozenDomainModel):
    kind: Literal["catalog"]
    subject: SubjectRef
    field: Literal["name", "label", "description"]

    @model_validator(mode="after")
    def _field_matches_subject(self) -> CatalogConceptSource:
        if (self.field == "name" and self.subject.kind == "appearance") or (
            self.field == "label" and self.subject.kind != "appearance"
        ):
            raise ValueError("source: unsupported_catalog_field")
        return self


class WorldConceptSource(FrozenDomainModel):
    kind: Literal["world"]
    document_sha256: Sha256
    fact_id: ConceptFactId


class StoryEventConceptSource(FrozenDomainModel):
    kind: Literal["story_event"]
    story_plan_id: Sha256
    event_id: PositiveInt
    event_sha256: Sha256


ConceptSourceRefV1 = Annotated[
    CatalogConceptSource | WorldConceptSource | StoryEventConceptSource,
    Field(discriminator="kind"),
]


class ConceptFactV1(FrozenDomainModel):
    id: ConceptFactId
    text: ConceptText
    source_id: ConceptFactId
    origin: Literal["catalog", "authored", "artist_attested", "literal"]


class ConceptSuggestionV1(FrozenDomainModel):
    text: ConceptText
    source_ids: Annotated[tuple[ConceptFactId, ...], Field(max_length=24)] = ()


class ConceptSourcePinV1(FrozenDomainModel):
    id: ConceptFactId
    ref: ConceptSourceRefV1


class BriefDesignV1(FrozenDomainModel):
    schema_version: ConceptVersion = 1
    track: ConceptTrack
    sheet_kinds: Annotated[tuple[SheetKind, ...], Field(min_length=1, max_length=3)]
    facts: Annotated[tuple[ConceptFactV1, ...], Field(max_length=24)] = ()
    uncertainties: Annotated[tuple[ConceptSuggestionV1, ...], Field(max_length=8)] = ()
    proposals: Annotated[tuple[ConceptSuggestionV1, ...], Field(max_length=8)] = ()
    sources: Annotated[tuple[ConceptSourcePinV1, ...], Field(max_length=24)] = ()
    planner_digest: Sha256

    @model_validator(mode="after")
    def _evidence_is_pinned(self) -> BriefDesignV1:
        sources = {source.id: source.ref for source in self.sources}
        if len(sources) != len(self.sources) or len({fact.id for fact in self.facts}) != len(
            self.facts
        ):
            raise ValueError("design: duplicate_evidence")
        source_kinds = {
            "catalog": "catalog",
            "authored": "world",
            "literal": "story_event",
            "artist_attested": "story_event",
        }
        for fact in self.facts:
            ref = sources.get(fact.source_id)
            if ref is None or ref.kind != source_kinds[fact.origin]:
                raise ValueError("design: unresolved_fact_source")
        for suggestion in (*self.uncertainties, *self.proposals):
            ids = set(suggestion.source_ids)
            if len(ids) != len(suggestion.source_ids) or not ids.issubset(sources):
                raise ValueError("design: invalid_suggestion_sources")
        return self


StyleRules = Annotated[tuple[ConceptText, ...], Field(min_length=1, max_length=8)]


class StyleGuide(FrozenDomainModel):
    ink: StyleRules
    contrast: StyleRules
    screentone: StyleRules
    mood: StyleRules
    avoid: Annotated[tuple[ConceptText, ...], Field(max_length=8)] = ()


class ConceptBrief(_VersionedCatalogRecord):
    kind: Literal["style", "concept"]
    subject: SubjectRef | None = None
    title: NonBlankText
    description: NonBlankText
    constraints: tuple[NonBlankText, ...] = ()
    design: BriefDesignV1 | None = None

    @model_serializer(mode="wrap")
    def _omit_absent_design(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        data: dict[str, object] = handler(self)
        if self.design is None:
            data.pop("design", None)
        return data

    @model_validator(mode="after")
    def _subject_matches_kind(self) -> ConceptBrief:
        if self.kind == "concept" and self.subject is None:
            raise ValueError("subject: concept_required")
        if self.kind == "style" and self.subject is not None:
            raise ValueError("subject: style_forbidden")
        if self.design is not None:
            subject = "project_style" if self.subject is None else self.subject.kind
            validate_track(self.design.track, subject, self.design.sheet_kinds)
        if self.source.is_concept and (
            self.source.kind != "concept_planned" or self.design is None
        ):
            raise ValueError("brief.source: invalid_concept_provenance")
        return self


class DesignSheetV1(FrozenDomainModel):
    kind: SheetKind
    asset: VersionRef


class DesignVariant(_VersionedCatalogRecord):
    brief: VersionRef
    label: NonBlankText
    concept_assets: tuple[VersionRef, ...] = ()
    style_guide: StyleGuide | None = None
    sheets: tuple[DesignSheetV1, ...] = ()

    @model_serializer(mode="wrap")
    def _omit_absent_design_fields(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, object]:
        data: dict[str, object] = handler(self)
        if self.style_guide is None:
            data.pop("style_guide", None)
        if not self.sheets:
            data.pop("sheets", None)
        return data

    @model_validator(mode="after")
    def _assets_are_unique(self) -> DesignVariant:
        ids = {(ref.id, ref.version) for ref in self.concept_assets}
        if len(ids) != len(self.concept_assets):
            raise ValueError("concept_assets: duplicate")
        if self.source.kind == "concept_planned":
            raise ValueError("variant.source: invalid_concept_provenance")
        return self


class DesignApproval(_VersionedCatalogRecord):
    source: CreativeProvenance
    variant: VersionRef
    decision: Decision
    reviewer_id: UUID
    note: NonBlankText | None = None


ApprovalDecision = DesignApproval


class VisualBibleEntry(_VersionedCatalogRecord):
    source: CreativeProvenance
    subject: EntrySubject
    status: EntryStatus
    approval: VersionRef | None = None


class SourceRecord(DomainModel):
    """One normalized Markdown source; identity is ``(source_id, sha256)``."""

    source_id: UUID
    sha256: Sha256
    path: WorkspacePath
    kind: RecordKind


class VisualBible(DomainModel):
    """Cumulative catalog of certified entities and design decisions."""

    characters: tuple[Character, ...] = ()
    appearances: tuple[AppearanceVariant, ...] = ()
    locations: tuple[Location, ...] = ()
    props: tuple[Prop, ...] = ()
    briefs: tuple[ConceptBrief, ...] = ()
    variants: tuple[DesignVariant, ...] = ()
    approvals: tuple[DesignApproval, ...] = ()
    entries: tuple[VisualBibleEntry, ...] = ()

    @model_serializer(mode="wrap")
    def _omit_empty_props(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        data: dict[str, object] = handler(self)
        if not self.props:
            data.pop("props", None)
        return data

    @model_validator(mode="after")
    def _catalog_is_consistent(self) -> VisualBible:
        characters = _index(self.characters, "characters")
        appearances = _index(self.appearances, "appearances")
        subjects: dict[str, Mapping[tuple[UUID, int], object]] = {
            "character": characters,
            "appearance": appearances,
            "location": _index(self.locations, "locations"),
            "prop": _index(self.props, "props"),
        }
        briefs = _index(self.briefs, "briefs")
        variants = _index(self.variants, "variants")
        approvals = _index(self.approvals, "approvals")
        _index(self.entries, "entries")

        for appearance in self.appearances:
            if _version_key(appearance.character) not in characters:
                raise ValueError("appearance.character: unresolved")
        for brief in self.briefs:
            if brief.subject is not None:
                _require_subject(brief.subject.kind, brief.subject.ref, subjects)
            if brief.design is not None:
                for source in brief.design.sources:
                    if isinstance(source.ref, CatalogConceptSource):
                        _require_subject(source.ref.subject.kind, source.ref.subject.ref, subjects)
        for entry in self.entries:
            if entry.subject.kind != "project_style" and entry.subject.ref is not None:
                _require_subject(entry.subject.kind, entry.subject.ref, subjects)
        for variant in self.variants:
            linked_brief = briefs.get(_version_key(variant.brief))
            if linked_brief is None:
                raise ValueError("variant.brief: unresolved")
            validate_design_variant(variant, linked_brief)

        decision_keys: set[tuple[UUID, int]] = set()
        for approval in self.approvals:
            key = _version_key(approval.variant)
            if key not in variants:
                raise ValueError("approval.variant: unresolved")
            if key in decision_keys:
                raise ValueError("approvals: duplicate_variant_version")
            decision_keys.add(key)
            if approval.decision == "approved":
                variant = variants[key]
                if not variant.concept_assets:
                    raise ValueError("approval: approved_without_concept_asset")
                design = briefs[_version_key(variant.brief)].design
                if design is not None and len(variant.sheets) != len(design.sheet_kinds):
                    raise ValueError("approval: incomplete_sheets")

        for entry in self.entries:
            _validate_entry(entry, approvals, variants, briefs)

        latest: dict[UUID, VisualBibleEntry] = {}
        for entry in self.entries:
            current = latest.get(entry.id)
            if current is None or entry.version > current.version:
                latest[entry.id] = entry
        approved_subjects: set[tuple[str, UUID | None]] = set()
        for entry in latest.values():
            if entry.status != "approved":
                continue
            subject_key = _subject_key(entry.subject.kind, entry.subject.ref)
            if subject_key in approved_subjects:
                raise ValueError("entries: duplicate_active_subject")
            approved_subjects.add(subject_key)
        return self


def _version_key(ref: VersionRef) -> tuple[UUID, int]:
    return (ref.id, ref.version)


def _index[RecordT: _VersionedCatalogRecord](
    records: Sequence[RecordT],
    kind: str,
) -> dict[tuple[UUID, int], RecordT]:
    indexed: dict[tuple[UUID, int], RecordT] = {}
    for record in records:
        key = (record.id, record.version)
        if key in indexed:
            raise ValueError(f"{kind}: duplicate_version")
        indexed[key] = record
    return indexed


def _require_subject(
    kind: SubjectKind,
    ref: VersionRef,
    subjects: Mapping[str, Mapping[tuple[UUID, int], object]],
) -> None:
    if _version_key(ref) not in subjects[kind]:
        raise ValueError("subject: unresolved")


def validate_design_variant(variant: DesignVariant, brief: ConceptBrief) -> None:
    design = brief.design
    if design is None:
        if variant.sheets or variant.style_guide is not None or variant.source.is_concept:
            raise ValueError("variant: legacy_brief")
        return
    if (variant.style_guide is not None) != (design.track == "style"):
        raise ValueError("variant: style_guide_mismatch")
    kinds = tuple(sheet.kind for sheet in variant.sheets)
    if kinds != tuple(kind for kind in design.sheet_kinds if kind in kinds):
        raise ValueError("variant: invalid_sheets")
    if tuple(sheet.asset for sheet in variant.sheets) != variant.concept_assets:
        raise ValueError("variant: sheet_asset_mismatch")


def _subject_key(kind: str, ref: VersionRef | None) -> tuple[str, UUID | None]:
    if kind in {"project_style", "style"}:
        return ("project_style", None)
    return (kind, None if ref is None else ref.id)


def _validate_entry(
    entry: VisualBibleEntry,
    approvals: dict[tuple[UUID, int], DesignApproval],
    variants: dict[tuple[UUID, int], DesignVariant],
    briefs: dict[tuple[UUID, int], ConceptBrief],
) -> None:
    if entry.status == "approved" and entry.approval is None:
        raise ValueError("entry.approval: required")
    if entry.status == "draft" and entry.approval is not None:
        raise ValueError("entry.approval: draft_forbidden")
    if entry.approval is None:
        return

    approval_key = _version_key(entry.approval)
    approval = approvals.get(approval_key)
    if approval is None:
        raise ValueError("entry.approval: unresolved")
    if approval.decision != "approved":
        raise ValueError("entry.approval: not_approved")

    variant = variants.get(_version_key(approval.variant))
    if variant is None:
        raise ValueError("entry.approval: variant_unresolved")
    brief = briefs.get(_version_key(variant.brief))
    if brief is None:
        raise ValueError("entry.approval: brief_unresolved")

    if brief.subject is None:
        brief_kind: str = brief.kind
        brief_subject: VersionRef | None = None
    else:
        brief_kind = brief.subject.kind
        brief_subject = brief.subject.ref
    if _subject_key(brief_kind, brief_subject) != _subject_key(
        entry.subject.kind, entry.subject.ref
    ):
        raise ValueError("entry.approval: subject_mismatch")
    if brief.design is not None and brief_subject != entry.subject.ref:
        raise ValueError("entry.approval: subject_version_mismatch")
