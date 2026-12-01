"""Pure projection of verified visual artifacts into one renderer request.

The transport resolves exact sources; this module only normalizes already
verified values, screens source lettering and builds deterministic prompts.
"""

from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import Sequence

from nemu_graph.domain.concepts import ApplicableConceptV1, ConceptReferenceV1
from nemu_graph.domain.panel_direction import (
    DirectionBeatSnapshotV1,
    DirectionPageSeedV1,
    PageDirectionV1,
    PanelDirectionV1,
)
from nemu_graph.domain.render_drafts import MAX_PROMPT_BYTES, RenderReferenceV1
from nemu_graph.domain.values import VersionRef
from nemu_graph.domain.visual_bible import ConceptBrief
from nemu_graph.errors import InvalidDataError, StorageError

__all__ = [
    "CONCEPT_PROJECTION_VERSION",
    "selected_capture",
    "FIXED_CONCEPT_NEGATIVE",
    "PANEL_ASSEMBLER_VERSION",
    "assert_prompt_is_clean",
    "concept_prompt_parts",
    "continuity_fragments",
    "lettering_payloads",
    "screen_fragments",
]

PANEL_ASSEMBLER_VERSION = 2
CONCEPT_PROJECTION_VERSION = 1
FIXED_CONCEPT_NEGATIVE = (
    "text, lettering, speech bubble, caption box, sound effect lettering, "
    "watermark, signature, logo"
)


def _normalize(value: str) -> str:
    return unicodedata.normalize("NFC", value).strip()


def lettering_payloads(seed: DirectionPageSeedV1) -> tuple[str, ...]:
    """Verbatim, nonblank source lettering that must never reach a prompt."""

    seen: set[str] = set()
    payloads: list[str] = []
    for entry in seed.text_ledger:
        payload = _normalize(entry.payload)
        if not payload or payload in seen:
            continue
        seen.add(payload)
        payloads.append(payload)
    return tuple(payloads)


def screen_fragments(
    fragments: Sequence[str],
    payloads: Sequence[str],
) -> tuple[str, ...]:
    """Drop any fragment that repeats a complete source lettering payload."""

    normalized = tuple(_normalize(payload) for payload in payloads if _normalize(payload))
    kept: list[str] = []
    for fragment in fragments:
        text = _normalize(fragment)
        if not text:
            continue
        if any(payload in text for payload in normalized):
            continue
        kept.append(text)
    return tuple(kept)


def assert_prompt_is_clean(prompt: str, payloads: Sequence[str]) -> None:
    normalized = _normalize(prompt)
    for payload in payloads:
        candidate = _normalize(payload)
        if candidate and candidate in normalized:
            raise InvalidDataError("render prompt repeats source lettering")


def concept_prompt_parts(brief: ConceptBrief, sheet: str) -> tuple[str, ...]:
    """Project one validated brief and sheet without scene or dialogue text."""

    design = brief.design
    if design is None:
        if sheet != "general":
            raise InvalidDataError("legacy brief only supports the general sheet")
        return (brief.title, brief.description, *brief.constraints)
    if sheet == "general" or sheet not in design.sheet_kinds:
        raise InvalidDataError("render sheet does not match the concept brief")
    parts: list[str] = [f"{sheet.replace('_', ' ')} sheet", brief.title, brief.description]
    parts.extend(brief.constraints)
    for group in (design.facts, design.proposals):
        parts.extend(item.text for item in group)
    parts.extend(item.text for item in design.uncertainties)
    return tuple(part for part in parts if part.strip())


def approved_reference_pins(
    references: Sequence[ConceptReferenceV1],
    approvals: dict[tuple[str, int], VersionRef],
) -> tuple[RenderReferenceV1, ...]:
    items: list[RenderReferenceV1] = []
    for reference in references:
        if reference.role != "approved_design":
            continue
        assert reference.entry is not None and reference.approval is not None
        variant = approvals.get((str(reference.approval.id), reference.approval.version))
        if variant is None:
            raise InvalidDataError("concept approval has no variant")
        items.append(
            RenderReferenceV1(
                asset=reference.asset,
                blob_id=reference.blob_id,
                sha256=reference.sha256,
                entry=reference.entry,
                approval=reference.approval,
                variant=variant,
            )
        )
    return _ordered(items)


def applicable_reference_pins(
    references: Sequence[ApplicableConceptV1],
    media: Sequence[tuple[VersionRef, object, str]] = (),
) -> tuple[RenderReferenceV1, ...]:
    """Project planned approved-design pins recorded in the concept seed."""

    del media
    items: list[RenderReferenceV1] = []
    for applicable in references:
        for pin in applicable.media:
            items.append(
                RenderReferenceV1(
                    asset=pin.asset,
                    blob_id=pin.blob_id,
                    sha256=pin.sha256,
                    entry=applicable.applicable_entry,
                    approval=applicable.approval,
                    variant=applicable.variant,
                )
            )
    return _ordered(items)


def _ordered(items: Sequence[RenderReferenceV1]) -> tuple[RenderReferenceV1, ...]:
    unique: dict[tuple[str, object, int], RenderReferenceV1] = {}
    for item in items:
        unique[(item.role, item.asset.id, item.asset.version)] = item
    return tuple(
        unique[key] for key in sorted(unique, key=lambda key: (key[0], str(key[1]), key[2]))
    )


def prompt_digest(positive: str, negative: str) -> str:
    data = f"{positive}\x00{negative}".encode()
    return hashlib.sha256(data).hexdigest()


def bounded_prompt(positive: str, negative: str) -> None:
    total = len(positive.encode("utf-8")) + len(negative.encode("utf-8"))
    if total > MAX_PROMPT_BYTES:
        raise InvalidDataError("render prompt exceeds its bound")


def provenance_reference_digest(references: Sequence[RenderReferenceV1]) -> str:
    text = "\n".join(f"{item.asset.id}@{item.asset.version}:{item.sha256}" for item in references)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def continuity_fragments(
    snapshot: DirectionBeatSnapshotV1,
) -> tuple[str, ...]:
    """Project only confirmed, in-scope facts from one captured beat.

    Absent, disputed, missing and inferred state is intentionally omitted.
    """

    confirmed = {item.slot.identity(): item for item in snapshot.state.confirmed}
    present = {
        item.slot.character_id
        for item in snapshot.state.confirmed
        if item.slot.kind == "presence" and item.slot.presence == "present"
    }
    fragments: list[str] = []
    if snapshot.location_id is not None and snapshot.location_name:
        fragments.append(f"Location: {snapshot.location_name}")
    characters = sorted(
        (
            subject
            for subject in snapshot.scope_subjects
            if subject.kind == "character" and subject.id in present
        ),
        key=lambda subject: str(subject.id),
    )
    for subject in characters:
        detail = [f"Character: {subject.name}"]
        if subject.traits:
            detail.extend(f"{trait.key}={trait.value}" for trait in subject.traits)
        if subject.costume_label:
            detail.append(f"costume {subject.costume_label}")
        fragments.append(", ".join(detail))
    props = sorted(
        (subject for subject in snapshot.scope_subjects if subject.kind == "prop"),
        key=lambda subject: str(subject.id),
    )
    for subject in props:
        entry = confirmed.get(("prop_custody", str(subject.id)))
        if entry is None:
            continue
        slot = entry.slot
        if slot.availability == "held" and slot.holder_id in present:
            fragments.append(f"Prop: {subject.name} held by a present character")
        elif slot.availability == "at_location" and slot.location_id == snapshot.location_id:
            fragments.append(f"Prop: {subject.name} at the location")
    for item in sorted(
        (
            item
            for item in snapshot.state.confirmed
            if item.slot.kind == "environment" and item.slot.location_id == snapshot.location_id
        ),
        key=lambda value: str(value.slot.env_key),
    ):
        fragments.append(f"Environment: {item.slot.env_key}={item.slot.env_value}")
    spatial: list[tuple[tuple[str, ...], str]] = []
    for item in snapshot.state.confirmed:
        slot = item.slot
        if slot.kind == "relative_position":
            spatial.append(
                (
                    ("relative_position", str(slot.subject_id), str(slot.reference_id)),
                    f"Position: subject {slot.relation} reference",
                )
            )
        elif slot.kind == "facing" and slot.character_id in present:
            spatial.append(
                (
                    ("facing", str(slot.character_id)),
                    f"Facing: {slot.facing}",
                )
            )
    fragments.extend(payload for _, payload in sorted(spatial, key=lambda entry: entry[0]))
    return tuple(fragments)


def selected_capture(
    page: PageDirectionV1, panel: PanelDirectionV1
) -> DirectionBeatSnapshotV1 | None:
    """Resolve the one verified capture bound to a panel segment.

    Canonical v1 pages name no segment, so they keep the existing
    first-covered-beat selection. A v1 page without a historical capture
    contributes no continuity claims.
    """

    if page.schema_version < 2:
        if not panel.beat_ids:
            return None
        first = panel.beat_ids[0]
        return next(
            (snapshot for snapshot in page.continuity if snapshot.beat_id == first),
            None,
        )
    if panel.segment is None:
        raise StorageError("v2 panel has no selected segment")
    segment = next((item for item in page.segments if item.alias == panel.segment), None)
    if segment is None:
        raise StorageError("panel segment is missing")
    snapshot = next(
        (
            item
            for item in page.continuity
            if (item.beat_id, item.scene_id, item.event_id)
            == (segment.beat_id, segment.scene_id, segment.capture_event_id)
        ),
        None,
    )
    if snapshot is None:
        raise StorageError("panel segment capture is inconsistent")
    return snapshot
