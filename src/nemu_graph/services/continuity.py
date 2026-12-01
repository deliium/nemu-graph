"""Bind authored continuity evidence and reduce it into canonical snapshots.

Everything here is pure: no storage, provider, renderer, or clock is consulted.
Bind failures raise sanitized ``InvalidDataError``; valid authored contradictions
stay inside the artifact as findings.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from uuid import UUID

from nemu_graph.domain.assets import AssetManifest, ConceptAsset
from nemu_graph.domain.continuity import (
    CONTINUITY_RECIPE_VERSION,
    REMEDIATIONS,
    CharacterDeclaration,
    ContinuityArtifactV1,
    ContinuityAssetPinV1,
    ContinuityAssetRefV1,
    ContinuityFindingV1,
    ContinuityInputV1,
    ContinuitySlotValueV1,
    ContinuitySnapshotV1,
    ContinuityStateV1,
    CostumeDeclaration,
    InferredCandidateV1,
    LocationDeclaration,
    ObservationFact,
    PropDeclaration,
    ScopeSubjectV1,
    SourceEvidenceV1,
    StateSlot,
    StateTransition,
    TransitionFact,
    encode_continuity_artifact,
    normalize_position,
)
from nemu_graph.domain.panel_direction import DirectionBeatSnapshotV1
from nemu_graph.domain.project import Chapter
from nemu_graph.domain.project_codec import encode_json
from nemu_graph.domain.revision_bundle import ProjectRevision
from nemu_graph.domain.story_plan import (
    SourceSpan,
    StoryPlan,
    encode_story_plan,
    story_plan_digest,
)
from nemu_graph.domain.values import VersionRef
from nemu_graph.domain.visual_bible import (
    AppearanceVariant,
    Character,
    DesignApproval,
    DesignVariant,
    Location,
    VisualBible,
    VisualBibleEntry,
)
from nemu_graph.errors import InvalidDataError, StorageError

MAX_FINDINGS = 256
_LOCAL_KINDS = frozenset(
    {"scene_location", "presence", "relative_position", "facing", "environment"}
)


@dataclass(frozen=True, slots=True)
class BoundFact:
    """One authored fact joined to its trusted StoryPlan span and pointer."""

    event_id: int
    ordinal: int
    event_sha256: str
    span: SourceSpan
    pointer: str
    fact: ObservationFact | TransitionFact


@dataclass(frozen=True, slots=True)
class BoundPanelBinding:
    """One panel binding ordered by project reading order."""

    panel_id: UUID
    event_id: int
    order: int


@dataclass(frozen=True, slots=True)
class BoundContinuityInput:
    """Validated, indexed evidence ready for deterministic reduction."""

    project_id: UUID
    chapter_id: UUID
    base_revision_id: UUID
    story_plan: StoryPlan
    story_plan_id: str
    input_sha256: str
    storyboard_sha256: str
    catalog_sha256: str
    document: ContinuityInputV1
    facts: tuple[BoundFact, ...]
    bindings: tuple[BoundPanelBinding, ...]
    candidates: tuple[InferredCandidateV1, ...]
    reading_order: tuple[UUID, ...]
    chapter: Chapter | None = field(default=None, repr=False)
    chapter_title: str = ""


def _chapter(revision: ProjectRevision, chapter_id: UUID) -> Chapter:
    for chapter in revision.project.chapters:
        if chapter.id == chapter_id:
            return chapter
    raise InvalidDataError("continuity chapter is not part of the revision")


def _digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def catalog_digest(assets: AssetManifest) -> str:
    return _digest(encode_json(assets))


def _exact_character(bible: VisualBible, ref: VersionRef) -> Character | None:
    return next(
        (item for item in bible.characters if item.id == ref.id and item.version == ref.version),
        None,
    )


def _exact_location(bible: VisualBible, ref: VersionRef) -> Location | None:
    return next(
        (item for item in bible.locations if item.id == ref.id and item.version == ref.version),
        None,
    )


def _exact_appearance(bible: VisualBible, ref: VersionRef) -> AppearanceVariant | None:
    return next(
        (item for item in bible.appearances if item.id == ref.id and item.version == ref.version),
        None,
    )


def _parse_catalog_ref(value: str) -> VersionRef | None:
    identifier, separator, version = value.partition("@")
    if separator != "@":
        return None
    try:
        parsed = UUID(identifier)
    except (ValueError, AttributeError, TypeError):
        return None
    if str(parsed) != identifier:
        return None
    try:
        number = int(version)
    except ValueError:
        return None
    if number < 1:
        return None
    return VersionRef(id=parsed, version=number)


def _candidate_requirements(
    document: ContinuityInputV1,
    plan: StoryPlan,
) -> tuple[InferredCandidateV1, ...]:
    characters = {
        (record.catalog_ref.id, record.catalog_ref.version): record.id
        for record in document.characters
        if record.catalog_ref is not None
    }
    locations = {
        (record.catalog_ref.id, record.catalog_ref.version): record.id
        for record in document.locations
        if record.catalog_ref is not None
    }
    candidates: list[InferredCandidateV1] = []
    for requirement in plan.visual_requirements:
        if requirement.kind not in ("character", "location"):
            continue
        if requirement.catalog_ref is None:
            continue
        reference = _parse_catalog_ref(requirement.catalog_ref)
        if reference is None:
            continue
        table = characters if requirement.kind == "character" else locations
        subject_id = table.get((reference.id, reference.version))
        if subject_id is None:
            continue
        candidates.append(
            InferredCandidateV1(
                kind=requirement.kind,
                label=requirement.label,
                subject_id=subject_id,
                catalog_ref=reference,
                event_ids=requirement.source_event_ids,
            )
        )
    return tuple(candidates)


def _validate_declarations(
    document: ContinuityInputV1,
    revision: ProjectRevision,
) -> None:
    bible = revision.assets.visual_bible
    for character in document.characters:
        if character.catalog_ref is None:
            continue
        if _exact_character(bible, character.catalog_ref) is None:
            raise InvalidDataError("continuity character catalog reference is unresolved")
    for location in document.locations:
        if location.catalog_ref is None:
            continue
        if _exact_location(bible, location.catalog_ref) is None:
            raise InvalidDataError("continuity location catalog reference is unresolved")
    by_character = {record.id: record for record in document.characters}
    for costume in document.costumes:
        if costume.catalog_ref is None:
            continue
        appearance = _exact_appearance(bible, costume.catalog_ref)
        if appearance is None:
            raise InvalidDataError("continuity costume catalog reference is unresolved")
        owner = by_character[costume.character_id]
        if owner.catalog_ref is None or appearance.character != owner.catalog_ref:
            raise InvalidDataError("continuity costume catalog owner does not match")


def _validate_fact_references(document: ContinuityInputV1) -> None:
    character_ids = {record.id for record in document.characters}
    costume_owners = {record.id: record.character_id for record in document.costumes}
    location_ids = {record.id for record in document.locations}
    prop_ids = {record.id for record in document.props}

    def check_slot(slot: StateSlot) -> None:
        if slot.character_id is not None and slot.character_id not in character_ids:
            raise InvalidDataError("continuity fact references an unknown character")
        if slot.costume_id is not None:
            owner = costume_owners.get(slot.costume_id)
            if owner is None or owner != slot.character_id:
                raise InvalidDataError("continuity fact references a costume of another character")
        if slot.location_id is not None and slot.location_id not in location_ids:
            raise InvalidDataError("continuity fact references an unknown location")
        if slot.prop_id is not None and slot.prop_id not in prop_ids:
            raise InvalidDataError("continuity fact references an unknown prop")
        if slot.holder_id is not None and slot.holder_id not in character_ids:
            raise InvalidDataError("continuity fact references an unknown holder")
        if slot.target_id is not None and slot.target_id not in character_ids:
            raise InvalidDataError("continuity fact references an unknown facing target")
        for subject in (slot.subject_id, slot.reference_id):
            if subject is None:
                continue
            if subject not in character_ids and subject not in prop_ids:
                raise InvalidDataError("continuity fact references an unknown subject")

    for fact in document.facts:
        if isinstance(fact, ObservationFact):
            check_slot(fact.slot)
            continue
        check_slot(fact.transition.slot)
        if fact.transition.expected_previous is not None:
            check_slot(fact.transition.expected_previous)


def _validate_panel_bindings(
    document: ContinuityInputV1,
    chapter: Chapter,
    event_count: int,
) -> tuple[BoundPanelBinding, ...]:
    order: list[UUID] = []
    for page in chapter.pages:
        order.extend(panel.id for panel in page.panels_in_reading_order())
    positions = {panel_id: index for index, panel_id in enumerate(order)}
    bound: list[BoundPanelBinding] = []
    for binding in document.panel_bindings:
        position = positions.get(binding.panel_id)
        if position is None:
            raise InvalidDataError("continuity panel binding does not resolve")
        if binding.event_id > event_count:
            raise InvalidDataError("continuity panel binding event does not resolve")
        bound.append(
            BoundPanelBinding(
                panel_id=binding.panel_id,
                event_id=binding.event_id,
                order=position,
            )
        )
    bound.sort(key=lambda item: item.order)
    previous = 0
    for item in bound:
        if item.event_id < previous:
            raise InvalidDataError("continuity panel bindings are not in reading order")
        previous = item.event_id
    return tuple(bound)


def bind_continuity_inputs(
    story_plan: StoryPlan,
    story_plan_id: str,
    revision: ProjectRevision,
    input_document: ContinuityInputV1,
    input_digest: str,
) -> BoundContinuityInput:
    """Join evidence to one exact published plan and pinned revision."""

    if story_plan_digest(encode_story_plan(story_plan)) != story_plan_id:
        raise InvalidDataError("continuity story plan digest does not match")
    if input_document.story_plan_id != story_plan_id:
        raise InvalidDataError("continuity evidence names another story plan")
    chapter = _chapter(revision, story_plan.chapter_id)
    if (
        story_plan.project_id != revision.project.id
        or story_plan.base_revision_id != revision.manifest.revision_id
    ):
        raise InvalidDataError("continuity story plan is not part of the pinned revision")

    _validate_declarations(input_document, revision)
    _validate_fact_references(input_document)

    events = {anchor.event_id: anchor for anchor in story_plan.events}
    bound: list[BoundFact] = []
    for index, fact in enumerate(input_document.facts):
        anchor = events.get(fact.event_id)
        if anchor is None:
            raise InvalidDataError("continuity fact event does not resolve")
        if anchor.sha256 != fact.event_sha256:
            raise InvalidDataError("continuity fact event digest does not match")
        bound.append(
            BoundFact(
                event_id=fact.event_id,
                ordinal=fact.ordinal,
                event_sha256=fact.event_sha256,
                span=anchor.span,
                pointer=f"/facts/{index}",
                fact=fact,
            )
        )
    bound.sort(key=lambda item: (item.event_id, item.ordinal))

    bindings = _validate_panel_bindings(input_document, chapter, len(story_plan.events))

    return BoundContinuityInput(
        project_id=story_plan.project_id,
        chapter_id=story_plan.chapter_id,
        base_revision_id=story_plan.base_revision_id,
        story_plan=story_plan,
        story_plan_id=story_plan_id,
        input_sha256=input_digest,
        storyboard_sha256=revision.manifest.storyboard_sha256,
        catalog_sha256=catalog_digest(revision.assets),
        document=input_document,
        facts=tuple(bound),
        bindings=bindings,
        candidates=_candidate_requirements(input_document, story_plan),
        reading_order=tuple(binding.panel_id for binding in bindings),
        chapter=chapter,
        chapter_title=chapter.title,
    )


@dataclass(slots=True)
class _Confirmed:
    slot: StateSlot
    provenance: str
    evidence: SourceEvidenceV1


@dataclass(slots=True)
class _Dispute:
    target: StateSlot
    baseline: _Confirmed | None


class _Reducer:
    """Deterministic single pass over scene-ordered facts."""

    def __init__(
        self,
        bound: BoundContinuityInput,
        *,
        capture_map: Mapping[int, tuple[str, ...]] | None = None,
    ) -> None:
        self._bound = bound
        self._capture_map = {} if capture_map is None else dict(capture_map)
        self._captures: list[DirectionBeatSnapshotV1] = []
        self._confirmed: dict[tuple[str, ...], _Confirmed] = {}
        self._disputes: dict[tuple[str, ...], _Dispute] = {}
        self._missing: dict[tuple[str, ...], StateSlot] = {}
        self._environment_history: dict[tuple[str, ...], _Confirmed] = {}
        self._named_characters: set[UUID] = set()
        self._named_props: set[UUID] = set()
        self._findings: list[tuple[tuple[object, ...], ContinuityFindingV1]] = []
        self._panel_targets: dict[int, list[UUID]] = {}
        for binding in bound.bindings:
            self._panel_targets.setdefault(binding.event_id, []).append(binding.panel_id)
        self._snapshots: list[ContinuitySnapshotV1] = []

    # -- evidence helpers -------------------------------------------------
    def _evidence(
        self,
        item: BoundFact,
        *,
        decision_id: UUID | None = None,
    ) -> SourceEvidenceV1:
        return SourceEvidenceV1(
            event_id=item.event_id,
            ordinal=item.ordinal,
            event_sha256=item.event_sha256,
            span=item.span,
            input_sha256=self._bound.input_sha256,
            pointer=item.pointer,
            decision_id=decision_id,
        )

    def _record(
        self,
        code: str,
        item: BoundFact,
        *,
        slot: StateSlot | None,
        entity_id: UUID | None = None,
        previous: SourceEvidenceV1 | None = None,
        current: SourceEvidenceV1 | None = None,
        panel_id: UUID | None = None,
    ) -> None:
        evidence = current or self._evidence(item)
        finding = ContinuityFindingV1(
            code=code,
            severity="warning",
            slot=None if slot is None else slot.kind,
            entity_id=entity_id,
            current=evidence,
            previous=previous,
            panel_id=panel_id,
            remediation=REMEDIATIONS[code],
        )
        identity = "" if slot is None else "|".join(slot.identity())
        key: tuple[object, ...] = (item.event_id, item.ordinal, code, identity)
        self._findings.append((key, finding))

    def _name(self, slot: StateSlot) -> None:
        for value in (slot.character_id, slot.holder_id, slot.target_id):
            if value is not None:
                self._named_characters.add(value)
        if slot.prop_id is not None:
            self._named_props.add(slot.prop_id)
        for value in (slot.subject_id, slot.reference_id):
            if value is None:
                continue
            if self._is_character(value):
                self._named_characters.add(value)
            else:
                self._named_props.add(value)

    def _is_character(self, value: UUID) -> bool:
        return any(record.id == value for record in self._bound.document.characters)

    def _character(self, value: UUID) -> CharacterDeclaration | None:
        return next(
            (record for record in self._bound.document.characters if record.id == value),
            None,
        )

    def _prop(self, value: UUID) -> PropDeclaration | None:
        return next((record for record in self._bound.document.props if record.id == value), None)

    def _location(self, value: UUID) -> LocationDeclaration | None:
        return next(
            (record for record in self._bound.document.locations if record.id == value), None
        )

    def _costume(self, value: UUID) -> CostumeDeclaration | None:
        return next(
            (record for record in self._bound.document.costumes if record.id == value), None
        )

    def _baseline(self, identity: tuple[str, ...]) -> _Confirmed | None:
        confirmed = self._confirmed.get(identity)
        if confirmed is not None:
            return confirmed
        dispute = self._disputes.get(identity)
        if dispute is not None and dispute.baseline is not None:
            return dispute.baseline
        return self._environment_history.get(identity)

    def _reset_locals(self) -> None:
        for identity in list(self._confirmed):
            if self._confirmed[identity].slot.kind in _LOCAL_KINDS:
                del self._confirmed[identity]
        for identity in list(self._disputes):
            if self._disputes[identity].target.kind in _LOCAL_KINDS:
                del self._disputes[identity]
        for identity in list(self._missing):
            if self._missing[identity].kind in _LOCAL_KINDS:
                del self._missing[identity]

    def _clear_staging(self, character_id: UUID) -> None:
        for identity in list(self._confirmed):
            slot = self._confirmed[identity].slot
            if slot.kind == "facing" and slot.character_id == character_id:
                del self._confirmed[identity]
            elif slot.kind == "relative_position" and character_id in (
                slot.subject_id,
                slot.reference_id,
            ):
                del self._confirmed[identity]
        for identity in list(self._disputes):
            slot = self._disputes[identity].target
            if slot.kind == "facing" and slot.character_id == character_id:
                del self._disputes[identity]
            elif slot.kind == "relative_position" and character_id in (
                slot.subject_id,
                slot.reference_id,
            ):
                del self._disputes[identity]

    def _absent(self, character_id: UUID) -> bool:
        entry = self._confirmed.get(("presence", str(character_id)))
        return entry is not None and entry.slot.presence == "absent"

    def _confirm(
        self,
        slot: StateSlot,
        identity: tuple[str, ...],
        item: BoundFact,
        provenance: str,
        *,
        decision_id: UUID | None = None,
    ) -> _Confirmed:
        record = _Confirmed(
            slot=slot,
            provenance=provenance,
            evidence=self._evidence(item, decision_id=decision_id),
        )
        self._confirmed[identity] = record
        self._disputes.pop(identity, None)
        self._missing.pop(identity, None)
        if slot.kind == "environment":
            self._environment_history[identity] = record
        return record

    def _contradiction_code(self, slot: StateSlot) -> str:
        if slot.kind == "costume":
            return "unexplained_costume_change"
        if slot.kind == "prop_custody":
            return "prop_custody_conflict"
        if slot.kind == "scene_location":
            return "unexplained_location_change"
        if slot.kind == "presence":
            return "unexplained_presence_change"
        if slot.kind == "environment":
            return "unexplained_environment_change"
        return "spatial_conflict"

    def _observe(self, item: BoundFact, slot: StateSlot) -> None:
        if slot.kind == "relative_position":
            slot = normalize_position(slot)
        identity = slot.identity()
        self._name(slot)

        if slot.kind in ("relative_position", "facing"):
            participants = (
                (slot.subject_id, slot.reference_id)
                if slot.kind == "relative_position"
                else (slot.character_id,)
            )
            for participant in participants:
                if (
                    participant is not None
                    and self._is_character(participant)
                    and self._absent(participant)
                ):
                    self._record(
                        "spatial_conflict",
                        item,
                        slot=slot,
                        entity_id=participant,
                    )
                    return

        if slot.kind == "environment":
            location = self._confirmed.get(("scene_location",))
            if location is None or location.slot.location_id != slot.location_id:
                self._record(
                    "location_context_required",
                    item,
                    slot=slot,
                    entity_id=slot.location_id,
                )
                return
            if identity in self._missing:
                del self._missing[identity]

        dispute = self._disputes.get(identity)
        if dispute is not None:
            baseline = dispute.baseline
            if baseline is not None and baseline.slot == slot:
                return
            self._record(
                self._contradiction_code(slot),
                item,
                slot=slot,
                entity_id=_entity(slot),
                previous=None if baseline is None else baseline.evidence,
            )
            return

        confirmed = self._confirmed.get(identity)
        if confirmed is None and slot.kind == "environment":
            confirmed = self._environment_history.get(identity)
        if confirmed is None:
            self._confirm(slot, identity, item, "authored")
            return
        if confirmed.slot == slot:
            if identity not in self._confirmed:
                self._confirmed[identity] = confirmed
            return
        self._confirmed.pop(identity, None)
        self._disputes[identity] = _Dispute(target=slot, baseline=confirmed)
        self._record(
            self._contradiction_code(slot),
            item,
            slot=slot,
            entity_id=_entity(slot),
            previous=confirmed.evidence,
        )

    def _transition(
        self, item: BoundFact, transition: StateTransition, fact: TransitionFact
    ) -> None:
        slot = transition.slot
        if slot.kind == "relative_position":
            slot = normalize_position(slot)
        identity = slot.identity()
        self._name(slot)

        if slot.kind in ("relative_position", "facing"):
            participants = (
                (slot.subject_id, slot.reference_id)
                if slot.kind == "relative_position"
                else (slot.character_id,)
            )
            for participant in participants:
                if (
                    participant is not None
                    and self._is_character(participant)
                    and self._absent(participant)
                ):
                    self._record(
                        "spatial_conflict",
                        item,
                        slot=slot,
                        entity_id=participant,
                    )
                    return

        if transition.expected_previous is not None:
            expected = transition.expected_previous
            if expected.kind == "relative_position":
                expected = normalize_position(expected)
            baseline = self._baseline(identity)
            if baseline is None or baseline.slot != expected:
                self._record(
                    "transition_precondition",
                    item,
                    slot=slot,
                    entity_id=_entity(slot),
                    previous=None if baseline is None else baseline.evidence,
                )
                return

        if transition.operation == "clear":
            self._confirmed.pop(identity, None)
            self._disputes.pop(identity, None)
            if slot.kind == "environment":
                self._environment_history.pop(identity, None)
            self._missing[identity] = slot
            if slot.kind == "scene_location":
                self._reset_locals()
                self._missing[identity] = slot
            return

        if slot.kind == "scene_location":
            self._reset_locals()
        self._confirm(slot, identity, item, fact.provenance, decision_id=fact.decision_id)
        if slot.kind == "presence" and slot.presence == "absent":
            assert slot.character_id is not None
            self._clear_staging(slot.character_id)

    def _apply(self, item: BoundFact) -> None:
        fact = item.fact
        if isinstance(fact, TransitionFact):
            self._transition(item, fact.transition, fact)
            return
        self._observe(item, fact.slot)

    # -- snapshots --------------------------------------------------------
    def _scope_subjects(self) -> tuple[ScopeSubjectV1, ...]:
        subjects: list[ScopeSubjectV1] = []
        for character in self._bound.document.characters:
            if character.id not in self._named_characters:
                continue
            costume_id = None
            costume_ref = None
            costume_label = None
            confirmed = self._confirmed.get(("costume", str(character.id)))
            if confirmed is not None:
                costume_id = confirmed.slot.costume_id
                declaration = None if costume_id is None else self._costume(costume_id)
                costume_ref = None if declaration is None else declaration.catalog_ref
                costume_label = None if declaration is None else declaration.label
            subjects.append(
                ScopeSubjectV1(
                    kind="character",
                    id=character.id,
                    name=character.name,
                    catalog_ref=character.catalog_ref,
                    traits=character.traits,
                    costume_id=costume_id,
                    costume_label=costume_label,
                    costume_catalog_ref=costume_ref,
                )
            )
        for prop in self._bound.document.props:
            if prop.id in self._named_props:
                subjects.append(ScopeSubjectV1(kind="prop", id=prop.id, name=prop.name))
        return tuple(subjects)

    def _in_scope(self, slot: StateSlot, location_id: UUID | None) -> bool:
        if slot.kind == "scene_location":
            return slot.location_id == location_id
        if slot.kind == "environment":
            return slot.location_id == location_id
        if slot.kind == "prop_custody":
            return slot.prop_id in self._named_props
        character_ids = {
            value
            for value in (
                slot.character_id,
                slot.holder_id,
                slot.target_id,
            )
            if value is not None
        }
        if slot.kind == "relative_position":
            subjects = {slot.subject_id, slot.reference_id}
            return subjects <= (self._named_characters | self._named_props)
        if character_ids:
            return character_ids <= self._named_characters
        return False

    def _state(self) -> ContinuityStateV1:
        location = self._confirmed.get(("scene_location",))
        location_id = None if location is None else location.slot.location_id
        confirmed = [
            ContinuitySlotValueV1(
                slot=record.slot,
                provenance=record.provenance,  # type: ignore[arg-type]
                evidence=record.evidence,
            )
            for record in self._confirmed.values()
            if self._in_scope(record.slot, location_id)
        ]
        missing = [slot for slot in self._missing.values() if self._in_scope(slot, location_id)]
        disputed = [
            dispute.target
            for dispute in self._disputes.values()
            if self._in_scope(dispute.target, location_id)
        ]
        return ContinuityStateV1(
            confirmed=tuple(sorted(confirmed, key=lambda item: item.slot.sort_key())),
            missing=tuple(sorted(missing, key=lambda item: item.sort_key())),
            disputed=tuple(sorted(disputed, key=lambda item: item.sort_key())),
        )

    def _candidates(self, scene_start: int, capture: int) -> tuple[InferredCandidateV1, ...]:
        selected = [
            candidate
            for candidate in self._bound.candidates
            if any(scene_start <= event <= capture for event in candidate.event_ids)
        ]
        return tuple(
            sorted(selected, key=lambda item: (str(item.subject_id), item.kind, item.label))
        )

    def _snapshot(
        self,
        scene_id: str,
        phase: str,
        event_id: int,
        scene_start: int,
        panel_id: UUID | None = None,
    ) -> ContinuitySnapshotV1:
        location = self._confirmed.get(("scene_location",))
        location_id = None if location is None else location.slot.location_id
        declaration = None if location_id is None else self._location(location_id)
        return ContinuitySnapshotV1(
            scene_id=scene_id,
            phase=phase,  # type: ignore[arg-type]
            event_id=event_id,
            panel_id=panel_id,
            state=self._state(),
            scope_subjects=self._scope_subjects(),
            location_id=location_id,
            location_name=None if declaration is None else declaration.name,
            location_catalog_ref=None if declaration is None else declaration.catalog_ref,
            candidates=self._candidates(scene_start, event_id),
        )

    def _capture(self, scene_id: str, event_id: int, beat_id: str) -> None:
        """Capture exact beat-end facts without history-heavy media pins."""

        location = self._confirmed.get(("scene_location",))
        location_id = None if location is None else location.slot.location_id
        declaration = None if location_id is None else self._location(location_id)
        self._captures.append(
            DirectionBeatSnapshotV1(
                beat_id=beat_id,
                scene_id=scene_id,
                event_id=event_id,
                state=self._state(),
                subject_ids=tuple(
                    sorted({subject.id for subject in self._scope_subjects()}, key=str)
                ),
                scope_subjects=self._scope_subjects(),
                location_id=location_id,
                location_name=None if declaration is None else declaration.name,
                location_catalog_ref=None if declaration is None else declaration.catalog_ref,
            )
        )

    def captures(self) -> tuple[DirectionBeatSnapshotV1, ...]:
        return tuple(self._captures)

    # -- main pass --------------------------------------------------------
    def evaluate(self) -> ContinuityArtifactV1:
        grouped: dict[int, list[BoundFact]] = {}
        for item in self._bound.facts:
            grouped.setdefault(item.event_id, []).append(item)

        panel_snapshots: dict[UUID, ContinuitySnapshotV1] = {}
        for scene in self._bound.story_plan.scenes:
            self._reset_locals()
            self._named_characters.clear()
            self._named_props.clear()
            for event_id in range(scene.event_start, scene.event_end + 1):
                for item in grouped.get(event_id, ()):
                    self._apply(item)
                for beat_id in self._capture_map.get(event_id, ()):
                    self._capture(scene.scene_id, event_id, beat_id)
                if event_id == scene.event_start:
                    self._snapshots.append(
                        self._snapshot(scene.scene_id, "entry", event_id, scene.event_start)
                    )
                for panel_id in self._panel_targets.get(event_id, ()):
                    panel_snapshots[panel_id] = self._snapshot(
                        scene.scene_id,
                        "panel",
                        event_id,
                        scene.event_start,
                        panel_id,
                    )
            self._snapshots.append(
                self._snapshot(scene.scene_id, "exit", scene.event_end, scene.event_start)
            )

        ordered_snapshots = self._order_snapshots(panel_snapshots)

        findings, omitted = self._ordered_findings()
        artifact = ContinuityArtifactV1(
            schema_version=1,
            recipe_version=CONTINUITY_RECIPE_VERSION,
            project_id=self._bound.project_id,
            chapter_id=self._bound.chapter_id,
            base_revision_id=self._bound.base_revision_id,
            story_plan_id=self._bound.story_plan_id,
            storyboard_sha256=self._bound.storyboard_sha256,
            input_sha256=self._bound.input_sha256,
            catalog_sha256=self._bound.catalog_sha256,
            snapshots=tuple(ordered_snapshots),
            findings=findings,
            findings_omitted=omitted,
        )
        encode_continuity_artifact(artifact)
        return artifact

    def _order_snapshots(
        self,
        panel_snapshots: Mapping[UUID, ContinuitySnapshotV1],
    ) -> list[ContinuitySnapshotV1]:
        ordered: list[ContinuitySnapshotV1] = []
        entries = [snapshot for snapshot in self._snapshots if snapshot.phase in ("entry", "exit")]
        by_scene: dict[str, dict[str, ContinuitySnapshotV1]] = {}
        for snapshot in entries:
            by_scene.setdefault(snapshot.scene_id, {})[snapshot.phase] = snapshot
        panels_by_scene: dict[str, list[ContinuitySnapshotV1]] = {}
        panel_order = {panel_id: index for index, panel_id in enumerate(self._bound.reading_order)}
        for snapshot in panel_snapshots.values():
            panels_by_scene.setdefault(snapshot.scene_id, []).append(snapshot)
        for scene in self._bound.story_plan.scenes:
            group = by_scene.get(scene.scene_id, {})
            if "entry" in group:
                ordered.append(group["entry"])
            if "exit" in group:
                ordered.append(group["exit"])
            panels = panels_by_scene.get(scene.scene_id, [])
            panels.sort(
                key=lambda item: (
                    panel_order.get(item.panel_id, 0) if item.panel_id is not None else 0
                )
            )
            ordered.extend(panels)
        return ordered

    def _ordered_findings(self) -> tuple[tuple[ContinuityFindingV1, ...], int]:
        anchored = [item for item in self._findings if item[1].code != "panel_binding_missing"]
        anchored.sort(key=lambda item: item[0])
        bound = {item.panel_id for item in self._bound.bindings}
        unbound: list[ContinuityFindingV1] = []
        chapter = self._bound.chapter
        if chapter is not None:
            for page in chapter.pages:
                for panel in page.panels_in_reading_order():
                    if panel.id in bound:
                        continue
                    unbound.append(
                        ContinuityFindingV1(
                            code="panel_binding_missing",
                            severity="warning",
                            panel_id=panel.id,
                            remediation=REMEDIATIONS["panel_binding_missing"],
                        )
                    )
        findings = [finding for _, finding in anchored] + unbound
        return tuple(findings[:MAX_FINDINGS]), max(0, len(findings) - MAX_FINDINGS)


def _entity(slot: StateSlot) -> UUID | None:
    return slot.character_id or slot.prop_id or slot.location_id or slot.subject_id


def evaluate_continuity(bound: BoundContinuityInput) -> ContinuityArtifactV1:
    """Reduce bound evidence into immutable scene and panel snapshots."""

    return _Reducer(bound).evaluate()


def evaluate_continuity_with_captures(
    bound: BoundContinuityInput,
    capture_map: Mapping[int, tuple[str, ...]],
) -> tuple[ContinuityArtifactV1, tuple[DirectionBeatSnapshotV1, ...]]:
    """Reduce continuity and capture exact beat-end evidence in one pass.

    The capture map is keyed by source event and names the beat whose final
    event it is. Existing artifact bytes are unchanged; the captures are a
    separate page-local projection used by panel direction.
    """

    reducer = _Reducer(bound, capture_map=capture_map)
    artifact = reducer.evaluate()
    return artifact, reducer.captures()


# ---------------------------------------------------------------------------
# Approved visual-bible references
# ---------------------------------------------------------------------------


def _latest_entries(bible: VisualBible) -> list[VisualBibleEntry]:
    latest: dict[UUID, VisualBibleEntry] = {}
    for entry in bible.entries:
        current = latest.get(entry.id)
        if current is None or entry.version > current.version:
            latest[entry.id] = entry
    return list(latest.values())


def _entry_key(entry: VisualBibleEntry) -> tuple[str, UUID | None, int]:
    reference = entry.subject.ref
    return (
        entry.subject.kind,
        None if reference is None else reference.id,
        entry.version,
    )


def confirmed_present_characters(
    snapshot: ContinuitySnapshotV1 | DirectionBeatSnapshotV1,
) -> set[UUID]:
    return {
        slot.slot.character_id
        for slot in snapshot.state.confirmed
        if slot.slot.kind == "presence"
        and slot.slot.presence == "present"
        and slot.slot.character_id is not None
    }


def confirmed_visual_location(
    snapshot: ContinuitySnapshotV1 | DirectionBeatSnapshotV1,
) -> bool:
    return snapshot.location_id is not None and not any(
        slot.kind == "scene_location" for slot in snapshot.state.disputed
    )


def resolve_approved_pins(
    snapshot: ContinuitySnapshotV1,
    assets: AssetManifest,
) -> tuple[ContinuityAssetPinV1, ...]:
    """Resolve exact approved catalog designs for one snapshot scope."""

    bible = assets.visual_bible
    latest = _latest_entries(bible)
    approvals = {(item.id, item.version): item for item in bible.approvals}
    variants = {(item.id, item.version): item for item in bible.variants}
    concepts = {(item.id, item.version): item for item in assets.concepts}
    entries_by_subject: dict[tuple[str, UUID | None], VisualBibleEntry] = {}
    for entry in latest:
        if entry.status != "approved" or entry.approval is None:
            continue
        if entry.subject.kind not in ("character", "location", "appearance"):
            continue
        reference = entry.subject.ref
        key = (entry.subject.kind, None if reference is None else reference.id)
        entries_by_subject.setdefault(key, entry)

    disputed = {slot.identity() for slot in snapshot.state.disputed}
    present = confirmed_present_characters(snapshot)
    pins: list[ContinuityAssetPinV1] = []

    for subject in snapshot.scope_subjects:
        if subject.kind != "character":
            continue
        if subject.id not in present:
            continue
        if ("costume", str(subject.id)) in disputed:
            continue
        candidates: list[VisualBibleEntry] = []
        if subject.costume_catalog_ref is not None:
            costume_entry = entries_by_subject.get(("appearance", subject.costume_catalog_ref.id))
            if (
                costume_entry is not None
                and costume_entry.subject.ref == subject.costume_catalog_ref
            ):
                candidates.append(costume_entry)
        if not candidates and subject.catalog_ref is not None:
            identity_entry = entries_by_subject.get(("character", subject.catalog_ref.id))
            if identity_entry is not None and identity_entry.subject.ref == subject.catalog_ref:
                candidates.append(identity_entry)
        for candidate_entry in candidates:
            pins.append(
                _pin_for(candidate_entry, approvals, variants, concepts).model_copy(
                    update={"kind": "character", "subject_id": subject.id}
                )
            )

    if (
        snapshot.location_catalog_ref is not None
        and confirmed_visual_location(snapshot)
        and snapshot.location_id is not None
    ):
        location_entry = entries_by_subject.get(("location", snapshot.location_catalog_ref.id))
        if (
            location_entry is not None
            and location_entry.subject.ref == snapshot.location_catalog_ref
        ):
            pins.append(
                _pin_for(location_entry, approvals, variants, concepts).model_copy(
                    update={"subject_id": snapshot.location_id}
                )
            )

    return _dedupe_pins(pins)


def _pin_for(
    entry: VisualBibleEntry,
    approvals: Mapping[tuple[UUID, int], DesignApproval],
    variants: Mapping[tuple[UUID, int], DesignVariant],
    concepts: Mapping[tuple[UUID, int], ConceptAsset],
) -> ContinuityAssetPinV1:
    if entry.approval is None:
        raise StorageError("continuity entry approval is missing")
    approval = approvals.get((entry.approval.id, entry.approval.version))
    if approval is None or approval.decision != "approved":
        raise StorageError("continuity approval is not applicable")
    variant = variants.get((approval.variant.id, approval.variant.version))
    if variant is None:
        raise StorageError("continuity design variant is missing")
    if not variant.concept_assets:
        raise StorageError("continuity approved variant has no concept assets")
    resolved: list[ContinuityAssetRefV1] = []
    for reference in variant.concept_assets:
        concept = concepts.get((reference.id, reference.version))
        if concept is None:
            raise StorageError("continuity concept asset is missing")
        resolved.append(
            ContinuityAssetRefV1(
                asset=reference,
                blob_id=concept.blob.blob_id,
                blob_sha256=concept.blob.sha256,
            )
        )
    if entry.subject.ref is None:
        raise StorageError("continuity entry subject is missing")
    return ContinuityAssetPinV1(
        kind=("character" if entry.subject.kind in ("character", "appearance") else "location"),
        subject_id=entry.subject.ref.id,
        entry=VersionRef(id=entry.id, version=entry.version),
        approval=entry.approval,
        assets=tuple(sorted(resolved, key=lambda item: (str(item.asset.id), item.asset.version))),
    )


def _dedupe_pins(pins: list[ContinuityAssetPinV1]) -> tuple[ContinuityAssetPinV1, ...]:
    """Keep the first full provenance record per exact subject and asset version."""

    grouped: dict[tuple[str, str, UUID, int], ContinuityAssetPinV1] = {}
    assets: dict[tuple[str, str, UUID, int], dict[tuple[UUID, int], ContinuityAssetRefV1]] = {}
    for pin in sorted(pins, key=lambda item: (item.kind, str(item.subject_id))):
        key = (pin.kind, str(pin.subject_id), pin.entry.id, pin.entry.version)
        grouped.setdefault(key, pin)
        bucket = assets.setdefault(key, {})
        for asset in pin.assets:
            bucket.setdefault((asset.asset.id, asset.asset.version), asset)
    result = [
        grouped[key].model_copy(
            update={
                "assets": tuple(
                    sorted(
                        bucket.values(), key=lambda item: (str(item.asset.id), item.asset.version)
                    )
                )
            }
        )
        for key, bucket in assets.items()
    ]
    return tuple(
        sorted(
            result,
            key=lambda item: (
                item.kind,
                str(item.subject_id),
                str(item.entry.id),
                item.entry.version,
            ),
        )
    )


def enrich_snapshot_pins(
    artifact: ContinuityArtifactV1,
    assets: AssetManifest,
) -> ContinuityArtifactV1:
    """Return a copy of the artifact with approved reference pins attached."""

    snapshots = tuple(
        snapshot.model_copy(update={"asset_pins": resolve_approved_pins(snapshot, assets)})
        for snapshot in artifact.snapshots
    )
    return artifact.model_copy(update={"snapshots": snapshots})


__all__ = [
    "BoundContinuityInput",
    "BoundFact",
    "BoundPanelBinding",
    "bind_continuity_inputs",
    "catalog_digest",
    "enrich_snapshot_pins",
    "evaluate_continuity",
    "evaluate_continuity_with_captures",
    "resolve_approved_pins",
]
