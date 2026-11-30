"""Versioned provider units for scene-sized story planning.

Provider replies choose only local partitions, pacing, and source-backed claims.
Every normalized decision keeps local event ids so the caller can rebase them
onto the authoritative source ledger after validation.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from nemu_graph.domain.story_plan import Emphasis, RequirementKind
from nemu_graph.domain.values import DomainModel, NonBlankText
from nemu_graph.generation.stages import (
    StageInput,
    StageSpec,
    StageValidationError,
    canonical_json_bytes,
)

LocalEventId = Annotated[int, Field(strict=True, ge=1)]
PacingWeight = Annotated[int, Field(strict=True, ge=1, le=3)]
LabelText = Annotated[NonBlankText, Field(max_length=120)]
CatalogRef = Annotated[NonBlankText, Field(max_length=200)]

ADVISORY_CODES = frozenset({"unsupported_assumption", "ambiguous_dialogue", "reveal_not_placed"})
SPEECH_EVIDENCE_CODES = frozenset({"unsupported_assumption", "ambiguous_dialogue"})


class SegmentationRangeDraft(DomainModel):
    start_event: LocalEventId
    end_event: LocalEventId


class SegmentationDraftV1(DomainModel):
    schema_version: Literal[1]
    ranges: tuple[SegmentationRangeDraft, ...] = Field(min_length=1)
    ambiguous: tuple[LocalEventId, ...] = ()


class SegmentationRange(DomainModel):
    start_event: LocalEventId
    end_event: LocalEventId


class SegmentationDecisionV1(DomainModel):
    schema_version: Literal[1] = 1
    ranges: tuple[SegmentationRange, ...] = Field(min_length=1)
    ambiguous: tuple[LocalEventId, ...] = ()


class BeatDraft(DomainModel):
    event_ids: tuple[LocalEventId, ...] = Field(min_length=1)
    emphasis: Emphasis = "normal"
    pacing_weight: PacingWeight = 2
    break_after: bool = False
    reveal_at_start: bool = False


class MentionDraft(DomainModel):
    kind: RequirementKind
    event_ids: tuple[LocalEventId, ...] = Field(min_length=1)
    label: LabelText
    catalog_ref: CatalogRef | None = None


class ScenePlanDraftV1(DomainModel):
    schema_version: Literal[1]
    beats: tuple[BeatDraft, ...] = Field(min_length=1)
    mentions: tuple[MentionDraft, ...] = ()
    speech_event_ids: tuple[LocalEventId, ...] = ()
    # Replacement prose is never accepted; the field exists so the validator can
    # report a stable ``dialogue_rewrite`` class instead of a generic schema error.
    dialogue: str | None = None
    rewritten_dialogue: str | None = None


class BeatDecision(DomainModel):
    local_event_ids: tuple[LocalEventId, ...] = Field(min_length=1)
    emphasis: Emphasis = "normal"
    pacing_weight: PacingWeight = 2
    break_after: bool = False
    reveal_at_start: bool = False


class MentionClaim(DomainModel):
    kind: RequirementKind
    local_event_ids: tuple[LocalEventId, ...] = Field(min_length=1)
    label: LabelText
    catalog_ref: CatalogRef | None = None

    @model_validator(mode="after")
    def _evidence_is_ordered(self) -> MentionClaim:
        if tuple(sorted(set(self.local_event_ids))) != self.local_event_ids:
            raise ValueError("mention: evidence_order")
        return self


class AdvisoryCode(DomainModel):
    code: NonBlankText
    local_event_ids: tuple[LocalEventId, ...] = ()

    @model_validator(mode="after")
    def _code_is_known(self) -> AdvisoryCode:
        if self.code not in ADVISORY_CODES:
            raise ValueError("advisory: unknown_code")
        return self


class SceneDecisionV1(DomainModel):
    schema_version: Literal[1] = 1
    beats: tuple[BeatDecision, ...] = Field(min_length=1)
    mentions: tuple[MentionClaim, ...] = ()
    speech_event_ids: tuple[LocalEventId, ...] = ()
    advisories: tuple[AdvisoryCode, ...] = ()


def _event_table(stage_input: StageInput) -> list[dict[str, object]]:
    events = stage_input.payload.get("events")
    if not isinstance(events, list):
        raise StageValidationError("schema_mismatch")
    table: list[dict[str, object]] = []
    for item in events:
        if not isinstance(item, dict):
            raise StageValidationError("schema_mismatch")
        table.append(dict(item))
    return table


def _normalize_segmentation(draft: object, stage_input: StageInput) -> SegmentationDecisionV1:
    parsed = draft if isinstance(draft, SegmentationDraftV1) else None
    if parsed is None:
        raise StageValidationError("contract_violation")
    count = len(_event_table(stage_input))
    expected = 1
    ranges: list[SegmentationRange] = []
    for item in parsed.ranges:
        if item.start_event != expected or item.end_event < item.start_event:
            raise StageValidationError(
                "unordered_segmentation_range", event_ids=(item.start_event,)
            )
        if item.end_event > count:
            raise StageValidationError("unknown_event_reference", event_ids=(item.end_event,))
        ranges.append(SegmentationRange(start_event=item.start_event, end_event=item.end_event))
        expected = item.end_event + 1
    if expected != count + 1:
        raise StageValidationError(
            "incomplete_segmentation_coverage", event_ids=(expected,)
        )
    for event_id in parsed.ambiguous:
        if event_id > count:
            raise StageValidationError("unknown_event_reference", event_ids=(event_id,))
    if parsed.ambiguous:
        raise StageValidationError(
            "ambiguous_segmentation", event_ids=tuple(parsed.ambiguous)
        )
    return SegmentationDecisionV1(ranges=tuple(ranges))


def _normalize_scene(draft: object, stage_input: StageInput) -> SceneDecisionV1:
    parsed = draft if isinstance(draft, ScenePlanDraftV1) else None
    if parsed is None:
        raise StageValidationError("contract_violation")
    if parsed.dialogue is not None or parsed.rewritten_dialogue is not None:
        raise StageValidationError("dialogue_rewrite")

    events = _event_table(stage_input)
    count = len(events)
    kinds: dict[int, str] = {}
    for event in events:
        raw_id = event.get("event_id")
        if type(raw_id) is not int:
            raise StageValidationError("schema_mismatch")
        kinds[raw_id] = str(event.get("kind", "opaque"))
    dialogue_ids = {event_id for event_id, kind in kinds.items() if kind == "dialogue"}

    expected = 1
    beats: list[BeatDecision] = []
    for beat_item in parsed.beats:
        ids = list(beat_item.event_ids)
        if ids[0] != expected:
            if ids[0] < expected:
                raise StageValidationError("duplicate_event", event_ids=(ids[0],))
            missing = set(range(expected, ids[0]))
            if missing & dialogue_ids:
                raise StageValidationError(
                    "dropped_dialogue", event_ids=tuple(sorted(missing & dialogue_ids))
                )
            raise StageValidationError("missing_event", event_ids=tuple(sorted(missing)))
        for previous, current in zip(ids, ids[1:], strict=False):
            if current == previous:
                raise StageValidationError("duplicate_event", event_ids=(current,))
            if current < previous:
                raise StageValidationError("reordered_event", event_ids=(current,))
            if current != previous + 1:
                missing = set(range(previous + 1, current))
                if missing & dialogue_ids:
                    raise StageValidationError(
                        "dropped_dialogue",
                        event_ids=tuple(sorted(missing & dialogue_ids)),
                    )
                raise StageValidationError("missing_event", event_ids=tuple(sorted(missing)))
        if ids[-1] > count:
            raise StageValidationError("unknown_event_reference", event_ids=(ids[-1],))
        expected = ids[-1] + 1
        beats.append(
            BeatDecision(
                local_event_ids=tuple(ids),
                emphasis=beat_item.emphasis,
                pacing_weight=beat_item.pacing_weight,
                break_after=beat_item.break_after,
                reveal_at_start=beat_item.reveal_at_start,
            )
        )
    if expected != count + 1:
        missing = set(range(expected, count + 1))
        if missing & dialogue_ids:
            raise StageValidationError(
                "dropped_dialogue", event_ids=tuple(sorted(missing & dialogue_ids))
            )
        raise StageValidationError("missing_event", event_ids=tuple(sorted(missing)))

    facts = _facts(stage_input)
    mentions: list[MentionClaim] = []
    advisories: list[AdvisoryCode] = []
    for mention in parsed.mentions:
        ids = list(mention.event_ids)
        if any(event_id > count for event_id in ids):
            raise StageValidationError("unknown_event_reference", event_ids=tuple(ids))
        if mention.catalog_ref is not None and not _fact_matches(facts, mention):
            advisories.append(
                AdvisoryCode(code="unsupported_assumption", local_event_ids=tuple(ids))
            )
            continue
        if mention.catalog_ref is None and not all(
            _literal_in_event(mention.label, events[event_id - 1]) for event_id in ids
        ):
            advisories.append(
                AdvisoryCode(code="unsupported_assumption", local_event_ids=tuple(ids))
            )
            continue
        mentions.append(
            MentionClaim(
                kind=mention.kind,
                local_event_ids=tuple(ids),
                label=mention.label,
                catalog_ref=mention.catalog_ref,
            )
        )

    for event_id in parsed.speech_event_ids:
        if event_id not in kinds:
            raise StageValidationError("unknown_event_reference", event_ids=(event_id,))
        if kinds[event_id] == "dialogue":
            continue
        advisories.append(AdvisoryCode(code="ambiguous_dialogue", local_event_ids=(event_id,)))

    return SceneDecisionV1(
        beats=tuple(beats),
        mentions=tuple(mentions),
        speech_event_ids=tuple(item for item in parsed.speech_event_ids if item in kinds),
        advisories=tuple(advisories),
    )


def _facts(stage_input: StageInput) -> list[dict[str, object]]:
    facts = stage_input.payload.get("facts")
    if not isinstance(facts, list):
        return []
    return [dict(item) for item in facts if isinstance(item, dict)]


def _fact_matches(facts: list[dict[str, object]], claim: MentionDraft) -> bool:
    return _fact_matches_values(facts, claim.kind, claim.label, claim.catalog_ref)


def _fact_matches_values(
    facts: list[dict[str, object]],
    kind: str,
    label: str,
    catalog_ref: str | None,
) -> bool:
    for fact in facts:
        if fact.get("kind") != kind:
            continue
        reference = f"{fact.get('id')}@{fact.get('version')}"
        if reference != catalog_ref:
            continue
        if str(fact.get("name")) != label:
            continue
        return True
    return False


def _literal_in_event(label: str, event: dict[str, object]) -> bool:
    text = event.get("text")
    return isinstance(text, str) and label in text


def _validate_normalized_segmentation(output: BaseModel, stage_input: StageInput) -> None:
    """Re-check a stored segmentation decision against its local projection."""

    if not isinstance(output, SegmentationDecisionV1):
        raise StageValidationError("contract_violation")
    count = len(_event_table(stage_input))
    expected = 1
    for item in output.ranges:
        if (
            item.start_event != expected
            or item.end_event < item.start_event
            or item.end_event > count
        ):
            raise StageValidationError(
                "segmentation_projection_mismatch", event_ids=(item.start_event,)
            )
        expected = item.end_event + 1
    if expected != count + 1:
        raise StageValidationError("incomplete_segmentation_coverage")
    if output.ambiguous:
        raise StageValidationError(
            "ambiguous_segmentation", event_ids=tuple(output.ambiguous)
        )


def _validate_normalized_scene(output: BaseModel, stage_input: StageInput) -> None:
    """Re-check a stored scene decision against its local projection."""

    if not isinstance(output, SceneDecisionV1):
        raise StageValidationError("contract_violation")
    events = _event_table(stage_input)
    count = len(events)
    kinds: dict[int, str] = {}
    for event in events:
        raw_id = event.get("event_id")
        if type(raw_id) is not int:
            raise StageValidationError("schema_mismatch")
        kinds[raw_id] = str(event.get("kind", "opaque"))
    dialogue_ids = {event_id for event_id, kind in kinds.items() if kind == "dialogue"}

    expected = 1
    for beat in output.beats:
        ids = list(beat.local_event_ids)
        if not ids or ids[0] != expected:
            raise StageValidationError("beat_projection_mismatch")
        for previous, current in zip(ids, ids[1:], strict=False):
            if current <= previous:
                raise StageValidationError(
                    "beat_projection_mismatch", event_ids=(current,)
                )
        if ids[-1] > count:
            raise StageValidationError("unknown_event_reference", event_ids=(ids[-1],))
        expected = ids[-1] + 1
    if expected != count + 1:
        missing = set(range(expected, count + 1))
        if missing & dialogue_ids:
            raise StageValidationError(
                "dropped_dialogue", event_ids=tuple(sorted(missing & dialogue_ids))
            )
        raise StageValidationError("missing_event", event_ids=tuple(sorted(missing)))

    facts = _facts(stage_input)
    for mention in output.mentions:
        ids = list(mention.local_event_ids)
        if any(event_id > count or event_id not in kinds for event_id in ids):
            raise StageValidationError("unknown_event_reference", event_ids=tuple(ids))
        if mention.catalog_ref is not None:
            if not _fact_matches_values(facts, mention.kind, mention.label, mention.catalog_ref):
                raise StageValidationError(
                    "unsupported_assumption", event_ids=tuple(ids)
                )
        elif not all(_literal_in_event(mention.label, events[event_id - 1]) for event_id in ids):
            raise StageValidationError("unsupported_assumption", event_ids=tuple(ids))
    for event_id in output.speech_event_ids:
        if event_id not in kinds:
            raise StageValidationError("unknown_event_reference", event_ids=(event_id,))
    for advisory in output.advisories:
        if advisory.code not in ADVISORY_CODES:
            raise StageValidationError("advisory: unknown_code")
        for event_id in advisory.local_event_ids:
            if event_id not in kinds:
                raise StageValidationError("unknown_event_reference", event_ids=(event_id,))


_SEGMENTATION_PROMPT = (
    "You split one unheaded manga chapter prefix into ordered, contiguous scenes. "
    "Return exactly one JSON object. Use every local event_id exactly once in "
    "source order and never invent events. If the evidence is insufficient, list "
    "the ambiguous event ids instead of guessing."
)

_SCENE_PROMPT = (
    "You plan one bounded manga scene as ordered beats. Return exactly one JSON "
    "object. Beats must partition every supplied event_id exactly once in source "
    "order. Never rewrite or add dialogue. Claim a character, location, prop, or "
    "style only when the label appears literally in the cited events or matches a "
    "supplied pinned fact id and version."
)


SEGMENTATION_SPEC = StageSpec(
    stage="segment_unheaded_v1",
    template_version="v1",
    draft_model=SegmentationDraftV1,
    output_model=SegmentationDecisionV1,
    system_prompt=_SEGMENTATION_PROMPT,
    normalize=_normalize_segmentation,
    validate_normalized=_validate_normalized_segmentation,
)

SCENE_PLAN_SPEC = StageSpec(
    stage="plan_scene_v1",
    template_version="v1",
    draft_model=ScenePlanDraftV1,
    output_model=SceneDecisionV1,
    system_prompt=_SCENE_PROMPT,
    normalize=_normalize_scene,
    validate_normalized=_validate_normalized_scene,
)


def unit_payload_digest(payload: object) -> str:
    import hashlib

    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


__all__ = [
    "ADVISORY_CODES",
    "AdvisoryCode",
    "BeatDecision",
    "BeatDraft",
    "MentionClaim",
    "MentionDraft",
    "SCENE_PLAN_SPEC",
    "SceneDecisionV1",
    "ScenePlanDraftV1",
    "SEGMENTATION_SPEC",
    "SegmentationDecisionV1",
    "SegmentationDraftV1",
    "SegmentationRange",
    "SegmentationRangeDraft",
    "unit_payload_digest",
]
