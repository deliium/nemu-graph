"""Human decision validation, creative CAS publication, and ancestry proofs."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from nemu_graph.domain.assets import AssetManifest
from nemu_graph.domain.concepts import (
    CandidatePackageV1,
    ConceptApprovalPublication,
    ConceptDecisionRecordV1,
    ConceptDecisionResultV1,
    ConceptReviewCommandV1,
    DesignCandidate,
    active_entries,
    approval_revision_id,
    concept_digest,
    concept_id,
    concept_review_id,
    encode_concept,
    logical_slot,
)
from nemu_graph.domain.editor_map import EditorMap
from nemu_graph.domain.project_codec import encode_json, encode_project
from nemu_graph.domain.revision_bundle import ProjectRevision, Revision
from nemu_graph.domain.values import SourceProvenance, VersionRef
from nemu_graph.domain.visual_bible import (
    ApprovalDecision,
    DesignVariant,
    EntrySubject,
    VisualBible,
    VisualBibleEntry,
)
from nemu_graph.errors import (
    ConceptAncestryUnverifiedError,
    ConceptMediaRequiredError,
    ConceptRevisionLimitError,
    InvalidDataError,
    NotFoundError,
    RevisionConflictError,
    StorageError,
    WorkflowConflictError,
    WorkflowInterruptedError,
)
from nemu_graph.generation.models import ConceptReferencePackageV1, concept_reference_key
from nemu_graph.services.concept_media import verify_concept_references
from nemu_graph.services.ports import ArtifactVerifier, ConceptBlobStore, ProjectStore
from nemu_graph.services.workflow_effects import ConceptStore

_LOGGER = logging.getLogger("nemu_graph.services.concept_review")


@dataclass(frozen=True, slots=True)
class ReviewSelection:
    package: CandidatePackageV1
    candidate: DesignCandidate
    variant: DesignVariant


class _Versioned(Protocol):
    @property
    def id(self) -> UUID: ...

    @property
    def version(self) -> int: ...


def _ref(record: _Versioned) -> VersionRef:
    return VersionRef(id=record.id, version=record.version)


def brief_subject(package: CandidatePackageV1) -> EntrySubject:
    subject = package.brief.subject
    if subject is None:
        return EntrySubject(kind="project_style")
    return EntrySubject(kind=subject.kind, ref=subject.ref)


def current_entry(manifest: AssetManifest, subject: EntrySubject) -> VersionRef | None:
    slot = logical_slot(subject)
    current = next(
        (
            entry
            for entry in active_entries(manifest.visual_bible.entries)
            if logical_slot(entry.subject) == slot
        ),
        None,
    )
    return None if current is None else _ref(current)


def _append_immutable[Record](
    records: tuple[Record, ...],
    additions: Sequence[Record],
    key: Callable[[Record], tuple[UUID, int]],
) -> tuple[Record, ...]:
    existing = {key(record): record for record in records}
    added = []
    for record in additions:
        previous = existing.get(key(record))
        if previous is None:
            added.append(record)
        elif previous != record:
            raise WorkflowConflictError("concept record conflicts with the canonical catalog")
    return (*records, *added)


@dataclass(frozen=True, slots=True)
class _ApprovalChild:
    assets: AssetManifest
    editor: EditorMap
    authorization: ConceptApprovalPublication


def _approval_child(
    base: ProjectRevision, selection: ReviewSelection, command: ConceptReviewCommandV1
) -> _ApprovalChild:
    bible = base.assets.visual_bible
    package = selection.package
    variant = selection.variant
    subject = brief_subject(package)
    slot = logical_slot(subject)
    active = current_entry(base.assets, subject)
    if active != command.expected_entry:
        raise WorkflowConflictError("concept expected catalog entry has changed")
    if any(
        item.variant == selection.candidate.variant or item.id == command.decision_id
        for item in bible.approvals
    ):
        raise WorkflowConflictError("concept variant already has a catalog decision")
    prior = sorted(
        (item for item in bible.entries if logical_slot(item.subject) == slot),
        key=lambda item: (-item.version, item.id),
    )
    entry_id = (
        active.id
        if active is not None
        else prior[0].id
        if prior
        else concept_id("visual-entry", slot)
    )
    version = max((item.version for item in bible.entries if item.id == entry_id), default=0) + 1
    source = SourceProvenance(kind="authored")
    approval = ApprovalDecision(
        id=command.decision_id,
        version=1,
        source=source,
        reviewer_id=command.reviewer_id,
        variant=selection.candidate.variant,
        decision="approved",
        note=command.note,
    )
    entry = VisualBibleEntry(
        id=entry_id,
        version=version,
        source=source,
        subject=subject,
        status="approved",
        approval=_ref(approval),
    )
    concepts = tuple(asset for asset in package.assets if _ref(asset) in variant.concept_assets)
    updated_bible = VisualBible.model_validate(
        {
            **bible.model_dump(),
            "briefs": _append_immutable(
                bible.briefs, (package.brief,), lambda item: (item.id, item.version)
            ),
            "variants": _append_immutable(
                bible.variants, (variant,), lambda item: (item.id, item.version)
            ),
            "approvals": (*bible.approvals, approval),
            "entries": (*bible.entries, entry),
        }
    )
    revision_id = approval_revision_id(command.decision_id)
    assets = AssetManifest.model_validate(
        {
            **base.assets.model_dump(),
            "revision_id": revision_id,
            "visual_bible": updated_bible,
            "concepts": _append_immutable(
                base.assets.concepts, concepts, lambda item: (item.id, item.version)
            ),
        }
    )
    return _ApprovalChild(
        assets=assets,
        editor=base.editor_map.model_copy(update={"revision_id": revision_id}),
        authorization=ConceptApprovalPublication(
            command_sha256=concept_digest(encode_concept(command)),
            decision_id=command.decision_id,
            variant=selection.candidate.variant,
            old_entry=active,
            new_entry=_ref(entry),
        ),
    )


class ConceptReviewService:
    def __init__(
        self,
        projects: ProjectStore,
        store: ConceptStore,
        blobs: ConceptBlobStore,
        verifier: ArtifactVerifier,
    ) -> None:
        self._projects = projects
        self._store = store
        self._blobs = blobs
        self._verifier = verifier

    def reserve(
        self,
        run_id: UUID,
        round: int,
        interrupt_id: str,
        command: ConceptReviewCommandV1,
    ) -> ConceptDecisionRecordV1:
        """Validate a new explicit decision under the caller's workflow gate."""
        record = ConceptDecisionRecordV1(
            run_id=run_id, round=round, interrupt_id=interrupt_id, command=command
        )
        existing = self._store.get_decision(command.decision_id)
        if existing is not None:
            if existing.model_copy(update={"result": None, "rejection": None}) != record:
                raise WorkflowConflictError("concept decision is not an identical replay")
            return existing
        if self._projects.head_revision_id() != command.expected_head:
            raise WorkflowConflictError("concept review head has changed")
        selection = self._selection(record)
        base = self._projects.load_project_revision(command.expected_head)
        if current_entry(base.assets, brief_subject(selection.package)) != command.expected_entry:
            raise WorkflowConflictError("concept review entry has changed")
        if any(
            item.variant == selection.candidate.variant
            for item in base.assets.visual_bible.approvals
        ):
            raise WorkflowConflictError("concept variant already has a catalog decision")
        if command.action == "revise":
            if round == 2:
                raise ConceptRevisionLimitError()
            binding = self._store.get_seed(run_id)
            if binding.artist_media is not None and round + 1 >= len(binding.artist_media.rounds):
                raise ConceptMediaRequiredError()
            if binding.seed.fixture is not None and round + 1 >= len(binding.seed.fixture.rounds):
                raise ConceptMediaRequiredError()
        self._verify_media(base, selection)
        if command.action == "approve":
            try:
                _approval_child(base, selection, command)
            except ValueError:
                raise InvalidDataError("concept approval would create an invalid catalog") from None
        return self._store.reserve_decision(record)

    def _selection(self, record: ConceptDecisionRecordV1) -> ReviewSelection:
        published = self._store.get_round(record.run_id, record.round, "candidates")
        if published is None or not isinstance(published.package, CandidatePackageV1):
            raise WorkflowConflictError("concept review package is unavailable")
        package = published.package
        if record.command.review_id != concept_review_id(
            record.run_id, record.round, published.package_id
        ):
            raise WorkflowConflictError("concept review identifier is stale")
        candidate = next(
            (item for item in package.review_set() if item.ref == record.command.candidate), None
        )
        if candidate is None:
            raise WorkflowConflictError("concept candidate is not reviewable")
        variant = next(item for item in package.variants if _ref(item) == candidate.variant)
        return ReviewSelection(package, candidate, variant)

    def _verify_media(self, base: ProjectRevision, selection: ReviewSelection) -> None:
        from nemu_graph.domain.concept_png import concept_png_dimensions

        media = {item.asset.id: item for item in selection.package.media}
        for asset in selection.package.assets:
            if _ref(asset) in selection.variant.concept_assets:
                data = self._blobs.read_concept_blob(asset.blob)
                sheet = media.get(asset.id)
                if sheet is None or (len(data), *concept_png_dimensions(data)) != (
                    sheet.size_bytes,
                    sheet.width,
                    sheet.height,
                ):
                    raise StorageError("concept media does not match its recorded dimensions")
        pinned = {
            concept_reference_key(ref): ref
            for sheet in selection.package.media
            if sheet.asset in selection.variant.concept_assets
            for ref in sheet.references
        }
        verify_concept_references(
            ConceptReferencePackageV1(items=tuple(pinned[key] for key in sorted(pinned))),
            base.assets,
            self._blobs,
        )

    def apply(self, record: ConceptDecisionRecordV1) -> ConceptDecisionResultV1:
        """Apply the verified intent or verify its original disposition on replay."""
        stored = self._store.get_decision(record.command.decision_id)
        if stored is None or (stored.run_id, stored.round, stored.interrupt_id, stored.command) != (
            record.run_id,
            record.round,
            record.interrupt_id,
            record.command,
        ):
            raise WorkflowConflictError("concept review intent does not match")
        command = stored.command
        if stored.result is not None:
            if stored.result.revision_id is not None:
                self._verify_approval(
                    stored, self._projects.load_project_revision(stored.result.revision_id)
                )
            return stored.result
        selection = self._selection(stored)
        rejection = None
        if command.action == "approve":
            result = self._apply_approval(stored, selection)
        else:
            result = self._result(stored)
            if command.action == "reject":
                rejection = ApprovalDecision(
                    id=command.decision_id,
                    version=1,
                    source=SourceProvenance(kind="authored"),
                    variant=selection.candidate.variant,
                    decision="rejected",
                    reviewer_id=command.reviewer_id,
                    note=command.note,
                )
        try:
            self._store.finish_decision(result, rejection=rejection)
        except StorageError:
            if result.revision_id is not None:
                raise WorkflowInterruptedError() from None
            raise
        _LOGGER.info(
            "concept review applied",
            extra={
                "event": "concept_review_applied",
                "run_id": str(record.run_id),
                "entity_id": str(command.decision_id),
                "status": result.outcome,
                "operation": command.action,
                **(
                    {"revision_id": str(result.revision_id)}
                    if result.revision_id is not None
                    else {}
                ),
            },
        )
        return result

    def _apply_approval(
        self, record: ConceptDecisionRecordV1, selection: ReviewSelection
    ) -> ConceptDecisionResultV1:
        command = record.command
        revision_id = approval_revision_id(command.decision_id)
        try:
            published = self._projects.load_project_revision(revision_id)
        except NotFoundError:
            published = None
        if published is not None:
            child = self._verify_approval(record, published)
        else:
            try:
                base = self._projects.load_project_revision(command.expected_head)
                child = _approval_child(base, selection, command)
                self._verify_media(base, selection)
                self._projects.project_revision_transaction(
                    command.expected_head, self._verifier
                ).commit(
                    revision_id,
                    base.project,
                    child.assets,
                    child.editor,
                    origin="artist",
                    concept_approval=child.authorization,
                )
            except RevisionConflictError:
                if self._projects.head_revision_id() == command.expected_head:
                    raise StorageError("concept approval revision identity conflicts") from None
                return self._result(record, outcome="conflict")
            except ValueError:
                raise StorageError("concept approval payload is invalid") from None
        return self._result(record, revision_id=revision_id, entry=child.authorization.new_entry)

    def _verify_approval(
        self, record: ConceptDecisionRecordV1, child: ProjectRevision
    ) -> _ApprovalChild:
        command = record.command
        if command.action != "approve":
            raise StorageError("published concept decision is not an approval")
        try:
            base = self._projects.load_project_revision(command.expected_head)
            selection = self._selection(record)
            expected = _approval_child(base, selection, command)
        except (NotFoundError, WorkflowConflictError, ValueError):
            raise StorageError("approval-only revision proof is invalid") from None
        manifest = child.manifest
        if (
            not isinstance(manifest, Revision)
            or manifest.revision_id != approval_revision_id(command.decision_id)
            or manifest.parent_revision_id != command.expected_head
            or manifest.origin != "artist"
            or manifest.reviews
            or encode_project(child.project) != encode_project(base.project)
            or encode_json(child.assets) != encode_json(expected.assets)
            or encode_json(child.editor_map) != encode_json(expected.editor)
            or (
                record.result is not None
                and (record.result.revision_id, record.result.entry)
                != (manifest.revision_id, expected.authorization.new_entry)
            )
        ):
            raise StorageError("approval-only revision does not match the recorded decision")
        self._verify_media(base, selection)
        return expected

    def verify_descendant(self, base_id: UUID, revision_id: UUID) -> bool:
        seen: set[UUID] = set()
        while revision_id != base_id:
            if revision_id in seen:
                raise StorageError("concept revision ancestry contains a cycle")
            seen.add(revision_id)
            proof = self._store.find_revision_decision(revision_id)
            if proof is None:
                raise ConceptAncestryUnverifiedError()
            child = self._projects.load_project_revision(revision_id)
            self._verify_approval(proof, child)
            revision_id = proof.command.expected_head
        return True

    @staticmethod
    def _result(
        record: ConceptDecisionRecordV1,
        *,
        outcome: Literal["applied", "conflict"] = "applied",
        revision_id: UUID | None = None,
        entry: VersionRef | None = None,
    ) -> ConceptDecisionResultV1:
        return ConceptDecisionResultV1(
            decision_id=record.command.decision_id,
            review_id=record.command.review_id,
            round=record.round,
            action=record.command.action,
            outcome=outcome,
            revision_id=revision_id,
            entry=entry,
        )
