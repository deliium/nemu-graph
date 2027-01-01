"""Versioned provider units for scene-sized story planning.

Provider replies choose only local partitions, pacing, and source-backed claims.
Every normalized decision keeps local event ids so the caller can rebase them
onto the authoritative source ledger after validation.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AliasChoices, BaseModel, Field, model_validator
from pydantic.json_schema import SkipJsonSchema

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
DialogueId = Annotated[str, Field(pattern=r"^d[0-9]{4}$")]
DialogueReference = LocalEventId | DialogueId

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
    dialogue_ids: tuple[DialogueReference, ...] = Field(
        default=(),
        validation_alias=AliasChoices("dialogue_ids", "dialogue_event_ids"),
    )
    emphasis: Emphasis = "normal"
    pacing_weight: PacingWeight = 2
    break_after: bool = False
    reveal_at_start: bool = False

    @property
    def dialogue_event_ids(self) -> tuple[DialogueReference, ...]:
        """Read-compatible alias for callers that use the event-id spelling."""

        return self.dialogue_ids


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
    # Replacement prose is never accepted; the fields stay hidden from the
    # advertised schema so a model is not invited to reproduce dialogue text.
    dialogue: Annotated[str | None, SkipJsonSchema()] = None
    rewritten_dialogue: Annotated[str | None, SkipJsonSchema()] = None


class BeatDecision(DomainModel):
    local_event_ids: tuple[LocalEventId, ...] = Field(min_length=1)
    dialogue_ids: tuple[DialogueReference, ...] = Field(
        default=(),
        validation_alias=AliasChoices("dialogue_ids", "dialogue_event_ids"),
    )
    emphasis: Emphasis = "normal"
    pacing_weight: PacingWeight = 2
    break_after: bool = False
    reveal_at_start: bool = False

    @property
    def dialogue_event_ids(self) -> tuple[DialogueReference, ...]:
        """Read-compatible alias for callers that use the event-id spelling."""

        return self.dialogue_ids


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


def _dialogue_index(
    events: list[dict[str, object]],
) -> tuple[dict[str, int], dict[int, str]]:
    """Map stable dialogue ids to local events and back without storing text."""

    by_id: dict[str, int] = {}
    by_local: dict[int, str] = {}
    for event in events:
        raw_id = event.get("event_id")
        if type(raw_id) is not int:
            raise StageValidationError("schema_mismatch")
        if str(event.get("kind", "opaque")) != "dialogue":
            continue
        raw_dialogue_id = event.get("dialogue_id")
        if not isinstance(raw_dialogue_id, str):
            raise StageValidationError("schema_mismatch")
        if raw_dialogue_id in by_id:
            raise StageValidationError("schema_mismatch")
        by_id[raw_dialogue_id] = raw_id
        by_local[raw_id] = raw_dialogue_id
    return by_id, by_local


def _resolve_dialogue_reference(
    reference: DialogueReference,
    *,
    kinds: dict[int, str],
    by_id: dict[str, int],
    by_local: dict[int, str],
) -> tuple[int, str]:
    if isinstance(reference, int):
        if reference not in kinds:
            raise StageValidationError("unknown_dialogue_reference")
        stable = by_local.get(reference)
        if stable is None:
            raise StageValidationError("invalid_dialogue_reference", event_ids=(reference,))
        return reference, stable
    local = by_id.get(reference)
    if local is None:
        raise StageValidationError("unknown_dialogue_reference")
    return local, reference


def _validate_dialogue_assignment(
    beat_event_ids: list[tuple[int, ...]],
    beat_dialogue_refs: list[tuple[DialogueReference, ...]],
    *,
    kinds: dict[int, str],
    by_id: dict[str, int],
    by_local: dict[int, str],
) -> list[tuple[str, ...]]:
    """Validate selection, ownership, order, coverage, and uniqueness."""

    seen: set[int] = set()
    previous_global = -1
    resolved: list[tuple[str, ...]] = []
    for ids, references in zip(beat_event_ids, beat_dialogue_refs, strict=True):
        owned = set(ids)
        previous_local = -1
        stable_refs: list[str] = []
        for reference in references:
            local, stable = _resolve_dialogue_reference(
                reference,
                kinds=kinds,
                by_id=by_id,
                by_local=by_local,
            )
            if local in seen:
                raise StageValidationError("duplicate_dialogue_reference", event_ids=(local,))
            if local not in owned:
                raise StageValidationError("invalid_dialogue_reference", event_ids=(local,))
            if local < previous_local or local < previous_global:
                raise StageValidationError("reordered_dialogue", event_ids=(local,))
            previous_local = local
            previous_global = local
            seen.add(local)
            stable_refs.append(stable)
        resolved.append(tuple(stable_refs))
    missing = set(by_local) - seen
    if missing:
        raise StageValidationError("dropped_dialogue", event_ids=tuple(sorted(missing)))
    return resolved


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
        raise StageValidationError("incomplete_segmentation_coverage", event_ids=(expected,))
    for event_id in parsed.ambiguous:
        if event_id > count:
            raise StageValidationError("unknown_event_reference", event_ids=(event_id,))
    if parsed.ambiguous:
        raise StageValidationError("ambiguous_segmentation", event_ids=tuple(parsed.ambiguous))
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
    by_dialogue_id, by_local_id = _dialogue_index(events)

    expected = 1
    beat_event_ids: list[tuple[int, ...]] = []
    beat_dialogue_refs: list[tuple[DialogueReference, ...]] = []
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
        beat_event_ids.append(tuple(ids))
        beat_dialogue_refs.append(tuple(beat_item.dialogue_ids))
    if expected != count + 1:
        missing = set(range(expected, count + 1))
        if missing & dialogue_ids:
            raise StageValidationError(
                "dropped_dialogue", event_ids=tuple(sorted(missing & dialogue_ids))
            )
        raise StageValidationError("missing_event", event_ids=tuple(sorted(missing)))

    resolved_dialogue_refs = _validate_dialogue_assignment(
        beat_event_ids,
        beat_dialogue_refs,
        kinds=kinds,
        by_id=by_dialogue_id,
        by_local=by_local_id,
    )
    beats = [
        BeatDecision(
            local_event_ids=ids,
            dialogue_ids=references,
            emphasis=beat_item.emphasis,
            pacing_weight=beat_item.pacing_weight,
            break_after=beat_item.break_after,
            reveal_at_start=beat_item.reveal_at_start,
        )
        for beat_item, ids, references in zip(
            parsed.beats, beat_event_ids, resolved_dialogue_refs, strict=True
        )
    ]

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
        raise StageValidationError("ambiguous_segmentation", event_ids=tuple(output.ambiguous))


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
    by_dialogue_id, by_local_id = _dialogue_index(events)

    expected = 1
    beat_event_ids: list[tuple[int, ...]] = []
    for beat in output.beats:
        ids = list(beat.local_event_ids)
        if not ids or ids[0] != expected:
            raise StageValidationError("beat_projection_mismatch")
        for previous, current in zip(ids, ids[1:], strict=False):
            if current <= previous:
                raise StageValidationError("beat_projection_mismatch", event_ids=(current,))
        if ids[-1] > count:
            raise StageValidationError("unknown_event_reference", event_ids=(ids[-1],))
        expected = ids[-1] + 1
        beat_event_ids.append(tuple(ids))
    if expected != count + 1:
        missing = set(range(expected, count + 1))
        if missing & dialogue_ids:
            raise StageValidationError(
                "dropped_dialogue", event_ids=tuple(sorted(missing & dialogue_ids))
            )
        raise StageValidationError("missing_event", event_ids=tuple(sorted(missing)))

    _validate_dialogue_assignment(
        beat_event_ids,
        [tuple(beat.dialogue_ids) for beat in output.beats],
        kinds=kinds,
        by_id=by_dialogue_id,
        by_local=by_local_id,
    )

    facts = _facts(stage_input)
    for mention in output.mentions:
        ids = list(mention.local_event_ids)
        if any(event_id > count or event_id not in kinds for event_id in ids):
            raise StageValidationError("unknown_event_reference", event_ids=tuple(ids))
        if mention.catalog_ref is not None:
            if not _fact_matches_values(facts, mention.kind, mention.label, mention.catalog_ref):
                raise StageValidationError("unsupported_assumption", event_ids=tuple(ids))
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
    "order. Assign each supplied dialogue_id to exactly one beat that owns its "
    "event, in source order; a beat may own several dialogue_ids. Never emit "
    "dialogue text. Claim a character, location, prop, or style only when the "
    "label appears literally in the cited events or matches a supplied pinned "
    "fact id and version."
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
    "DialogueId",
    "DialogueReference",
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
