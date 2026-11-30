"""Minimal per-stage context selection from pinned project facts.

Only typed facts a stage actually consumes are projected. Raw provider payloads,
full chapter history, unrelated catalog rows, reviewer identities, and free-form
review notes never cross the gateway boundary.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from uuid import UUID

from nemu_graph.domain.project import Chapter
from nemu_graph.domain.revision_bundle import ProjectRevision, Revision
from nemu_graph.domain.visual_bible import Character, Location
from nemu_graph.errors import GenerationInputError
from nemu_graph.generation.stage_outputs import NarrativePlanV1, ParsedScriptV1
from nemu_graph.generation.stages import (
    CONTINUITY_SPEC,
    NARRATIVE_PLAN_SPEC,
    SCRIPT_PARSE_SPEC,
    StageInput,
    StageSpec,
    build_stage_input,
)
from nemu_graph.services.ports import ScriptSource

MAX_CATALOG_FACTS = 24
MAX_CONSTRAINTS = 16


@dataclass(frozen=True, slots=True)
class CatalogSelection:
    characters: tuple[Character, ...]
    locations: tuple[Location, ...]

    @property
    def ids(self) -> tuple[UUID, ...]:
        values = [record.id for record in (*self.characters, *self.locations)]
        return tuple(sorted(set(values), key=str))


def _chapter(revision: ProjectRevision, chapter_id: UUID) -> Chapter:
    for chapter in revision.project.chapters:
        if chapter.id == chapter_id:
            return chapter
    raise ValueError("chapter is not part of the pinned revision")


def _strings(chapter: Chapter) -> Iterable[str]:
    for scene in chapter.scenes:
        yield scene.intent
        for beat in scene.beats:
            yield beat.intent
    for page in chapter.pages:
        for panel in page.panels:
            yield panel.intent
            for line in panel.dialogue:
                yield line.text


def _referenced_ids(chapter: Chapter) -> set[UUID]:
    referenced: set[UUID] = set()
    for scene in chapter.scenes:
        if scene.location_id is not None:
            referenced.add(scene.location_id)
        for beat in scene.beats:
            state = beat.spatial_state
            if state is None:
                continue
            if state.location_id is not None:
                referenced.add(state.location_id)
            for placement in state.placements:
                referenced.add(placement.character_id)
    for page in chapter.pages:
        for panel in page.panels:
            for line in panel.dialogue:
                if line.speaker_id is not None:
                    referenced.add(line.speaker_id)
    return referenced


def select_catalog(
    revision: ProjectRevision,
    chapter: Chapter,
    extra_text: Iterable[str] = (),
) -> CatalogSelection:
    catalog = revision.assets.visual_bible
    referenced = _referenced_ids(chapter)
    haystack = "\n".join((*_strings(chapter), *extra_text))
    characters = [
        record
        for record in catalog.characters
        if record.id in referenced or record.name in haystack
    ]
    locations = [
        record for record in catalog.locations if record.id in referenced or record.name in haystack
    ]
    return CatalogSelection(
        characters=tuple(sorted(characters, key=lambda item: str(item.id))[:MAX_CATALOG_FACTS]),
        locations=tuple(sorted(locations, key=lambda item: str(item.id))[:MAX_CATALOG_FACTS]),
    )


def _character_payload(record: Character) -> dict[str, object]:
    return {
        "id": str(record.id),
        "version": record.version,
        "name": record.name,
        "description": record.description,
    }


def _location_payload(record: Location) -> dict[str, object]:
    return {
        "id": str(record.id),
        "version": record.version,
        "name": record.name,
        "description": record.description,
    }


def _constraints(revision: ProjectRevision, chapter: Chapter) -> dict[str, object]:
    reviews: list[dict[str, object]] = []
    manifest = revision.manifest
    if isinstance(manifest, Revision):
        for review in manifest.reviews[:MAX_CONSTRAINTS]:
            target = review.target
            if hasattr(target, "page_id"):
                target_payload = {"kind": "page", "id": str(target.page_id)}
            else:
                target_payload = {"kind": "panel", "id": str(target.panel_id)}
            reviews.append({"target": target_payload, "decision": review.decision})
    reading_order = [
        {
            "page_id": str(page.id),
            "panel_ids": [str(panel_id) for panel_id in page.reading_order.panel_ids],
        }
        for page in chapter.pages
    ]
    return {"reviews": reviews, "reading_order": reading_order[:MAX_CONSTRAINTS]}


def _base_payload(
    revision: ProjectRevision,
    chapter: Chapter,
    selection: CatalogSelection,
) -> dict[str, object]:
    return {
        "locale": revision.project.locale,
        "chapter": {"id": str(chapter.id), "title": chapter.title},
        "characters": [_character_payload(record) for record in selection.characters],
        "locations": [_location_payload(record) for record in selection.locations],
        "constraints": _constraints(revision, chapter),
    }


def _projection_spans(chapter: Chapter) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    spans: list[dict[str, object]] = []
    scenes: list[dict[str, object]] = []

    def add(text: str) -> str:
        span_id = f"sp{len(spans) + 1:04d}"
        spans.append({"span_id": span_id, "text": text})
        return span_id

    for scene in chapter.scenes:
        scene_span = add(scene.intent)
        beat_ids: list[str] = []
        for beat in scene.beats:
            beat_ids.append(add(beat.intent))
        scenes.append(
            {
                "id": str(scene.id),
                "intent": scene.intent,
                "source_span_ids": [scene_span],
                "beat_span_ids": beat_ids,
            }
        )
    for page in chapter.pages:
        for panel in page.panels_in_reading_order():
            for line in panel.dialogue:
                add(line.text)
    return spans, scenes


@dataclass(frozen=True, slots=True)
class _Draft:
    """One payload variant plus the catalog IDs it actually exposes."""

    payload: dict[str, object]
    catalog_ids: tuple[UUID, ...]


def _reduced_drafts(payload: dict[str, object], selection: CatalogSelection) -> list[_Draft]:
    """Return deterministic payload variants from richest to smallest.

    Optional facts are dropped in a fixed order so the same inputs always
    produce the same prompt; required spans, candidates, and beats are never
    dropped and still reject when they cannot fit.
    """

    drafts: list[_Draft] = []
    current = copy.deepcopy(payload)

    def keep() -> None:
        drafts.append(_Draft(copy.deepcopy(current), selection.ids))

    keep()
    for group in ("characters", "locations"):
        entries = current.get(group)
        if not isinstance(entries, list):
            continue
        for item in entries:
            if isinstance(item, dict):
                item.pop("description", None)
    keep()

    constraints = current.get("constraints")
    if isinstance(constraints, dict):
        constraints["reviews"] = []
        keep()
        constraints["reading_order"] = []
        keep()
        current.pop("constraints", None)
        keep()

    current["characters"] = []
    current["locations"] = []
    drafts.append(_Draft(current, ()))
    return drafts


def _fit_stage_input(
    spec: StageSpec,
    drafts: Sequence[_Draft],
    *,
    input_ceiling: int,
    span_ids: tuple[str, ...] = (),
    upstream_keys: tuple[str, ...] = (),
) -> StageInput:
    last_error: Exception | None = None
    for draft in drafts:
        try:
            return build_stage_input(
                spec,
                draft.payload,
                input_ceiling=input_ceiling,
                span_ids=span_ids,
                catalog_ids=draft.catalog_ids,
                upstream_keys=upstream_keys,
            )
        except GenerationInputError as error:
            last_error = error
    assert last_error is not None
    raise last_error


def build_script_parse_input(
    revision: ProjectRevision,
    chapter_id: UUID,
    script: ScriptSource | None,
    *,
    input_ceiling: int,
) -> StageInput:
    chapter = _chapter(revision, chapter_id)
    extra = [span.text for span in script.spans] if script is not None else ()
    selection = select_catalog(revision, chapter, extra)
    payload = _base_payload(revision, chapter, selection)
    if script is not None:
        payload["source"] = {
            "kind": "script",
            "sha256": script.sha256,
            "truncated": False,
        }
        payload["spans"] = [{"span_id": span.span_id, "text": span.text} for span in script.spans]
        payload["scenes"] = []
        span_ids = tuple(span.span_id for span in script.spans)
    else:
        spans, scenes = _projection_spans(chapter)
        payload["source"] = {"kind": "revision_projection", "truncated": False}
        payload["spans"] = spans
        payload["scenes"] = scenes
        span_ids = tuple(str(span["span_id"]) for span in spans)
    return _fit_stage_input(
        SCRIPT_PARSE_SPEC,
        _reduced_drafts(payload, selection),
        input_ceiling=input_ceiling,
        span_ids=span_ids,
    )


def build_narrative_plan_input(
    revision: ProjectRevision,
    chapter_id: UUID,
    parsed: ParsedScriptV1,
    *,
    input_ceiling: int,
) -> StageInput:
    chapter = _chapter(revision, chapter_id)
    selection = select_catalog(revision, chapter)
    payload = _base_payload(revision, chapter, selection)
    candidates = [
        {"candidate_key": candidate.candidate_key, "intent": candidate.intent}
        for scene in parsed.scenes
        for candidate in scene.beat_candidates
    ]
    payload["parsed"] = {
        "scenes": [
            {
                "scene_key": scene.scene_key,
                "intent": scene.intent,
                "candidate_keys": [candidate.candidate_key for candidate in scene.beat_candidates],
            }
            for scene in parsed.scenes
        ]
    }
    payload["candidates"] = candidates
    return _fit_stage_input(
        NARRATIVE_PLAN_SPEC,
        _reduced_drafts(payload, selection),
        input_ceiling=input_ceiling,
        upstream_keys=tuple(candidate["candidate_key"] for candidate in candidates),
    )


def build_continuity_input(
    revision: ProjectRevision,
    chapter_id: UUID,
    plan: NarrativePlanV1,
    *,
    input_ceiling: int,
) -> StageInput:
    chapter = _chapter(revision, chapter_id)
    selection = select_catalog(revision, chapter)
    payload = _base_payload(revision, chapter, selection)
    payload["beats"] = [
        {
            "beat_key": beat.beat_key,
            "objective": beat.objective,
            "character_ids": [str(value) for value in beat.character_ids],
            "location_id": None if beat.location_id is None else str(beat.location_id),
            "state_before": [fact.model_dump(mode="json") for fact in beat.state_before],
            "state_after": [fact.model_dump(mode="json") for fact in beat.state_after],
        }
        for beat in plan.beats
    ]
    return _fit_stage_input(
        CONTINUITY_SPEC,
        _reduced_drafts(payload, selection),
        input_ceiling=input_ceiling,
        upstream_keys=tuple(beat.beat_key for beat in plan.beats),
    )


def stage_spec_for_input(stage: str) -> StageSpec:
    if stage == "script_parse":
        return SCRIPT_PARSE_SPEC
    if stage == "narrative_plan":
        return NARRATIVE_PLAN_SPEC
    if stage == "continuity":
        return CONTINUITY_SPEC
    raise ValueError("stage is not a structured generation stage")


__all__ = [
    "CatalogSelection",
    "build_continuity_input",
    "build_narrative_plan_input",
    "build_script_parse_input",
    "select_catalog",
    "stage_spec_for_input",
]
