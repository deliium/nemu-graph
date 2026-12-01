"""Verified page-local evidence for creative panel direction.

This module turns already published narrative and continuity artifacts into
immutable, page-scoped seeds. It performs no provider call, no image work, and no
geometry. The creative model receives only a bounded projection of these seeds.
"""

from __future__ import annotations

import copy
import hashlib
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal, cast
from uuid import UUID

from nemu_graph.domain.continuity import (
    CharacterDeclaration,
    ContinuityArtifactV1,
    ContinuityInputV1,
    continuity_input_digest,
    decode_continuity_input,
)
from nemu_graph.domain.panel_direction import (
    MAX_SEED_BYTES,
    PANEL_DIRECTION_PAGE_SCHEMA_VERSION,
    PANEL_DIRECTION_SEED_SCHEMA_VERSION,
    BlockingEntryV1,
    DesignSlotKind,
    DirectionAssetPinV1,
    DirectionBeatSnapshotV1,
    DirectionBeatV1,
    DirectionDesignPinV1,
    DirectionDesignRecordV1,
    DirectionDesignTextV1,
    DirectionExcerptV1,
    DirectionPageSeedV1,
    DirectionSegmentV1,
    DirectionSubjectV1,
    DirectionTextSourceV1,
    EyelineEntryV1,
    PageDirectionV1,
    PanelDirectionV1,
    RegionV1,
    TextAllocationV1,
    TextKind,
    design_pin_digest,
    design_text_digest,
    direction_seed_digest,
    encode_direction_seed,
    encode_page_direction,
    panel_slot_id,
)
from nemu_graph.domain.revision_bundle import ProjectRevision
from nemu_graph.domain.story_plan import (
    StoryPlan,
    encode_story_plan,
    story_plan_digest,
)
from nemu_graph.domain.values import VersionRef
from nemu_graph.domain.visual_bible import (
    AppearanceVariant,
    Character,
    EntrySubject,
    Location,
    VisualBible,
)
from nemu_graph.errors import GenerationInputError, InvalidDataError
from nemu_graph.generation.panel_direction_stages import (
    PANEL_DIRECTION_SPEC,
    DirectionPageDecisionV1,
    DirectionPanelDecisionV1,
    validate_direction_decision,
)
from nemu_graph.generation.stages import (
    REPAIR_HINT_ALLOWANCE,
    StageInput,
    build_stage_input,
)
from nemu_graph.services.concept_projection import (
    ResolvedDesign,
    direction_records,
    direction_subject_chains,
    resolve_design,
)
from nemu_graph.services.continuity import (
    bind_continuity_inputs,
    evaluate_continuity_with_captures,
)
from nemu_graph.services.generation_gateway import GenerationPolicy
from nemu_graph.services.story_planning import (
    verify_plan_against_projection,
    verify_plan_against_source,
)

_LOGGER = logging.getLogger("nemu_graph.services.panel_direction")

SLOT_ORDER: tuple[DesignSlotKind, ...] = (
    "project_style",
    "location",
    "character",
    "appearance",
)


@dataclass(frozen=True, slots=True)
class DirectionSeedBundle:
    """Ordered page seeds for one chapter direction run."""

    pages: tuple[DirectionPageSeedV1, ...]

    def __post_init__(self) -> None:
        if not self.pages:
            raise ValueError("direction seed bundle is empty")
        if [page.page_number for page in self.pages] != list(range(1, len(self.pages) + 1)):
            raise ValueError("direction seed pages are unordered")

    def page(self, page_number: int) -> DirectionPageSeedV1:
        for page in self.pages:
            if page.page_number == page_number:
                return page
        raise InvalidDataError("direction page is unknown")


def _digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _chapter_in(revision: ProjectRevision, chapter_id: UUID) -> None:
    if revision.project.id is None:
        raise InvalidDataError("visual revision is invalid")
    if not any(chapter.id == chapter_id for chapter in revision.project.chapters):
        raise InvalidDataError("visual revision does not contain the chapter")


def _verify_continuity(
    plan: StoryPlan,
    plan_id: str,
    continuity: ContinuityArtifactV1,
    continuity_id: str,
    document: ContinuityInputV1,
    input_bytes: bytes,
    base_revision: ProjectRevision,
) -> tuple[ContinuityArtifactV1, tuple[DirectionBeatSnapshotV1, ...], Mapping[int, tuple[str, ...]]]:
    if continuity_artifact_digest(continuity) != continuity_id:
        raise InvalidDataError("continuity digest does not match")
    if (
        continuity.project_id != plan.project_id
        or continuity.chapter_id != plan.chapter_id
        or continuity.base_revision_id != plan.base_revision_id
        or continuity.story_plan_id != plan_id
    ):
        raise InvalidDataError("continuity does not belong to the story plan")
    if document.story_plan_id != plan_id:
        raise InvalidDataError("continuity evidence names another story plan")
    input_digest = continuity_input_digest(input_bytes)
    if input_digest != continuity.input_sha256:
        raise InvalidDataError("continuity input digest does not match")
    bound = bind_continuity_inputs(plan, plan_id, base_revision, document, input_digest)
    if continuity.catalog_sha256 != bound.catalog_sha256:
        raise InvalidDataError("continuity catalog digest does not match")
    if continuity.storyboard_sha256 != bound.storyboard_sha256:
        raise InvalidDataError("continuity storyboard digest does not match")

    captures: dict[int, list[str]] = {}
    for beat in plan.beats:
        for scene in plan.scenes:
            intersection = [
                event_id
                for event_id in beat.event_ids
                if scene.event_start <= event_id <= scene.event_end
            ]
            if intersection:
                captures.setdefault(intersection[-1], []).append(beat.beat_id)
    capture_map = {
        event_id: tuple(dict.fromkeys(beat_ids)) for event_id, beat_ids in captures.items()
    }
    rebuilt, beat_snapshots = evaluate_continuity_with_captures(bound, capture_map)
    if not _same_artifact_core(continuity, rebuilt):
        raise InvalidDataError("continuity publication does not match its verified inputs")
    return rebuilt, beat_snapshots, capture_map


def _same_artifact_core(published: ContinuityArtifactV1, rebuilt: ContinuityArtifactV1) -> bool:
    left = published.model_copy(
        update={
            "snapshots": tuple(
                snapshot.model_copy(update={"asset_pins": ()})
                for snapshot in published.snapshots
            )
        }
    )
    return left == rebuilt


def continuity_artifact_digest(artifact: ContinuityArtifactV1) -> str:
    from nemu_graph.domain.continuity import encode_continuity_artifact

    return _digest(encode_continuity_artifact(artifact))


def _event_text(raw: bytes, plan: StoryPlan, event_id: int) -> str:
    anchor = plan.events[event_id - 1]
    try:
        text = raw[anchor.span.byte_start : anchor.span.byte_end].decode("utf-8").strip()
    except UnicodeDecodeError:
        raise InvalidDataError("story plan source is not UTF-8") from None
    if not text:
        raise InvalidDataError("page event has no excerpt")
    return text


def _text_kind(speaker: str) -> TextKind:
    if speaker == "SFX":
        return "sfx"
    if speaker == "Narrator":
        return "caption"
    return "dialogue"


def _declaration_indexes(
    document: ContinuityInputV1,
) -> tuple[
    dict[tuple[UUID, int], CharacterDeclaration],
    dict[tuple[UUID, int], UUID],
    dict[tuple[UUID, int], UUID],
    dict[tuple[UUID, int], str],
]:
    characters = {
        (record.catalog_ref.id, record.catalog_ref.version): record
        for record in document.characters
        if record.catalog_ref is not None
    }
    appearances = {
        (record.catalog_ref.id, record.catalog_ref.version): record.character_id
        for record in document.costumes
        if record.catalog_ref is not None
    }
    locations = {
        (record.catalog_ref.id, record.catalog_ref.version): record.id
        for record in document.locations
        if record.catalog_ref is not None
    }
    costume_labels = {
        (record.catalog_ref.id, record.catalog_ref.version): record.label
        for record in document.costumes
        if record.catalog_ref is not None
    }
    return characters, appearances, locations, costume_labels


def _subjects(
    snapshots: tuple[DirectionBeatSnapshotV1, ...],
    plan: StoryPlan,
    document: ContinuityInputV1,
    page_beat_ids: tuple[str, ...],
    page_events: set[int],
) -> tuple[DirectionSubjectV1, ...]:
    character_declarations = {record.id: record for record in document.characters}
    location_declarations = {record.id: record for record in document.locations}
    seen: dict[tuple[str, str], dict[str, object]] = {}
    for snapshot in sorted(snapshots, key=lambda item: page_beat_ids.index(item.beat_id)):
        confirmed_absent = {
            item.slot.character_id
            for item in snapshot.state.confirmed
            if item.slot.kind == "presence" and item.slot.presence == "absent"
        }
        if snapshot.location_id is not None and snapshot.location_name is not None:
            location = location_declarations.get(snapshot.location_id)
            location_key = ("location", str(snapshot.location_id))
            location_record = seen.setdefault(
                location_key,
                {
                    "kind": "location",
                    "subject_id": snapshot.location_id,
                    "name": snapshot.location_name,
                    "catalog_ref": (
                        location.catalog_ref if location is not None else snapshot.location_catalog_ref
                    ),
                    "traits": (),
                    "costume_id": None,
                    "costume_label": None,
                    "costume_catalog_ref": None,
                    "beat_ids": [],
                    "absent_beat_ids": [],
                    "origin": "continuity",
                },
            )
            location_beats = cast(list[str], location_record["beat_ids"])
            if snapshot.beat_id not in location_beats:
                location_beats.append(snapshot.beat_id)
        for subject in snapshot.scope_subjects:
            if subject.kind not in ("character", "location"):
                continue
            key = (subject.kind, str(subject.id))
            record = seen.setdefault(
                key,
                {
                    "kind": subject.kind,
                    "subject_id": subject.id,
                    "name": subject.name,
                    "catalog_ref": subject.catalog_ref,
                    "traits": subject.traits,
                    "costume_id": subject.costume_id,
                    "costume_label": subject.costume_label,
                    "costume_catalog_ref": subject.costume_catalog_ref,
                    "beat_ids": [],
                    "absent_beat_ids": [],
                    "origin": "continuity",
                },
            )
            beats = cast(list[str], record["beat_ids"])
            if snapshot.beat_id not in beats:
                beats.append(snapshot.beat_id)
            if subject.id in confirmed_absent:
                absent = cast(list[str], record["absent_beat_ids"])
                if snapshot.beat_id not in absent:
                    absent.append(snapshot.beat_id)
    ordered = sorted(seen.values(), key=lambda item: (str(item["kind"]), str(item["subject_id"])))
    subjects: list[DirectionSubjectV1] = []

    def add(record: Mapping[str, object]) -> None:
        subjects.append(
            DirectionSubjectV1(
                alias=len(subjects) + 1,
                kind=cast(Literal["character", "location"], record["kind"]),
                subject_id=cast(UUID | None, record["subject_id"]),
                name=cast(str, record["name"]),
                catalog_ref=cast(VersionRef | None, record["catalog_ref"]),
                traits=cast(tuple[object, ...], record["traits"]),  # type: ignore[arg-type]
                costume_id=cast(UUID | None, record["costume_id"]),
                costume_label=cast(str | None, record["costume_label"]),
                costume_catalog_ref=cast(VersionRef | None, record["costume_catalog_ref"]),
                beat_ids=cast(tuple[str, ...], record["beat_ids"]),
                absent_beat_ids=cast(tuple[str, ...], record["absent_beat_ids"]),
                origin=cast(Literal["continuity", "catalog", "literal"], record["origin"]),
            )
        )

    for record in ordered:
        # A confirmed absence across every page beat overrides a literal mention.
        if record["absent_beat_ids"] and set(
            cast(tuple[str, ...], record["absent_beat_ids"])
        ) >= set(cast(tuple[str, ...], record["beat_ids"])):
            continue
        add(record)

    existing_names = {subject.name for subject in subjects}
    for requirement in plan.visual_requirements:
        if requirement.kind not in ("character", "location"):
            continue
        if not (set(requirement.source_event_ids) & page_events):
            continue
        if requirement.label in existing_names:
            continue
        if requirement.origin == "catalog" and requirement.catalog_ref is not None:
            reference = _parse_ref(requirement.catalog_ref)
            if reference is None:
                continue
            if requirement.kind == "character":
                declaration = character_declarations.get(reference.id)
                if declaration is None or declaration.catalog_ref != reference:
                    continue
                if any(subject.subject_id == declaration.id for subject in subjects):
                    continue
                add(
                    {
                        "kind": "character",
                        "subject_id": declaration.id,
                        "name": declaration.name,
                        "catalog_ref": declaration.catalog_ref,
                        "traits": declaration.traits,
                        "costume_id": None,
                        "costume_label": None,
                        "costume_catalog_ref": None,
                        "beat_ids": _beats_for_events(plan, requirement.source_event_ids),
                        "absent_beat_ids": (),
                        "origin": "catalog",
                    }
                )
            else:
                location = location_declarations.get(reference.id)
                if location is None or location.catalog_ref != reference:
                    continue
                if any(subject.subject_id == location.id for subject in subjects):
                    continue
                add(
                    {
                        "kind": "location",
                        "subject_id": location.id,
                        "name": location.name,
                        "catalog_ref": location.catalog_ref,
                        "traits": (),
                        "costume_id": None,
                        "costume_label": None,
                        "costume_catalog_ref": None,
                        "beat_ids": _beats_for_events(plan, requirement.source_event_ids),
                        "absent_beat_ids": (),
                        "origin": "catalog",
                    }
                )
            existing_names.add(requirement.label)
            continue
        add(
            {
                "kind": requirement.kind,
                "subject_id": None,
                "name": requirement.label,
                "catalog_ref": None,
                "traits": (),
                "costume_id": None,
                "costume_label": None,
                "costume_catalog_ref": None,
                "beat_ids": _beats_for_events(plan, requirement.source_event_ids),
                "absent_beat_ids": (),
                "origin": "literal",
            }
        )
        existing_names.add(requirement.label)
    return tuple(subjects)


def _beats_for_events(plan: StoryPlan, event_ids: tuple[int, ...]) -> tuple[str, ...]:
    wanted = set(event_ids)
    return tuple(
        beat.beat_id for beat in plan.beats if wanted.intersection(beat.event_ids)
    )


def _parse_ref(value: str) -> VersionRef | None:
    identifier, separator, version = value.partition("@")
    if separator != "@":
        return None
    try:
        parsed = UUID(identifier)
        number = int(version)
    except (ValueError, AttributeError, TypeError):
        return None
    if str(parsed) != identifier or number < 1:
        return None
    return VersionRef(id=parsed, version=number)


def _exact_record[RecordT](
    records: tuple[RecordT, ...], reference: VersionRef
) -> RecordT | None:
    for record in records:
        if getattr(record, "id", None) == reference.id and getattr(record, "version", None) == (
            reference.version
        ):
            return record
    return None


def _subject_id_for(
    subject: EntrySubject,
    characters: Mapping[tuple[UUID, int], CharacterDeclaration],
    appearances: Mapping[tuple[UUID, int], UUID],
    locations: Mapping[tuple[UUID, int], UUID],
) -> UUID | None:
    reference = subject.ref
    if reference is None:
        return None
    key = (reference.id, reference.version)
    if subject.kind == "character":
        record = characters.get(key)
        return record.id if record is not None else reference.id
    if subject.kind == "appearance":
        return appearances.get(key)
    if subject.kind == "location":
        record_id = locations.get(key)
        return record_id if record_id is not None else reference.id
    return None


def _pin(
    subject: EntrySubject,
    subject_id: UUID | None,
    resolved: ResolvedDesign,
    revision: ProjectRevision,
) -> DirectionDesignPinV1:
    applicable = resolved.applicable
    if applicable is None:
        raise ValueError("design pin requires an approved design")
    assets = tuple(
        DirectionAssetPinV1(asset=item.asset, blob_id=item.blob_id, blob_sha256=item.sha256)
        for item in applicable.media
    )
    records = tuple(
        DirectionDesignRecordV1(field=record["field"], text=record["text"])
        for record in direction_records(revision.assets, applicable)
    )
    avoid = () if applicable.style_guide is None else applicable.style_guide.avoid
    kind = cast(DesignSlotKind, subject.kind)
    digest = design_pin_digest(
        kind=kind,
        subject_id=subject_id,
        entry=applicable.applicable_entry,
        approval=applicable.approval,
        variant=applicable.variant,
        assets=assets,
        records=records,
        avoid=avoid,
    )
    return DirectionDesignPinV1(
        kind=kind,
        subject_id=subject_id,
        entry=applicable.applicable_entry,
        approval=applicable.approval,
        variant=applicable.variant,
        assets=assets,
        records=records,
        avoid=avoid,
        sha256=digest,
    )


def _fallback_text(
    slot_kind: str,
    subject_id: UUID | None,
    reference: VersionRef | None,
    revision: ProjectRevision,
    document: ContinuityInputV1,
    raw: bytes,
    plan: StoryPlan,
    page_events: set[int],
) -> DirectionDesignTextV1 | None:
    bible: VisualBible = revision.assets.visual_bible
    if slot_kind == "project_style":
        style_briefs = sorted(
            (brief for brief in bible.briefs if brief.kind == "style"),
            key=lambda brief: (str(brief.id), brief.version),
        )
        if style_briefs:
            brief = style_briefs[-1]
            return DirectionDesignTextV1(
                kind="project_style",
                text=brief.description,
                origin="catalog",
                entry=VersionRef(id=brief.id, version=brief.version),
            )
    elif reference is not None:
        if slot_kind == "character":
            record = _exact_record(bible.characters, reference)
            if isinstance(record, Character):
                return DirectionDesignTextV1(
                    kind="character",
                    subject_id=subject_id,
                    text=record.description,
                    origin="catalog",
                    entry=reference,
                )
        if slot_kind == "appearance":
            appearance = _exact_record(bible.appearances, reference)
            if isinstance(appearance, AppearanceVariant):
                return DirectionDesignTextV1(
                    kind="appearance",
                    subject_id=subject_id,
                    text=appearance.description,
                    origin="catalog",
                    entry=reference,
                )
        if slot_kind == "location":
            location = _exact_record(bible.locations, reference)
            if isinstance(location, Location):
                return DirectionDesignTextV1(
                    kind="location",
                    subject_id=subject_id,
                    text=location.description,
                    origin="catalog",
                    entry=reference,
                )
    declaration = _declaration_text(slot_kind, subject_id, document, reference)
    if declaration is not None:
        return DirectionDesignTextV1(
            kind=cast(DesignSlotKind, slot_kind),
            subject_id=subject_id,
            text=declaration,
            origin="declaration",
        )
    source = _source_text(slot_kind, reference, plan, raw, page_events)
    if source is not None:
        return DirectionDesignTextV1(
            kind=cast(DesignSlotKind, slot_kind),
            subject_id=subject_id,
            text=source,
            origin="source",
        )
    return None


def _declaration_text(
    slot_kind: str,
    subject_id: UUID | None,
    document: ContinuityInputV1,
    reference: VersionRef | None,
) -> str | None:
    if slot_kind == "character" and subject_id is not None:
        for record in document.characters:
            if record.id != subject_id:
                continue
            traits = ", ".join(f"{trait.key}: {trait.value}" for trait in record.traits)
            return f"{record.name} ({traits})" if traits else record.name
    if slot_kind == "appearance" and subject_id is not None:
        for record in document.characters:
            if record.id != subject_id:
                continue
            for costume in document.costumes:
                if (
                    costume.character_id == record.id
                    and reference is not None
                    and costume.catalog_ref == reference
                ):
                    return f"{record.name} wearing {costume.label}"
    if slot_kind == "location" and subject_id is not None:
        for location in document.locations:
            if location.id == subject_id:
                return location.name
    return None


def _source_text(
    slot_kind: str,
    reference: VersionRef | None,
    plan: StoryPlan,
    raw: bytes,
    page_events: set[int],
) -> str | None:
    label = None
    for requirement in plan.visual_requirements:
        if requirement.kind == slot_kind and (
            reference is None
            or requirement.catalog_ref is None
            or _parse_ref(requirement.catalog_ref) == reference
        ):
            if set(requirement.source_event_ids) & page_events:
                label = requirement.label
                break
    if label is None:
        return None
    for event_id in sorted(page_events):
        text = _event_text(raw, plan, event_id)
        if label in text:
            return text
    return label


def _segment_events(
    plan: StoryPlan,
    beat: DirectionBeatV1,
    snapshot: DirectionBeatSnapshotV1,
) -> set[int]:
    """Source events belonging to one depicted segment only."""

    for scene in plan.scenes:
        if scene.scene_id == snapshot.scene_id:
            return {
                event_id
                for event_id in beat.event_ids
                if scene.event_start <= event_id <= snapshot.event_id
            }
    return {snapshot.event_id}


def _absent_characters(snapshot: DirectionBeatSnapshotV1) -> set[UUID]:
    return {
        item.slot.character_id
        for item in snapshot.state.confirmed
        if item.slot.kind == "presence"
        and item.slot.presence == "absent"
        and item.slot.character_id is not None
    }


def _segment_subject_keys(
    snapshot: DirectionBeatSnapshotV1,
    subjects: tuple[DirectionSubjectV1, ...],
) -> tuple[str, ...]:
    absent = _absent_characters(snapshot)
    keys: list[str] = []
    for subject in subjects:
        if subject.kind != "character":
            continue
        if subject.subject_id is not None:
            if subject.subject_id in absent:
                continue
            if any(
                item.kind == "character" and item.id == subject.subject_id
                for item in snapshot.scope_subjects
            ):
                keys.append(str(subject.subject_id))
        elif snapshot.beat_id in subject.beat_ids and (
            snapshot.beat_id not in subject.absent_beat_ids
        ):
            keys.append(f"literal:{subject.alias}")
    return tuple(keys)


def _design_evidence(
    snapshots: tuple[DirectionBeatSnapshotV1, ...],
    subjects: tuple[DirectionSubjectV1, ...],
    revision: ProjectRevision,
    document: ContinuityInputV1,
    raw: bytes,
    plan: StoryPlan,
    beats: tuple[DirectionBeatV1, ...],
) -> tuple[
    tuple[DirectionDesignPinV1, ...],
    tuple[DirectionDesignTextV1, ...],
    tuple[tuple[str, ...], ...],
    tuple[tuple[str, ...], ...],
]:
    """Resolve approved designs and textual fallbacks per depicted segment."""

    characters, appearances, locations, _ = _declaration_indexes(document)
    beat_by_id = {beat.beat_id: beat for beat in beats}
    segment_keys = tuple(
        _segment_subject_keys(snapshot, subjects) for snapshot in snapshots
    )
    segment_events = tuple(
        _segment_events(plan, beat_by_id[snapshot.beat_id], snapshot)
        for snapshot in snapshots
    )
    pins: dict[tuple[str, str, str, int], DirectionDesignPinV1] = {}
    texts: dict[tuple[str, str, str, str], DirectionDesignTextV1] = {}
    segment_pins: list[list[str]] = [[] for _ in snapshots]
    segment_texts: list[list[str]] = [[] for _ in snapshots]
    segment_pin_subjects: list[set[tuple[str, str]]] = [set() for _ in snapshots]
    segment_text_subjects: list[set[tuple[str, str]]] = [set() for _ in snapshots]

    def add_pin(index: int, pin: DirectionDesignPinV1) -> None:
        pins.setdefault(
            (
                pin.kind,
                "" if pin.subject_id is None else str(pin.subject_id),
                str(pin.entry.id),
                pin.entry.version,
            ),
            pin,
        )
        if pin.sha256 not in segment_pins[index]:
            segment_pins[index].append(pin.sha256)
        segment_pin_subjects[index].add(
            (pin.kind, "" if pin.subject_id is None else str(pin.subject_id))
        )

    def add_text(index: int, text: DirectionDesignTextV1) -> None:
        digest = design_text_digest(text)
        texts.setdefault((text.kind, "" if text.subject_id is None else str(text.subject_id),
                          text.origin, text.text), text)
        if digest not in segment_texts[index]:
            segment_texts[index].append(digest)
        segment_text_subjects[index].add(
            (text.kind, "" if text.subject_id is None else str(text.subject_id))
        )

    for index, snapshot in enumerate(snapshots):
        for chain in direction_subject_chains(snapshot):
            if chain[0].kind == "prop":
                continue
            for subject in chain:
                subject_id = _subject_id_for(subject, characters, appearances, locations)
                resolved = resolve_design(revision.assets, subject)
                if resolved.applicable is not None:
                    add_pin(index, _pin(subject, subject_id, resolved, revision))
                    continue
                text = _fallback_text(
                    subject.kind,
                    subject_id,
                    subject.ref,
                    revision,
                    document,
                    raw,
                    plan,
                    segment_events[index],
                )
                if text is not None:
                    add_text(index, text)

    for index, keys in enumerate(segment_keys):
        for candidate in subjects:
            if candidate.kind not in ("character", "location"):
                continue
            key = _subject_key(candidate)
            if key not in keys:
                continue
            identity = (
                candidate.kind,
                "" if candidate.subject_id is None else str(candidate.subject_id),
            )
            if identity in segment_pin_subjects[index] or identity in segment_text_subjects[index]:
                continue
            text = _fallback_text(
                candidate.kind,
                candidate.subject_id,
                candidate.catalog_ref,
                revision,
                document,
                raw,
                plan,
                segment_events[index],
            )
            if text is not None:
                add_text(index, text)

    for index in range(len(snapshots)):
        if ("project_style", "") in segment_pin_subjects[index] or (
            "project_style",
            "",
        ) in segment_text_subjects[index]:
            continue
        text = _fallback_text(
            "project_style", None, None, revision, document, raw, plan, segment_events[index]
        )
        if text is not None:
            add_text(index, text)

    return (
        tuple(pins[key] for key in sorted(pins)),
        tuple(texts[key] for key in sorted(texts)),
        tuple(tuple(item) for item in segment_pins),
        tuple(tuple(item) for item in segment_texts),
    )


def _build_segments(
    snapshots: tuple[DirectionBeatSnapshotV1, ...],
    subjects: tuple[DirectionSubjectV1, ...],
    pin_digests: tuple[tuple[str, ...], ...],
    text_digests: tuple[tuple[str, ...], ...],
) -> tuple[DirectionSegmentV1, ...]:
    segments: list[DirectionSegmentV1] = []
    for index, snapshot in enumerate(snapshots):
        absent = _absent_characters(snapshot)
        subject_ids = tuple(
            sorted(
                {
                    item.id
                    for item in snapshot.scope_subjects
                    if item.kind == "character" and item.id not in absent
                },
                key=str,
            )
        )
        segments.append(
            DirectionSegmentV1(
                alias=index + 1,
                beat_id=snapshot.beat_id,
                scene_id=snapshot.scene_id,
                capture_event_id=snapshot.event_id,
                subject_ids=subject_ids,
                subject_keys=_segment_subject_keys(snapshot, subjects),
                location_id=snapshot.location_id,
                location_name=snapshot.location_name,
                design_pin_sha256=(
                    tuple(sorted(pin_digests[index])) if index < len(pin_digests) else ()
                ),
                design_text_sha256=(
                    tuple(sorted(text_digests[index])) if index < len(text_digests) else ()
                ),
            )
        )
    return tuple(segments)


def _synthesize_segments(seed: DirectionPageSeedV1) -> tuple[DirectionSegmentV1, ...]:
    """Derive exact segment evidence from a canonical v1 seed."""

    if seed.segments:
        return seed.segments
    if not seed.continuity:
        raise InvalidDataError("direction seed lacks segment evidence")
    segments = _build_segments(seed.continuity, seed.subjects, (), ())
    pin_counts: dict[tuple[str, UUID | None], int] = {}
    for pin in seed.design_pins:
        key = (pin.kind, pin.subject_id)
        pin_counts[key] = pin_counts.get(key, 0) + 1
    text_counts: dict[tuple[str, UUID | None], int] = {}
    for text in seed.design_text:
        key = (text.kind, text.subject_id)
        text_counts[key] = text_counts.get(key, 0) + 1
    enriched: list[DirectionSegmentV1] = []
    for segment in segments:
        ids = set(segment.subject_ids)
        pins = sorted(
            pin.sha256
            for pin in seed.design_pins
            if pin.kind == "project_style"
            or (pin.subject_id in ids and pin_counts[(pin.kind, pin.subject_id)] == 1)
        )
        texts = sorted(
            design_text_digest(text)
            for text in seed.design_text
            if text.kind == "project_style"
            or (text.subject_id in ids and text_counts[(text.kind, text.subject_id)] == 1)
        )
        enriched.append(
            segment.model_copy(
                update={
                    "design_pin_sha256": tuple(pins),
                    "design_text_sha256": tuple(texts),
                }
            )
        )
    return tuple(enriched)


def _page_snapshots(
    snapshots: tuple[DirectionBeatSnapshotV1, ...],
    page_beat_ids: tuple[str, ...],
) -> tuple[DirectionBeatSnapshotV1, ...]:
    selected = [snapshot for snapshot in snapshots if snapshot.beat_id in page_beat_ids]
    order = {beat_id: index for index, beat_id in enumerate(page_beat_ids)}
    selected.sort(key=lambda item: (order[item.beat_id], item.event_id))
    if {snapshot.beat_id for snapshot in selected} != set(page_beat_ids):
        raise InvalidDataError("beat continuity capture is incomplete")
    return tuple(selected)


def _build_seed(
    *,
    plan: StoryPlan,
    plan_id: str,
    raw: bytes,
    continuity_id: str,
    base_revision: ProjectRevision,
    visual_revision: ProjectRevision,
    document: ContinuityInputV1,
    beat_snapshots: tuple[DirectionBeatSnapshotV1, ...],
    page_index: int,
) -> DirectionPageSeedV1:
    page = plan.pages[page_index - 1]
    beat_by_id = {beat.beat_id: beat for beat in plan.beats}
    page_beat_ids = tuple(page.beat_ids)
    page_events = {
        event_id
        for beat_id in page_beat_ids
        for event_id in beat_by_id[beat_id].event_ids
    }
    beats = tuple(
        DirectionBeatV1(
            alias=index,
            beat_id=beat_id,
            scene_id=_scene_for(plan, event_id=beat_by_id[beat_id].event_ids[0]),
            scene_ids=_scene_ids_for(plan, beat_by_id[beat_id].event_ids),
            event_ids=beat_by_id[beat_id].event_ids,
            excerpt=_beat_excerpt(beat_by_id[beat_id].event_ids, raw, plan),
        )
        for index, beat_id in enumerate(page_beat_ids, start=1)
    )
    excerpts = tuple(
        DirectionExcerptV1(
            event_id=event_id,
            text=_event_text(raw, plan, event_id),
            sha256=_digest(_event_text(raw, plan, event_id).encode("utf-8")),
        )
        for event_id in sorted(page_events)
    )
    ledger = tuple(
        DirectionTextSourceV1(
            alias=index,
            event_id=line.event_id,
            kind=_text_kind(line.speaker),
            speaker=line.speaker,
            payload=line.payload,
            sha256=line.sha256,
        )
        for index, line in enumerate(
            (
                line
                for line in sorted(plan.dialogue, key=lambda item: item.event_id)
                if line.event_id in page_events
            ),
            start=1,
        )
    )
    continuity = _page_snapshots(beat_snapshots, page_beat_ids)
    subjects = _subjects(
        continuity,
        plan,
        document,
        page_beat_ids,
        page_events,
    )
    pins, design_text, segment_pin_digests, segment_text_digests = _design_evidence(
        continuity,
        subjects,
        visual_revision,
        document,
        raw,
        plan,
        beats,
    )
    segments = _build_segments(
        continuity, subjects, segment_pin_digests, segment_text_digests
    )
    seed = DirectionPageSeedV1(
        schema_version=PANEL_DIRECTION_SEED_SCHEMA_VERSION,
        project_id=plan.project_id,
        chapter_id=plan.chapter_id,
        base_revision_id=plan.base_revision_id,
        visual_revision_id=visual_revision.manifest.revision_id,
        story_plan_id=plan_id,
        continuity_id=continuity_id,
        page_number=page.page_number,
        page_count=len(plan.pages),
        page_turn=page.page_number > 1,
        reveal_event_ids=page.reveal_event_ids,
        beats=beats,
        excerpts=excerpts,
        text_ledger=ledger,
        subjects=subjects,
        continuity=continuity,
        segments=segments,
        design_pins=pins,
        design_text=design_text,
    )
    encoded = encode_direction_seed(seed)
    if len(encoded) > MAX_SEED_BYTES:
        raise InvalidDataError("direction seed exceeds its limit")
    return seed


def _scene_for(plan: StoryPlan, *, event_id: int) -> str:
    for scene in plan.scenes:
        if scene.event_start <= event_id <= scene.event_end:
            return scene.scene_id
    raise InvalidDataError("story plan event has no scene")


def _scene_ids_for(plan: StoryPlan, event_ids: tuple[int, ...]) -> tuple[str, ...]:
    found: list[str] = []
    for scene in plan.scenes:
        if any(scene.event_start <= event_id <= scene.event_end for event_id in event_ids):
            found.append(scene.scene_id)
    return tuple(found)


def _beat_excerpt(event_ids: tuple[int, ...], raw: bytes, plan: StoryPlan) -> str:
    text = "\n".join(_event_text(raw, plan, event_id) for event_id in event_ids)
    if len(text) > 2048:
        raise InvalidDataError("page beat excerpt exceeds its limit")
    return text


def build_direction_seed(
    story_plan: StoryPlan,
    story_plan_id: str,
    plan_source: bytes,
    continuity: ContinuityArtifactV1,
    continuity_id: str,
    continuity_input: ContinuityInputV1,
    continuity_input_bytes: bytes,
    base_revision: ProjectRevision,
    visual_revision: ProjectRevision,
    verify_ancestry: Callable[[UUID, UUID], bool],
) -> DirectionSeedBundle:
    """Verify every input once and build one immutable seed per plan page."""

    if story_plan_digest(encode_story_plan(story_plan)) != story_plan_id:
        raise InvalidDataError("story plan digest does not match")
    try:
        verify_plan_against_source(story_plan, plan_source)
        verify_plan_against_projection(story_plan, base_revision, plan_source)
    except ValueError:
        raise InvalidDataError("story plan does not match its verified source") from None
    _chapter_in(base_revision, story_plan.chapter_id)
    _chapter_in(visual_revision, story_plan.chapter_id)
    if visual_revision.project.id != story_plan.project_id:
        raise InvalidDataError("visual revision belongs to another project")
    if visual_revision.manifest.revision_id != base_revision.manifest.revision_id and not (
        verify_ancestry(base_revision.manifest.revision_id, visual_revision.manifest.revision_id)
    ):
        raise InvalidDataError("visual revision is not an approval-only descendant")

    _, beat_snapshots, _ = _verify_continuity(
        story_plan,
        story_plan_id,
        continuity,
        continuity_id,
        continuity_input,
        continuity_input_bytes,
        base_revision,
    )
    pages = tuple(
        _build_seed(
            plan=story_plan,
            plan_id=story_plan_id,
            raw=plan_source,
            continuity_id=continuity_id,
            base_revision=base_revision,
            visual_revision=visual_revision,
            document=continuity_input,
            beat_snapshots=beat_snapshots,
            page_index=index,
        )
        for index in range(1, len(story_plan.pages) + 1)
    )
    _LOGGER.debug(
        "direction context bound",
        extra={
            "event": "direction_context_bound",
            "stage": "direction",
            "status": "bound",
            "scope": "chapter",
            "page_count": len(pages),
        },
    )
    return DirectionSeedBundle(pages=pages)


def direction_payload(
    seed: DirectionPageSeedV1,
    *,
    redirect_note: str | None = None,
    prior_page: DirectionPageDecisionV1 | None = None,
) -> dict[str, object]:
    """Build the bounded alias-only projection sent to the creative model."""

    if redirect_note is not None and (not redirect_note.strip() or len(redirect_note) > 512):
        raise InvalidDataError("direction redirect note is invalid")
    segments = _synthesize_segments(seed)
    beat_alias = {beat.beat_id: beat.alias for beat in seed.beats}
    subject_alias = {_subject_key(subject): subject.alias for subject in seed.subjects}
    subject_by_id = {
        subject.subject_id: subject.alias
        for subject in seed.subjects
        if subject.subject_id is not None
    }
    scene_alias: dict[str, int] = {}
    for segment in segments:
        scene_alias.setdefault(segment.scene_id, len(scene_alias) + 1)
    pin_segments: dict[str, list[int]] = {}
    text_segments: dict[str, list[int]] = {}
    for segment in segments:
        for digest in segment.design_pin_sha256:
            pin_segments.setdefault(digest, []).append(segment.alias)
        for digest in segment.design_text_sha256:
            text_segments.setdefault(digest, []).append(segment.alias)
    payload: dict[str, object] = {
        "page": {
            "n": seed.page_number,
            "c": seed.page_count,
            "t": seed.page_turn,
            "r": list(seed.reveal_event_ids),
        },
        "beats": [
            {
                "a": beat.alias,
                "e": list(beat.event_ids),
                "x": beat.excerpt,
            }
            for beat in seed.beats
        ],
        "subjects": [
            {
                "a": subject.alias,
                "k": subject.kind,
                "n": subject.name,
                **({"c": subject.costume_label} if subject.costume_label else {}),
            }
            for subject in seed.subjects
        ],
        "text": [
            {
                "a": line.alias,
                "e": line.event_id,
                "k": line.kind,
                "p": line.payload,
            }
            for line in seed.text_ledger
        ],
        "segments": [
            {
                "a": segment.alias,
                "b": beat_alias[segment.beat_id],
                "c": scene_alias[segment.scene_id],
                "u": [
                    subject_alias[key]
                    for key in segment.subject_keys
                    if key in subject_alias
                ],
            }
            for segment in segments
        ],
        "design": {
            "approved": [
                {
                    "k": pin.kind,
                    "i": (
                        None
                        if pin.subject_id is None
                        else subject_by_id.get(pin.subject_id)
                    ),
                    "q": [[record.field, record.text] for record in pin.records],
                    **({"v": list(pin.avoid)} if pin.avoid else {}),
                    **({"s": pin_segments[pin.sha256]} if pin.sha256 in pin_segments else {}),
                }
                for pin in seed.design_pins
            ],
            "text": [
                {
                    "k": text.kind,
                    "i": (
                        None
                        if text.subject_id is None
                        else subject_by_id.get(text.subject_id)
                    ),
                    "x": text.text,
                    **({"s": text_segments[design_text_digest(text)]}
                       if design_text_digest(text) in text_segments else {}),
                }
                for text in seed.design_text
            ],
        },
        "redirect": {
            "n": redirect_note,
            "p": (
                None
                if prior_page is None
                else [
                    {
                        "b": list(panel.beat_aliases),
                        "s": panel.segment,
                        "r": panel.role,
                        "f": panel.shot_scale,
                        "a": panel.camera_angle,
                        "p": panel.pacing,
                        "t": panel.incoming_transition,
                        "i": panel.axis,
                        "o": panel.turn_out,
                        "v": panel.reveal,
                    }
                    for panel in prior_page.panels
                ]
            ),
        },
    }
    return payload


def _subject_key(subject: DirectionSubjectV1) -> str:
    if subject.subject_id is not None:
        return str(subject.subject_id)
    return f"literal:{subject.alias}"


def _shed_optional_direction_guidance(payload: dict[str, object]) -> bool:
    """Drop optional excerpts, then non-approved guidance, in stable order."""

    beats = payload.get("beats")
    if isinstance(beats, list):
        for beat in reversed(beats):
            if isinstance(beat, dict) and "x" in beat:
                beat.pop("x")
                return True
    design = payload.get("design")
    if isinstance(design, dict):
        texts = design.get("text")
        if isinstance(texts, list) and texts:
            texts.pop()
            return True
    return False


def build_direction_stage_input(
    seed: DirectionPageSeedV1,
    policy: GenerationPolicy,
    *,
    redirect_note: str | None = None,
    prior_page: DirectionPageDecisionV1 | None = None,
) -> StageInput:
    """Render one bounded creative unit; reject oversize input before dispatch."""

    ceiling = policy.input_token_ceiling - REPAIR_HINT_ALLOWANCE
    if ceiling <= 0:
        raise GenerationInputError("stage input exceeds the configured token budget")
    payload = direction_payload(seed, redirect_note=redirect_note, prior_page=prior_page)
    candidate = copy.deepcopy(payload)
    while True:
        try:
            return build_stage_input(PANEL_DIRECTION_SPEC, candidate, input_ceiling=ceiling)
        except GenerationInputError:
            if _shed_optional_direction_guidance(candidate):
                continue
            raise


def materialize_direction_page(
    seed: DirectionPageSeedV1,
    decision: DirectionPageDecisionV1,
) -> PageDirectionV1:
    """Attach verified evidence and exact text to one normalized decision."""

    payload = direction_payload(seed)
    validate_direction_decision(
        decision,
        StageInput(
            payload=payload,
            messages=(),
            digest="",
            estimated_input_tokens=0,
        ),
    )
    if decision.page_number != seed.page_number:
        raise InvalidDataError("direction decision names another page")
    subject_by_alias = {subject.alias: subject for subject in seed.subjects}
    text_by_alias = {line.alias: line for line in seed.text_ledger}
    segments = _synthesize_segments(seed)
    panels: list[PanelDirectionV1] = []
    for rtl_index, panel in enumerate(decision.panels, start=1):
        regions = tuple(
            RegionV1(ordinal=index, kind=region.kind, preference=region.preference)
            for index, region in enumerate(panel.regions, start=1)
        )
        blocking = tuple(
            BlockingEntryV1(
                subject_key=_subject_key(subject_by_alias[item.subject_alias]),
                subject_label=subject_by_alias[item.subject_alias].name,
                lane=item.lane,
                depth=item.depth,
            )
            for item in panel.blocking
        )
        eyelines = tuple(
            EyelineEntryV1(
                subject_key=_subject_key(subject_by_alias[item.subject_alias]),
                subject_label=subject_by_alias[item.subject_alias].name,
                look=item.look,
                target_subject_key=(
                    None
                    if item.target_alias is None
                    else _subject_key(subject_by_alias[item.target_alias])
                ),
                target_subject_label=(
                    None
                    if item.target_alias is None
                    else subject_by_alias[item.target_alias].name
                ),
            )
            for item in panel.eyelines
        )
        allocations = tuple(
            TextAllocationV1(
                event_id=text_by_alias[item.text_alias].event_id,
                kind=text_by_alias[item.text_alias].kind,
                text=text_by_alias[item.text_alias].payload,
                sha256=text_by_alias[item.text_alias].sha256,
                region_ordinal=item.region,
            )
            for item in panel.texts
        )
        panels.append(
            PanelDirectionV1(
                id=panel_slot_id(
                    seed.chapter_id,
                    seed.story_plan_id,
                    seed.page_number,
                    rtl_index,
                ),
                beat_ids=tuple(
                    seed.beats[item - 1].beat_id for item in panel.beat_aliases
                ),
                role=panel.role,
                shot_scale=panel.shot_scale,
                camera_angle=panel.camera_angle,
                blocking=blocking,
                eyelines=eyelines,
                action_focus=panel.action_focus,
                emotional_intent=panel.emotional_intent,
                emphasis=panel.emphasis,
                pacing=panel.pacing,
                incoming_transition=panel.incoming_transition,
                axis=panel.axis,
                turn_out=panel.turn_out,
                reveal=panel.reveal,
                text_allocations=allocations,
                regions=regions,
                segment=panel.segment,
            )
        )
    page = PageDirectionV1(
        schema_version=PANEL_DIRECTION_PAGE_SCHEMA_VERSION,
        project_id=seed.project_id,
        chapter_id=seed.chapter_id,
        base_revision_id=seed.base_revision_id,
        visual_revision_id=seed.visual_revision_id,
        story_plan_id=seed.story_plan_id,
        continuity_id=seed.continuity_id,
        page_number=seed.page_number,
        page_count=seed.page_count,
        page_turn=seed.page_turn,
        reveal_event_ids=seed.reveal_event_ids,
        beats=seed.beats,
        panels=tuple(panels),
        continuity=seed.continuity,
        segments=segments,
        design_pins=seed.design_pins,
        design_text=seed.design_text,
    )
    encode_page_direction(page)
    return page


def creative_decision(
    page: PageDirectionV1,
    seed: DirectionPageSeedV1,
) -> DirectionPageDecisionV1:
    """Strip verified evidence to the alias-only body shown for redirection."""

    beat_alias = {beat.beat_id: beat.alias for beat in seed.beats}
    subject_alias = {_subject_key(subject): subject.alias for subject in seed.subjects}
    text_alias = {line.event_id: line.alias for line in seed.text_ledger}
    segments = _synthesize_segments(seed)
    panels: list[dict[str, object]] = []
    for panel in page.panels:
        segment = panel.segment
        if segment is None:
            segment = next(
                (
                    item.alias
                    for item in segments
                    if item.beat_id in set(panel.beat_ids)
                ),
                None,
            )
        if segment is None:
            raise InvalidDataError("panel direction lacks segment evidence")
        panels.append(
            {
                "role": panel.role,
                "beat_aliases": [beat_alias[beat_id] for beat_id in panel.beat_ids],
                "segment": segment,
                "shot_scale": panel.shot_scale,
                "camera_angle": panel.camera_angle,
                "blocking": [
                    {
                        "subject_alias": subject_alias[entry.subject_key],
                        "lane": entry.lane,
                        "depth": entry.depth,
                    }
                    for entry in panel.blocking
                ],
                "eyelines": [
                    {
                        "subject_alias": subject_alias[entry.subject_key],
                        "look": entry.look,
                        "target_alias": (
                            None
                            if entry.target_subject_key is None
                            else subject_alias[entry.target_subject_key]
                        ),
                    }
                    for entry in panel.eyelines
                ],
                "action_focus": panel.action_focus,
                "emotional_intent": panel.emotional_intent,
                "emphasis": panel.emphasis,
                "pacing": panel.pacing,
                "incoming_transition": panel.incoming_transition,
                "axis": panel.axis,
                "turn_out": panel.turn_out,
                "reveal": panel.reveal,
                "texts": [
                    {
                        "text_alias": text_alias[allocation.event_id],
                        "region": allocation.region_ordinal,
                    }
                    for allocation in panel.text_allocations
                ],
                "regions": [
                    {"kind": region.kind, "preference": region.preference}
                    for region in panel.regions
                ],
            }
        )
    return DirectionPageDecisionV1(
        page_number=page.page_number,
        panels=tuple(DirectionPanelDecisionV1.model_validate(item) for item in panels),
    )


def decode_seed_input(data: bytes) -> ContinuityInputV1:
    try:
        return decode_continuity_input(data)
    except ValueError:
        raise InvalidDataError("continuity input is invalid") from None


def seed_digest(seed: DirectionPageSeedV1) -> str:
    return direction_seed_digest(encode_direction_seed(seed))


__all__ = [
    "DirectionSeedBundle",
    "SLOT_ORDER",
    "build_direction_seed",
    "build_direction_stage_input",
    "continuity_artifact_digest",
    "creative_decision",
    "decode_seed_input",
    "direction_payload",
    "materialize_direction_page",
    "seed_digest",
]
