"""Immutable visual-bible entity, version, and approval contracts (IO-free)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal
from uuid import UUID

from pydantic import model_validator

from nemu_graph.domain.values import (
    DomainModel,
    NonBlankText,
    PositiveInt,
    Sha256,
    SourceProvenance,
    VersionRef,
    WorkspacePath,
)

RecordKind = Literal["character", "location", "brief"]
SubjectKind = Literal["character", "appearance", "location"]
EntrySubjectKind = Literal["project_style", "character", "appearance", "location"]
Decision = Literal["approved", "rejected"]
EntryStatus = Literal["draft", "approved", "retired"]


class _VersionedCatalogRecord(DomainModel):
    id: UUID
    version: PositiveInt
    source: SourceProvenance


class Character(_VersionedCatalogRecord):
    name: NonBlankText
    description: NonBlankText


class AppearanceVariant(_VersionedCatalogRecord):
    character: VersionRef
    label: NonBlankText
    description: NonBlankText


class Location(_VersionedCatalogRecord):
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


class ConceptBrief(_VersionedCatalogRecord):
    kind: Literal["style", "concept"]
    subject: SubjectRef | None = None
    title: NonBlankText
    description: NonBlankText
    constraints: tuple[NonBlankText, ...] = ()

    @model_validator(mode="after")
    def _subject_matches_kind(self) -> ConceptBrief:
        if self.kind == "concept" and self.subject is None:
            raise ValueError("subject: concept_required")
        if self.kind == "style" and self.subject is not None:
            raise ValueError("subject: style_forbidden")
        return self


class DesignVariant(_VersionedCatalogRecord):
    brief: VersionRef
    label: NonBlankText
    concept_assets: tuple[VersionRef, ...] = ()

    @model_validator(mode="after")
    def _assets_are_unique(self) -> DesignVariant:
        ids = {(ref.id, ref.version) for ref in self.concept_assets}
        if len(ids) != len(self.concept_assets):
            raise ValueError("concept_assets: duplicate")
        return self


class DesignApproval(_VersionedCatalogRecord):
    variant: VersionRef
    decision: Decision
    reviewer_id: UUID
    note: NonBlankText | None = None


class VisualBibleEntry(_VersionedCatalogRecord):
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
    briefs: tuple[ConceptBrief, ...] = ()
    variants: tuple[DesignVariant, ...] = ()
    approvals: tuple[DesignApproval, ...] = ()
    entries: tuple[VisualBibleEntry, ...] = ()

    @model_validator(mode="after")
    def _catalog_is_consistent(self) -> VisualBible:
        characters = _index(self.characters, "characters")
        appearances = _index(self.appearances, "appearances")
        locations = _index(self.locations, "locations")
        briefs = _index(self.briefs, "briefs")
        variants = _index(self.variants, "variants")
        approvals = _index(self.approvals, "approvals")
        _index(self.entries, "entries")

        for appearance in self.appearances:
            if _version_key(appearance.character) not in characters:
                raise ValueError("appearance.character: unresolved")
        for brief in self.briefs:
            if brief.subject is not None:
                _require_subject(
                    brief.subject.kind,
                    brief.subject.ref,
                    characters,
                    appearances,
                    locations,
                )
        for entry in self.entries:
            if entry.subject.kind != "project_style" and entry.subject.ref is not None:
                _require_subject(
                    entry.subject.kind,
                    entry.subject.ref,
                    characters,
                    appearances,
                    locations,
                )
        for variant in self.variants:
            if _version_key(variant.brief) not in briefs:
                raise ValueError("variant.brief: unresolved")

        decision_keys: set[tuple[UUID, int]] = set()
        for approval in self.approvals:
            key = _version_key(approval.variant)
            if key not in variants:
                raise ValueError("approval.variant: unresolved")
            if key in decision_keys:
                raise ValueError("approvals: duplicate_variant_version")
            decision_keys.add(key)
            if approval.decision == "approved" and not variants[key].concept_assets:
                raise ValueError("approval: approved_without_concept_asset")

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
    characters: dict[tuple[UUID, int], Character],
    appearances: dict[tuple[UUID, int], AppearanceVariant],
    locations: dict[tuple[UUID, int], Location],
) -> None:
    catalog: dict[str, Mapping[tuple[UUID, int], object]] = {
        "character": characters,
        "appearance": appearances,
        "location": locations,
    }
    if _version_key(ref) not in catalog[kind]:
        raise ValueError("subject: unresolved")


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
