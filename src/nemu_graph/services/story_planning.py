"""Deterministic story-planning assembly over bounded provider decisions.

The provider suggests local partitions, pacing, and claims. This module rebases
local ids onto the authoritative source ledger, validates them, allocates pages,
and constructs the canonical :class:`StoryPlan`.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from uuid import NAMESPACE_URL, UUID, uuid5

from nemu_graph.domain.project import Chapter
from nemu_graph.domain.revision_bundle import ProjectRevision
from nemu_graph.domain.story_plan import (
    CoverageFinding,
    SourceEventAnchor,
    SourceSpan,
    StoryBeatRecord,
    StoryDialogue,
    StoryPageRecord,
    StoryPlan,
    StoryPlanOptions,
    StorySceneRecord,
    VisualRequirement,
)
from nemu_graph.generation.stages import (
    REPAIR_HINT_ALLOWANCE,
    StageInput,
    StageSpec,
    build_stage_input,
)
from nemu_graph.generation.story_plan_stages import (
    SCENE_PLAN_SPEC,
    SEGMENTATION_SPEC,
    AdvisoryCode,
    BeatDecision,
    SceneDecisionV1,
    SegmentationDecisionV1,
)
from nemu_graph.services.generation_context import select_catalog
from nemu_graph.services.script_markdown import ParsedChapter, SourceEvent, SourceSegment

_NAMESPACE = "urn:nemu-graph:story-plan:"
MAX_UNIT_EVENTS = 256


@dataclass(frozen=True, slots=True)
class SceneUnit:
    """One bounded scene projection ready for a provider call."""

    segment: SourceSegment
    stage_input: StageInput
    spec: StageSpec
    ordinal: int
    source_digest: str
    coordinates: tuple[tuple[int, int, int], ...]


@dataclass(frozen=True, slots=True)
class SegmentationUnit:
    """One bounded unheaded prefix ready for a segmentation call."""

    segment: SourceSegment
    stage_input: StageInput
    spec: StageSpec
    ordinal: int
    source_digest: str
    coordinates: tuple[tuple[int, int, int], ...]


@dataclass(frozen=True, slots=True)
class SceneDecisionResult:
    segment: SourceSegment
    decision: SceneDecisionV1


def _event_payload(event: SourceEvent) -> dict[str, object]:
    payload: dict[str, object] = {
        "event_id": event.event_id,
        "kind": event.kind,
        "text": event.text,
    }
    if event.speaker is not None:
        payload["speaker"] = event.speaker
    if event.dialogue_id is not None:
        payload["dialogue_id"] = event.dialogue_id
    return payload


def _segment_events(parsed: ParsedChapter, segment: SourceSegment) -> list[SourceEvent]:
    return list(parsed.events_for(segment))


def _local_event_payloads(parsed: ParsedChapter, segment: SourceSegment) -> list[dict[str, object]]:
    payloads: list[dict[str, object]] = []
    for local, event in enumerate(_segment_events(parsed, segment), start=1):
        item = _event_payload(event)
        item["event_id"] = local
        payloads.append(item)
    return payloads


def _fit_unit_input(
    spec: StageSpec,
    payload: dict[str, object],
    *,
    input_ceiling: int,
    span_ids: tuple[str, ...] = (),
    catalog_ids: tuple[UUID, ...] = (),
) -> StageInput:
    effective = input_ceiling - REPAIR_HINT_ALLOWANCE
    variants: list[dict[str, object]] = []
    variants.append(payload)
    without_descriptions = {
        **payload,
        "facts": [
            {key: value for key, value in fact.items() if key != "description"}
            for fact in _facts_list(payload)
        ],
    }
    variants.append(without_descriptions)
    names_only = {
        **payload,
        "facts": [
            {
                "id": fact.get("id"),
                "version": fact.get("version"),
                "kind": fact.get("kind"),
                "name": fact.get("name"),
            }
            for fact in _facts_list(payload)
        ],
    }
    variants.append(names_only)
    last: Exception | None = None
    for variant in variants:
        try:
            return build_stage_input(
                spec,
                variant,
                input_ceiling=effective,
                span_ids=span_ids,
                catalog_ids=catalog_ids,
            )
        except Exception as error:  # noqa: BLE001 - retried deterministically below
            last = error
    assert last is not None
    raise last


def _facts_list(payload: dict[str, object]) -> list[dict[str, object]]:
    facts = payload.get("facts")
    if not isinstance(facts, list):
        return []
    return [dict(item) for item in facts if isinstance(item, dict)]


def build_segmentation_unit(
    parsed: ParsedChapter,
    segment: SourceSegment,
    *,
    ordinal: int,
    input_ceiling: int,
) -> SegmentationUnit | None:
    """Return a segmentation unit only for an eligible multi-event prefix."""

    if segment.deterministic or segment.event_count < 2:
        return None
    payload: dict[str, object] = {
        "scene": {"origin": segment.origin, "event_count": segment.event_count},
        "events": _local_event_payloads(parsed, segment),
    }
    stage_input = _fit_unit_input(SEGMENTATION_SPEC, payload, input_ceiling=input_ceiling)
    return SegmentationUnit(
        segment=segment,
        stage_input=stage_input,
        spec=SEGMENTATION_SPEC,
        ordinal=ordinal,
        source_digest=parsed.local_digest(segment),
        coordinates=tuple(
            (event.event_id, event.span.line_start, event.span.line_end)
            for event in _segment_events(parsed, segment)
        ),
    )


def style_facts(revision: ProjectRevision) -> tuple[dict[str, object], ...]:
    facts: list[dict[str, object]] = []
    for brief in revision.assets.visual_bible.briefs:
        if brief.kind != "style":
            continue
        facts.append(
            {
                "id": str(brief.id),
                "version": brief.version,
                "kind": "style",
                "name": brief.title,
                "description": brief.description,
            }
        )
    facts.sort(key=lambda item: (str(item["name"]), str(item["id"])))
    return tuple(facts)


def _scene_facts(
    revision: ProjectRevision,
    chapter: Chapter,
    text: str,
) -> tuple[list[dict[str, object]], tuple[UUID, ...]]:
    selection = select_catalog(revision, chapter, (text,), include_chapter_refs=False)
    facts: list[dict[str, object]] = []
    identifiers: list[UUID] = []
    for character in selection.characters:
        facts.append(
            {
                "id": str(character.id),
                "version": character.version,
                "kind": "character",
                "name": character.name,
                "description": character.description,
            }
        )
        identifiers.append(character.id)
    for location in selection.locations:
        facts.append(
            {
                "id": str(location.id),
                "version": location.version,
                "kind": "location",
                "name": location.name,
                "description": location.description,
            }
        )
        identifiers.append(location.id)
    facts.extend(style_facts(revision))
    facts.sort(key=lambda item: (str(item["kind"]), str(item["name"]), str(item["id"])))
    return facts, tuple(sorted(set(identifiers), key=str))


def build_scene_unit(
    revision: ProjectRevision,
    chapter: Chapter,
    parsed: ParsedChapter,
    segment: SourceSegment,
    *,
    ordinal: int,
    input_ceiling: int,
) -> SceneUnit:
    events = _segment_events(parsed, segment)
    text = "\n".join(event.text for event in events)
    facts, catalog_ids = _scene_facts(revision, chapter, text)
    payload: dict[str, object] = {
        "scene": {
            "label": segment.heading,
            "origin": segment.origin,
            "event_count": segment.event_count,
        },
        "events": _local_event_payloads(parsed, segment),
        "facts": facts,
    }
    stage_input = _fit_unit_input(
        SCENE_PLAN_SPEC,
        payload,
        input_ceiling=input_ceiling,
        catalog_ids=catalog_ids,
    )
    return SceneUnit(
        segment=segment,
        stage_input=stage_input,
        spec=SCENE_PLAN_SPEC,
        ordinal=ordinal,
        source_digest=parsed.local_digest(segment),
        coordinates=tuple(
            (event.event_id, event.span.line_start, event.span.line_end) for event in events
        ),
    )


def segment_parsed_chapter(
    parsed: ParsedChapter,
    segment: SourceSegment,
    decision: SegmentationDecisionV1,
) -> tuple[SourceSegment, ...]:
    """Rebase local segmentation ranges onto the authoritative ledger."""

    produced: list[SourceSegment] = []
    for item in decision.ranges:
        produced.append(
            SourceSegment(
                event_start=segment.event_start + item.start_event - 1,
                event_end=segment.event_start + item.end_event - 1,
                heading=None,
                origin="unheaded",
                deterministic=True,
            )
        )
    produced_ids = {
        event for part in produced for event in range(part.event_start, part.event_end + 1)
    }
    if produced_ids != set(range(segment.event_start, segment.event_end + 1)):
        raise ValueError("segmentation does not cover the source range")
    produced.sort(key=lambda part: part.event_start)
    return tuple(produced)


def _scene_id(chapter_id: UUID, digest: str, occurrence: int) -> str:
    return str(uuid5(NAMESPACE_URL, f"{_NAMESPACE}scene:{chapter_id}:{digest}:{occurrence}"))


def _beat_id(scene_id_value: str, ordinal: int) -> str:
    return str(uuid5(NAMESPACE_URL, f"{_NAMESPACE}beat:{scene_id_value}:{ordinal}"))


def _occurrence_ordinals(parsed: ParsedChapter, segments: tuple[SourceSegment, ...]) -> list[int]:
    seen: dict[str, int] = {}
    ordinals: list[int] = []
    for segment in segments:
        digest = parsed.local_digest(segment)
        seen[digest] = seen.get(digest, 0) + 1
        ordinals.append(seen[digest])
    return ordinals


def _allocation(
    beats: tuple[StoryBeatRecord, ...],
    decisions: dict[int, BeatDecision],
    max_pages: int,
) -> tuple[list[tuple[int, int]], list[tuple[int, tuple[int, ...]]]]:
    """Partition ordered beats into K nonempty pages with bounded DP."""

    count = len(beats)
    weights = [decisions[index].pacing_weight for index in range(count)]
    total = sum(weights)
    pages = min(max_pages, count, max(1, math.ceil(total / 3)))
    pages = max(1, pages)
    inf: tuple[int, int, tuple[int, ...]] = (10**18, 0, ())
    dp: list[list[tuple[int, int, tuple[int, ...]]]] = [
        [inf] * (count + 1) for _ in range(pages + 1)
    ]
    dp[0][0] = (0, 0, ())
    prefix = [0]
    for weight in weights:
        prefix.append(prefix[-1] + weight)
    for page in range(1, pages + 1):
        for end in range(page, count + 1):
            best = inf
            for start in range(page - 1, end):
                previous = dp[page - 1][start]
                if previous[0] >= inf[0]:
                    continue
                page_weight = prefix[end] - prefix[start]
                cost = previous[0] + (pages * page_weight - total) ** 2
                fulfilled = previous[1]
                decision = decisions[end - 1]
                if decision.break_after:
                    fulfilled += 1
                if page > 1 and decisions[start].reveal_at_start:
                    fulfilled += 1
                breaks = (*previous[2], end)
                candidate = (cost, -fulfilled, breaks)
                if candidate < best:
                    best = candidate
            dp[page][end] = best
    if dp[pages][count][0] >= inf[0]:
        return [(0, count)], []
    boundaries = dp[pages][count][2]
    slices: list[tuple[int, int]] = []
    start = 0
    for end in boundaries:
        slices.append((start, end))
        start = end
    reveals: list[tuple[int, tuple[int, ...]]] = []
    for page_index, (slice_start, _slice_end) in enumerate(slices, start=1):
        if page_index == 1:
            continue
        decision = decisions[slice_start]
        if decision.reveal_at_start:
            reveals.append((slice_start, tuple(beats[slice_start].event_ids)))
    return slices, reveals


def _merge_requirement(ordered: list[VisualRequirement], incoming: VisualRequirement) -> None:
    for index, existing in enumerate(ordered):
        if (
            existing.kind == incoming.kind
            and existing.label == incoming.label
            and existing.catalog_ref == incoming.catalog_ref
        ):
            evidence = list(existing.source_event_ids)
            for event_id in incoming.source_event_ids:
                if event_id not in evidence:
                    evidence.append(event_id)
            evidence.sort()
            ordered[index] = VisualRequirement(
                kind=existing.kind,
                label=existing.label,
                source_event_ids=tuple(evidence),
                origin=existing.origin,
                catalog_ref=existing.catalog_ref,
            )
            return
    ordered.append(incoming)


def assemble_story_plan(
    parsed: ParsedChapter,
    *,
    project_id: UUID,
    chapter_id: UUID,
    base_revision_id: UUID,
    options: StoryPlanOptions,
    segments: tuple[SourceSegment, ...],
    decisions: tuple[SceneDecisionResult, ...],
    findings: tuple[CoverageFinding, ...] = (),
    style_facts: tuple[dict[str, object], ...] = (),
) -> StoryPlan:
    """Validate decisions and assemble the canonical plan."""

    if len(segments) != len(decisions):
        raise ValueError("scene decisions do not match the segment partition")

    anchors = tuple(
        SourceEventAnchor(
            event_id=event.event_id,
            kind=event.kind,
            span=event.span,
            sha256=event.sha256,
        )
        for event in parsed.events
    )
    ordinals = _occurrence_ordinals(parsed, segments)

    scenes: list[StorySceneRecord] = []
    beats: list[StoryBeatRecord] = []
    beat_decisions: dict[int, BeatDecision] = {}
    dialogue: list[StoryDialogue] = []
    visual: list[VisualRequirement] = []
    all_findings: list[CoverageFinding] = []
    span_by_id = {event.event_id: event.span for event in parsed.events}

    for position, (segment, result) in enumerate(zip(segments, decisions, strict=True)):
        local_digest = parsed.local_digest(segment)
        scene_id = _scene_id(chapter_id, local_digest, ordinals[position])
        scenes.append(
            StorySceneRecord(
                scene_id=scene_id,
                event_start=segment.event_start,
                event_end=segment.event_end,
                label=segment.heading,
                origin="heading"
                if segment.origin == "heading"
                else ("override" if segment.origin == "override" else "unheaded"),
            )
        )
        scene_events = parsed.events_for(segment)
        for local_beat, beat in enumerate(result.decision.beats, start=1):
            rebased = tuple(segment.event_start + value - 1 for value in beat.local_event_ids)
            global_index = len(beats)
            beats.append(
                StoryBeatRecord(
                    beat_id=_beat_id(scene_id, local_beat),
                    event_ids=rebased,
                    spans=tuple(span_by_id[event_id] for event_id in rebased),
                    emphasis=beat.emphasis,
                )
            )
            beat_decisions[global_index] = beat
        for advisory in result.decision.advisories:
            _append_advisory(all_findings, advisory, segment, span_by_id)
        for claim in result.decision.mentions:
            rebased = tuple(segment.event_start + value - 1 for value in claim.local_event_ids)
            _merge_requirement(
                visual,
                VisualRequirement(
                    kind=claim.kind,
                    label=claim.label,
                    source_event_ids=rebased,
                    origin="catalog" if claim.catalog_ref is not None else "literal",
                    catalog_ref=claim.catalog_ref,
                ),
            )
        if segment.heading is not None:
            _merge_requirement(
                visual,
                VisualRequirement(
                    kind="location",
                    label=segment.heading,
                    source_event_ids=(segment.event_start,),
                    origin="literal",
                ),
            )
        for event in scene_events:
            if event.kind != "dialogue" or event.payload is None or event.payload_span is None:
                continue
            assert event.speaker is not None
            dialogue.append(
                StoryDialogue(
                    event_id=event.event_id,
                    speaker=event.speaker,
                    payload=event.payload,
                    payload_span=event.payload_span,
                    sha256=hashlib.sha256(event.payload.encode("utf-8")).hexdigest(),
                )
            )
            _merge_requirement(
                visual,
                VisualRequirement(
                    kind="character",
                    label=event.speaker,
                    source_event_ids=(event.event_id,),
                    origin="literal",
                ),
            )
        for fact in style_facts:
            label = fact.get("name")
            identifier = fact.get("id")
            version = fact.get("version")
            if not isinstance(label, str) or not isinstance(identifier, str):
                continue
            _merge_requirement(
                visual,
                VisualRequirement(
                    kind="style",
                    label=label,
                    source_event_ids=tuple(event.event_id for event in scene_events),
                    origin="catalog",
                    catalog_ref=f"{identifier}@{version}",
                ),
            )

    slices, reveals = _allocation(tuple(beats), beat_decisions, options.max_pages)
    pages: list[StoryPageRecord] = []
    reveal_by_start = dict(reveals)
    for page_index, (start, end) in enumerate(slices, start=1):
        page_beats = tuple(beats[index].beat_id for index in range(start, end))
        reveal_beat = beats[start].beat_id if start in reveal_by_start else None
        pages.append(
            StoryPageRecord(
                page_number=page_index,
                beat_ids=page_beats,
                reveal_beat_id=reveal_beat,
                reveal_event_ids=reveal_by_start.get(start, ()),
            )
        )
    for index, decision in beat_decisions.items():
        if decision.reveal_at_start and index not in reveal_by_start:
            unplaced = beats[index]
            all_findings.append(
                CoverageFinding(
                    code="reveal_not_placed",
                    event_ids=unplaced.event_ids,
                    spans=unplaced.spans,
                    severity="advisory",
                )
            )

    all_findings.extend(findings)
    if len(all_findings) > 32:
        all_findings = all_findings[:32]
    return StoryPlan(
        project_id=project_id,
        chapter_id=chapter_id,
        base_revision_id=base_revision_id,
        source_sha256=parsed.source_sha256,
        source_length=parsed.source_length,
        options=options,
        structural_spans=parsed.structural_spans,
        events=anchors,
        scenes=tuple(scenes),
        beats=tuple(beats),
        pages=tuple(pages),
        dialogue=tuple(dialogue),
        findings=tuple(all_findings),
        visual_requirements=tuple(visual),
    )


def _append_advisory(
    findings: list[CoverageFinding],
    advisory: AdvisoryCode,
    segment: SourceSegment,
    spans: dict[int, SourceSpan],
) -> None:
    rebased = tuple(segment.event_start + value - 1 for value in advisory.local_event_ids)
    findings.append(
        CoverageFinding(
            code=advisory.code,
            event_ids=rebased,
            spans=tuple(spans[event_id] for event_id in rebased),
            severity="advisory",
        )
    )


def verify_plan_against_source(plan: StoryPlan, raw: bytes) -> None:
    """Verify digests, partitions, and dialogue slices against pinned bytes."""

    if hashlib.sha256(raw).hexdigest() != plan.source_sha256 or len(raw) != plan.source_length:
        raise ValueError("story plan source digest does not match")
    for anchor in plan.events:
        data = raw[anchor.span.byte_start : anchor.span.byte_end]
        if hashlib.sha256(data).hexdigest() != anchor.sha256:
            raise ValueError("story plan event digest does not match")
    for line in plan.dialogue:
        data = raw[line.payload_span.byte_start : line.payload_span.byte_end]
        if data != line.payload.encode("utf-8"):
            raise ValueError("story plan dialogue does not match the source")


def verify_plan_against_projection(
    plan: StoryPlan,
    revision: ProjectRevision,
    raw: bytes,
) -> None:
    """Verify visual literals against the source and catalog refs against the revision."""

    try:
        source_text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("story plan source is not UTF-8") from None
    catalog: dict[str, set[tuple[str, str]]] = {}
    visual_bible = revision.assets.visual_bible
    for character in visual_bible.characters:
        catalog.setdefault("character", set()).add(
            (f"{character.id}@{character.version}", character.name)
        )
    for location in visual_bible.locations:
        catalog.setdefault("location", set()).add(
            (f"{location.id}@{location.version}", location.name)
        )
    for brief in visual_bible.briefs:
        if brief.kind == "style":
            catalog.setdefault("style", set()).add((f"{brief.id}@{brief.version}", brief.title))
    for requirement in plan.visual_requirements:
        if requirement.origin == "catalog":
            if requirement.catalog_ref is None:
                raise ValueError("story plan catalog requirement is unbound")
            if (requirement.catalog_ref, requirement.label) not in catalog.get(
                requirement.kind, set()
            ):
                raise ValueError(
                    "story plan catalog requirement does not match the pinned revision"
                )
        elif requirement.label not in source_text:
            raise ValueError("story plan literal requirement is absent from the source")


def rebuild_anchors(parsed: ParsedChapter) -> tuple[SourceEventAnchor, ...]:
    return tuple(
        SourceEventAnchor(
            event_id=event.event_id,
            kind=event.kind,
            span=event.span,
            sha256=event.sha256,
        )
        for event in parsed.events
    )


__all__ = [
    "SceneDecisionResult",
    "SceneUnit",
    "SegmentationUnit",
    "assemble_story_plan",
    "build_scene_unit",
    "build_segmentation_unit",
    "rebuild_anchors",
    "segment_parsed_chapter",
    "style_facts",
    "verify_plan_against_projection",
    "verify_plan_against_source",
]
