"""Creative panel-direction stage: alias-only replies normalized deterministically.

The model chooses shot language, one depicted segment, blocking, eyelines,
emphasis, pace, and text region allocation. It never sees or returns
identifiers, exact dialogue, design references, geometry, or prompts. Every
alias is rebased onto verified page evidence by the service layer after this
contract accepts it. The wire schema uses short keys and positional rows to fit
the default generation budget; the typed validator remains authoritative.
"""

from __future__ import annotations

import json
from typing import Annotated, Literal, cast

from pydantic import Field, model_validator

from nemu_graph.domain.panel_direction import (
    AxisMode,
    BlockingDepth,
    BlockingLane,
    CameraAngle,
    EyelineLook,
    IncomingTransition,
    PanelEmphasis,
    PanelPacing,
    RegionKind,
    RegionPreference,
    RevealMode,
    Role,
    ShotScale,
    TurnOut,
)
from nemu_graph.domain.values import DomainModel, NonBlankText, PositiveInt
from nemu_graph.generation.stages import (
    StageInput,
    StageSpec,
    StageValidationError,
)

LocalAlias = Annotated[int, Field(strict=True, ge=1)]


def _codes(short: dict[str, str], names: tuple[str, ...]) -> dict[str, str]:
    mapping = {value: value for value in names}
    mapping.update(short)
    return mapping


_ROLE = _codes({"s": "story", "i": "silent", "r": "reaction"}, ("story", "silent", "reaction"))
_SHOT = _codes(
    {"e": "establishing", "w": "wide", "m": "medium", "c": "close",
     "x": "extreme_close", "d": "detail"},
    ("establishing", "wide", "medium", "close", "extreme_close", "detail"),
)
_ANGLE = _codes(
    {"e": "eye_level", "h": "high", "l": "low", "o": "overhead",
     "s": "over_shoulder", "b": "oblique"},
    ("eye_level", "high", "low", "overhead", "over_shoulder", "oblique"),
)
_LANE = _codes(
    {"l": "left", "c": "center", "r": "right", "o": "offscreen"},
    ("left", "center", "right", "offscreen"),
)
_DEPTH = _codes(
    {"f": "foreground", "m": "middle", "b": "background"},
    ("foreground", "middle", "background"),
)
_LOOK = _codes(
    {"l": "left", "c": "center", "r": "right", "o": "offscreen", "a": "averted"},
    ("left", "center", "right", "offscreen", "averted"),
)
_EMPHASIS = _codes({"l": "low", "n": "normal", "h": "high"}, ("low", "normal", "high"))
_PACE = _codes({"q": "quick", "s": "steady", "h": "hold"}, ("quick", "steady", "hold"))
_TRANSITION = _codes(
    {"s": "start", "m": "moment", "a": "action", "u": "subject", "c": "scene", "p": "page_turn"},
    ("start", "moment", "action", "subject", "scene", "aspect", "page_turn"),
)
_AXIS = _codes(
    {"e": "establish", "m": "maintain", "r": "reset", "n": "neutral"},
    ("establish", "maintain", "reset", "neutral"),
)
_TURN = _codes({"n": "none", "h": "hold", "t": "tease"}, ("none", "hold", "tease"))
_REVEAL = _codes({"n": "none", "r": "reveal"}, ("none", "reveal"))
_REGION = _codes(
    {"f": "visual_focus", "d": "dialogue", "c": "caption", "s": "sfx"},
    ("visual_focus", "dialogue", "caption", "sfx"),
)
_PREFERENCE = _codes(
    {"a": "any", "u": "upper", "l": "lower", "e": "leading", "t": "trailing"},
    ("any", "upper", "lower", "leading", "trailing"),
)


def _domain_value(value: object, mapping: dict[str, str]) -> str:
    if not isinstance(value, str) or value not in mapping:
        raise StageValidationError("schema_mismatch")
    return mapping[value]


class DirectionPanelDraftV1(DomainModel):
    b: tuple[LocalAlias, ...] = Field(min_length=1)
    s: LocalAlias
    r: str
    f: str
    a: str
    c: tuple[tuple[LocalAlias, str, str], ...] = ()
    e: tuple[tuple[LocalAlias, str, LocalAlias | None], ...] = ()
    x: NonBlankText
    m: NonBlankText
    h: str
    p: str
    t: str
    i: str
    o: str
    v: str
    g: tuple[tuple[str, str], ...] = Field(min_length=1)
    l: tuple[tuple[LocalAlias, LocalAlias], ...] = ()  # noqa: E741

    @model_validator(mode="after")
    def _aliases_are_ordered(self) -> DirectionPanelDraftV1:
        if self.b != tuple(sorted(set(self.b))):
            raise ValueError("panel: beat_alias_order")
        return self


class DirectionPageDraftV1(DomainModel):
    schema_version: Literal[1] = 1
    b: tuple[DirectionPanelDraftV1, ...] = Field(min_length=1)


class DirectionBlockingV1(DomainModel):
    subject_alias: LocalAlias
    lane: BlockingLane
    depth: BlockingDepth


class DirectionEyelineV1(DomainModel):
    subject_alias: LocalAlias
    look: EyelineLook
    target_alias: LocalAlias | None = None


class DirectionRegionV1(DomainModel):
    kind: RegionKind
    preference: RegionPreference


class DirectionTextV1(DomainModel):
    text_alias: LocalAlias
    region: LocalAlias


class DirectionPanelDecisionV1(DomainModel):
    role: Role
    beat_aliases: tuple[LocalAlias, ...] = Field(min_length=1)
    segment: LocalAlias
    shot_scale: ShotScale
    camera_angle: CameraAngle
    blocking: tuple[DirectionBlockingV1, ...] = ()
    eyelines: tuple[DirectionEyelineV1, ...] = ()
    action_focus: NonBlankText
    emotional_intent: NonBlankText
    emphasis: PanelEmphasis
    pacing: PanelPacing
    incoming_transition: IncomingTransition
    axis: AxisMode
    turn_out: TurnOut
    reveal: RevealMode
    texts: tuple[DirectionTextV1, ...] = ()
    regions: tuple[DirectionRegionV1, ...] = Field(min_length=1)


class DirectionPageDecisionV1(DomainModel):
    """Normalized, page-local creative body; the gateway keeps this typed."""

    schema_version: Literal[1] = 1
    page_number: PositiveInt
    panels: tuple[DirectionPanelDecisionV1, ...] = Field(min_length=1)


def _table(stage_input: StageInput, key: str) -> list[dict[str, object]]:
    values = stage_input.payload.get(key)
    if not isinstance(values, list):
        raise StageValidationError("schema_mismatch")
    table: list[dict[str, object]] = []
    for item in values:
        if not isinstance(item, dict):
            raise StageValidationError("schema_mismatch")
        table.append(dict(item))
    return table


def _beat_table(stage_input: StageInput) -> list[dict[str, object]]:
    return _table(stage_input, "beats")


def _text_table(stage_input: StageInput) -> list[dict[str, object]]:
    return _table(stage_input, "text")


def _subject_table(stage_input: StageInput) -> list[dict[str, object]]:
    return _table(stage_input, "subjects")


def _segment_table(stage_input: StageInput) -> list[dict[str, object]]:
    return _table(stage_input, "segments")


def _page_table(stage_input: StageInput) -> dict[str, object]:
    page = stage_input.payload.get("page")
    if not isinstance(page, dict):
        raise StageValidationError("schema_mismatch")
    return dict(page)


def _normalize_direction_page(
    draft: object, stage_input: StageInput
) -> DirectionPageDecisionV1:
    parsed = draft if isinstance(draft, DirectionPageDraftV1) else None
    if parsed is None:
        raise StageValidationError("contract_violation")
    page = _page_table(stage_input)
    page_number = page.get("n")
    if type(page_number) is not int or page_number < 1:
        raise StageValidationError("schema_mismatch")
    normalized = DirectionPageDecisionV1(
        page_number=page_number,
        panels=tuple(
            DirectionPanelDecisionV1(
                role=cast(Role, _domain_value(panel.r, _ROLE)),
                beat_aliases=panel.b,
                segment=panel.s,
                shot_scale=cast(ShotScale, _domain_value(panel.f, _SHOT)),
                camera_angle=cast(CameraAngle, _domain_value(panel.a, _ANGLE)),
                blocking=tuple(
                    DirectionBlockingV1(
                        subject_alias=row[0],
                        lane=cast(BlockingLane, _domain_value(row[1], _LANE)),
                        depth=cast(BlockingDepth, _domain_value(row[2], _DEPTH)),
                    )
                    for row in panel.c
                ),
                eyelines=tuple(
                    DirectionEyelineV1(
                        subject_alias=row[0],
                        look=cast(EyelineLook, _domain_value(row[1], _LOOK)),
                        target_alias=row[2],
                    )
                    for row in panel.e
                ),
                action_focus=panel.x,
                emotional_intent=panel.m,
                emphasis=cast(PanelEmphasis, _domain_value(panel.h, _EMPHASIS)),
                pacing=cast(PanelPacing, _domain_value(panel.p, _PACE)),
                incoming_transition=cast(IncomingTransition, _domain_value(panel.t, _TRANSITION)),
                axis=cast(AxisMode, _domain_value(panel.i, _AXIS)),
                turn_out=cast(TurnOut, _domain_value(panel.o, _TURN)),
                reveal=cast(RevealMode, _domain_value(panel.v, _REVEAL)),
                texts=tuple(
                    DirectionTextV1(text_alias=row[0], region=row[1]) for row in panel.l
                ),
                regions=tuple(
                    DirectionRegionV1(
                        kind=cast(RegionKind, _domain_value(row[0], _REGION)),
                        preference=cast(RegionPreference, _domain_value(row[1], _PREFERENCE)),
                    )
                    for row in panel.g
                ),
            )
            for panel in parsed.b
        ),
    )
    validate_direction_decision(normalized, stage_input)
    return normalized


def validate_direction_decision(
    decision: DirectionPageDecisionV1, stage_input: StageInput
) -> None:
    """Enforce coverage, text, subject, eyeline, axis, and reveal invariants."""

    beats = _beat_table(stage_input)
    texts = _text_table(stage_input)
    subjects = _subject_table(stage_input)
    segments = _segment_table(stage_input)
    page = _page_table(stage_input)
    beat_by_alias = _beat_index(beats)
    subject_by_alias = _subject_index(subjects)
    text_by_alias = _text_index(texts)
    segment_by_alias = _segment_index(segments)

    panels = decision.panels
    if len(panels) > 32:
        raise StageValidationError("schema_mismatch")
    primary = [panel for panel in panels if panel.role == "story"]
    if not primary:
        raise StageValidationError("beat_coverage")

    _validate_beat_coverage(panels, primary, beat_by_alias)
    beat_scenes, segment_scenes = _validate_segments(
        panels, beat_by_alias, segment_by_alias
    )
    _validate_text_allocations(primary, text_by_alias, beat_by_alias)
    _validate_subjects(panels, subject_by_alias, segment_by_alias)
    _validate_eyelines(panels)
    _validate_axes(panels, beat_scenes, segment_scenes)
    _validate_transitions(panels, page)
    _validate_turn_out(panels, page)
    _validate_reveal(panels, page)


def _beat_index(beats: list[dict[str, object]]) -> dict[int, dict[str, object]]:
    indexed: dict[int, dict[str, object]] = {}
    for beat in beats:
        alias = beat.get("a")
        if type(alias) is not int or alias < 1 or alias in indexed:
            raise StageValidationError("schema_mismatch")
        indexed[alias] = beat
    if sorted(indexed) != list(range(1, len(indexed) + 1)):
        raise StageValidationError("schema_mismatch")
    return indexed


def _subject_index(subjects: list[dict[str, object]]) -> dict[int, dict[str, object]]:
    indexed: dict[int, dict[str, object]] = {}
    for subject in subjects:
        alias = subject.get("a")
        if type(alias) is not int or alias < 1 or alias in indexed:
            raise StageValidationError("schema_mismatch")
        indexed[alias] = subject
    return indexed


def _text_index(texts: list[dict[str, object]]) -> dict[int, dict[str, object]]:
    indexed: dict[int, dict[str, object]] = {}
    for text in texts:
        alias = text.get("a")
        if type(alias) is not int or alias < 1 or alias in indexed:
            raise StageValidationError("schema_mismatch")
        indexed[alias] = text
    return indexed


def _segment_index(segments: list[dict[str, object]]) -> dict[int, dict[str, object]]:
    indexed: dict[int, dict[str, object]] = {}
    for segment in segments:
        alias = segment.get("a")
        if type(alias) is not int or alias < 1 or alias in indexed:
            raise StageValidationError("schema_mismatch")
        indexed[alias] = segment
    return indexed


def _validate_beat_coverage(
    panels: tuple[DirectionPanelDecisionV1, ...],
    primary: list[DirectionPanelDecisionV1],
    beats: dict[int, dict[str, object]],
) -> None:
    flattened: list[int] = []
    for panel in primary:
        if any(alias not in beats for alias in panel.beat_aliases):
            raise StageValidationError("beat_coverage")
        aliases = list(panel.beat_aliases)
        if aliases != list(range(aliases[0], aliases[0] + len(aliases))):
            raise StageValidationError("beat_order")
        flattened.extend(aliases)
    if flattened != list(range(1, len(beats) + 1)):
        raise StageValidationError("beat_coverage")

    primary_ids = {id(panel) for panel in primary}
    positions: list[int] = []
    for index, panel in enumerate(panels):
        if id(panel) in primary_ids:
            positions.extend(list(panel.beat_aliases))
            continue
        if len(panel.beat_aliases) != 1:
            raise StageValidationError("beat_coverage")
        alias = panel.beat_aliases[0]
        if alias not in beats:
            raise StageValidationError("beat_coverage")
        previous = next(
            (item for item in reversed(panels[:index]) if id(item) in primary_ids), None
        )
        following = next(
            (item for item in panels[index + 1 :] if id(item) in primary_ids), None
        )
        allowed = {
            candidate
            for candidate in (
                None if following is None else following.beat_aliases[0],
                None if previous is None else previous.beat_aliases[-1],
            )
            if candidate is not None
        }
        if alias not in allowed:
            raise StageValidationError("beat_coverage")
        if panel.texts:
            raise StageValidationError("text_coverage")
        if any(region.kind != "visual_focus" for region in panel.regions):
            raise StageValidationError("missing_text_region")
        positions.extend([alias])
    if positions != sorted(positions):
        raise StageValidationError("beat_order")


def _validate_segments(
    panels: tuple[DirectionPanelDecisionV1, ...],
    beats: dict[int, dict[str, object]],
    segments: dict[int, dict[str, object]],
) -> tuple[dict[int, set[str]], dict[int, str]]:
    beat_scenes: dict[int, set[str]] = {alias: set() for alias in beats}
    segment_scenes: dict[int, str] = {}
    for alias, segment in segments.items():
        beat_alias = segment.get("b")
        scene = segment.get("c")
        if type(beat_alias) is not int or beat_alias not in beats or type(scene) is not int:
            raise StageValidationError("schema_mismatch")
        beat_scenes[beat_alias].add(str(scene))
        segment_scenes[alias] = str(scene)
    for panel in panels:
        selected = segments.get(panel.segment)
        if selected is None:
            raise StageValidationError("beat_coverage")
        beat_alias = selected.get("b")
        scene = selected.get("c")
        if type(beat_alias) is not int or beat_alias not in panel.beat_aliases:
            raise StageValidationError("beat_coverage")
        for alias in panel.beat_aliases:
            if str(scene) not in beat_scenes.get(alias, set()):
                raise StageValidationError("beat_coverage")
        if len(panel.beat_aliases) > 1:
            continue
        if len(beat_scenes.get(beat_alias, set())) > 1 and panel.axis != "reset":
            raise StageValidationError("transition_contract")
    return beat_scenes, segment_scenes


def _validate_text_allocations(
    primary: list[DirectionPanelDecisionV1],
    texts: dict[int, dict[str, object]],
    beats: dict[int, dict[str, object]],
) -> None:
    used: dict[int, int] = {}
    flattened: list[int] = []
    for panel in primary:
        panel_events = {
            event_id
            for alias in panel.beat_aliases
            for event_id in _event_ids(beats[alias])
        }
        regions = list(panel.regions)
        if len(regions) > 32:
            raise StageValidationError("schema_mismatch")
        focus = [index for index, region in enumerate(regions) if region.kind == "visual_focus"]
        if len(focus) != 1:
            raise StageValidationError("missing_text_region")
        used_regions: set[int] = set()
        for text in panel.texts:
            source = texts.get(text.text_alias)
            if source is None:
                raise StageValidationError("text_coverage")
            if text.text_alias in used:
                raise StageValidationError("text_coverage")
            used[text.text_alias] = text.region
            event_id = source.get("e")
            kind = source.get("k")
            if type(event_id) is not int or event_id not in panel_events:
                raise StageValidationError("text_coverage")
            if text.region < 1 or text.region > len(regions):
                raise StageValidationError("missing_text_region")
            region = regions[text.region - 1]
            if region.kind != kind:
                raise StageValidationError("missing_text_region")
            if text.text_alias in flattened:
                raise StageValidationError("text_coverage")
            flattened.append(text.text_alias)
            used_regions.add(text.region)
        text_region_ordinals = {
            index + 1
            for index, region in enumerate(regions)
            if region.kind != "visual_focus"
        }
        if used_regions != text_region_ordinals:
            raise StageValidationError("missing_text_region")
    if flattened != sorted(texts):
        raise StageValidationError("text_coverage")
    if [source.get("e") for source in texts.values()] != sorted(
        source.get("e") for source in texts.values()  # type: ignore[type-var]
    ):
        raise StageValidationError("text_coverage")


def _event_ids(beat: dict[str, object]) -> list[int]:
    values = beat.get("e")
    if not isinstance(values, list) or not all(type(value) is int for value in values):
        raise StageValidationError("schema_mismatch")
    return [int(value) for value in values]


def _segment_scope(
    segment: dict[str, object],
) -> set[int]:
    values = segment.get("u")
    if not isinstance(values, list):
        raise StageValidationError("schema_mismatch")
    return {int(value) for value in values}


def _validate_subjects(
    panels: tuple[DirectionPanelDecisionV1, ...],
    subjects: dict[int, dict[str, object]],
    segments: dict[int, dict[str, object]],
) -> None:
    for panel in panels:
        selected = segments.get(panel.segment)
        if selected is None:
            raise StageValidationError("beat_coverage")
        scope = _segment_scope(selected)
        for item in panel.blocking:
            if (
                item.subject_alias not in subjects
                or item.subject_alias not in scope
                or subjects[item.subject_alias].get("k") != "character"
            ):
                raise StageValidationError("character_reference")
        for look in panel.eyelines:
            if (
                look.subject_alias not in subjects
                or look.subject_alias not in scope
                or subjects[look.subject_alias].get("k") != "character"
            ):
                raise StageValidationError("character_reference")
            if look.target_alias is not None and (
                look.target_alias not in subjects
                or look.target_alias not in scope
                or subjects[look.target_alias].get("k") != "character"
            ):
                raise StageValidationError("character_reference")


def _validate_eyelines(panels: tuple[DirectionPanelDecisionV1, ...]) -> None:
    for panel in panels:
        blocking: dict[int, DirectionBlockingV1] = {}
        for item in panel.blocking:
            if item.subject_alias in blocking:
                raise StageValidationError("character_reference")
            blocking[item.subject_alias] = item
        lookers: set[int] = set()
        for look in panel.eyelines:
            if look.subject_alias not in blocking or look.subject_alias in lookers:
                raise StageValidationError("contradictory_eyeline")
            lookers.add(look.subject_alias)
            if look.target_alias == look.subject_alias:
                raise StageValidationError("contradictory_eyeline")
            if look.look == "averted":
                if look.target_alias is not None:
                    raise StageValidationError("contradictory_eyeline")
                continue
            if look.target_alias is None:
                if look.look != "offscreen":
                    raise StageValidationError("contradictory_eyeline")
                continue
            target = blocking.get(look.target_alias)
            if target is None:
                raise StageValidationError("contradictory_eyeline")
            if look.look == "offscreen":
                if target.lane != "offscreen":
                    raise StageValidationError("contradictory_eyeline")
                continue
            expected = _lane_look(blocking[look.subject_alias].lane, target.lane)
            if look.look != expected:
                raise StageValidationError("contradictory_eyeline")
        for subject_alias in blocking:
            if subject_alias not in lookers:
                raise StageValidationError("contradictory_eyeline")


def _lane_look(looker: BlockingLane, target: BlockingLane) -> EyelineLook:
    order = {"left": 0, "center": 1, "right": 2}
    if looker not in order or target not in order:
        return "offscreen"
    if order[target] < order[looker]:
        return "left"
    if order[target] > order[looker]:
        return "right"
    return "center"


def _visible_pairs(panel: DirectionPanelDecisionV1) -> dict[tuple[int, int], int]:
    order = {"left": 0, "center": 1, "right": 2}
    lanes = {
        item.subject_alias: order[item.lane]
        for item in panel.blocking
        if item.lane in order
    }
    keys = sorted(lanes)
    pairs: dict[tuple[int, int], int] = {}
    for index, left in enumerate(keys):
        for right in keys[index + 1 :]:
            difference = lanes[left] - lanes[right]
            if difference == 0:
                continue
            pairs[(left, right)] = 1 if difference < 0 else -1
    return pairs


def _validate_axes(
    panels: tuple[DirectionPanelDecisionV1, ...],
    beat_scenes: dict[int, set[str]],
    segment_scenes: dict[int, str],
) -> None:
    baseline: dict[tuple[int, int], int] = {}
    previous: DirectionPanelDecisionV1 | None = None
    previous_scene: str | None = None
    for panel in panels:
        scenes = beat_scenes.get(panel.beat_aliases[0], set())
        selected_scene = segment_scenes.get(panel.segment)
        cross_scene_singleton = (
            len(panel.beat_aliases) == 1 and len(scenes) > 1
        )
        scene_cut = (
            previous is None
            or selected_scene != previous_scene
            or panel.incoming_transition in ("start", "page_turn", "scene")
        )
        if scene_cut or cross_scene_singleton:
            baseline.clear()
        if panel.axis == "neutral":
            baseline.clear()
        elif panel.axis == "reset":
            if not scene_cut and (previous is None or previous.axis != "neutral"):
                raise StageValidationError("transition_contract")
            baseline.clear()
        else:
            if scene_cut and panel.axis != "establish":
                raise StageValidationError("transition_contract")
            current = _visible_pairs(panel)
            for pair, sign in current.items():
                known = baseline.get(pair)
                if known is not None and known != sign:
                    raise StageValidationError("contradictory_eyeline")
            baseline.update(current)
        if cross_scene_singleton:
            baseline.clear()
        previous = panel
        previous_scene = selected_scene


def _validate_transitions(
    panels: tuple[DirectionPanelDecisionV1, ...], page: dict[str, object]
) -> None:
    page_number = page.get("n")
    if type(page_number) is not int or page_number < 1:
        raise StageValidationError("schema_mismatch")
    expected = "start" if page_number == 1 else "page_turn"
    if panels[0].incoming_transition != expected:
        raise StageValidationError("transition_contract")
    for panel in panels[1:]:
        if panel.incoming_transition in ("start", "page_turn"):
            raise StageValidationError("transition_contract")


def _validate_turn_out(
    panels: tuple[DirectionPanelDecisionV1, ...], page: dict[str, object]
) -> None:
    number = page.get("n")
    count = page.get("c")
    if type(number) is not int or type(count) is not int:
        raise StageValidationError("schema_mismatch")
    for index, panel in enumerate(panels):
        if panel.turn_out == "none":
            continue
        if number >= count or index != len(panels) - 1:
            raise StageValidationError("transition_contract")


def _validate_reveal(
    panels: tuple[DirectionPanelDecisionV1, ...], page: dict[str, object]
) -> None:
    reveal = page.get("r")
    if reveal is None:
        raise StageValidationError("schema_mismatch")
    if not isinstance(reveal, list):
        raise StageValidationError("schema_mismatch")
    revealing = [panel for panel in panels if panel.reveal == "reveal"]
    if reveal:
        if len(revealing) != 1 or panels[0].reveal != "reveal" or panels[0].role != "story":
            raise StageValidationError("transition_contract")
    elif revealing:
        raise StageValidationError("transition_contract")


def _validate_normalized_direction_page(
    output: object, stage_input: StageInput
) -> None:
    if not isinstance(output, DirectionPageDecisionV1):
        raise StageValidationError("contract_violation")
    try:
        validate_direction_decision(output, stage_input)
    except StageValidationError:
        raise
    except Exception:
        raise StageValidationError("schema_mismatch") from None


_SYSTEM_PROMPT = (
    "You are a manga panel director. Return one JSON object {\"b\":[panel]} using "
    "the schema's short keys and codes. Combine adjacent compatible beats to "
    "compress pacing and vary framing deliberately. Cover every beat exactly once "
    "in RTL order with contiguous ranges. Each panel names one depicted segment (s) "
    "belonging to a covered beat and stages only characters visible in that "
    "segment. Every blocked character needs exactly one eyeline; a named target "
    "needs its own blocking entry and must match left/center/right lane order; an "
    "offscreen target needs an offscreen look; averted looks have no target. Keep "
    "the established axis across a page unless a scene cut, a neutral panel "
    "followed by reset, or a cross-scene beat changes it. Allocate every text alias "
    "exactly once on a story panel containing its event to its matching region. "
    "Reserve one visual_focus region per panel. Silent/reaction panels echo one "
    "adjacent story beat and reserve only visual_focus. Positional rows: "
    "c=[subject,lane,depth], e=[subject,look,target|null], g=[region,preference], "
    "l=[text,region]; lane l|c|r|o, depth f|m|b, look l|c|r|o|a, "
    "region f|d|c|s, preference a|u|l|e|t. Return only the JSON object."
)

_PANEL_PROPERTIES = {
    "b": {"type": "array", "items": {"type": "integer"}},
    "s": {"type": "integer"},
    "r": {"enum": ["s", "i", "r"]},
    "f": {"enum": ["e", "w", "m", "c", "x", "d"]},
    "a": {"enum": ["e", "h", "l", "o", "s", "b"]},
    "c": {"type": "array", "items": {"type": "array"}},
    "e": {"type": "array", "items": {"type": "array"}},
    "x": {"type": "string"},
    "m": {"type": "string"},
    "h": {"enum": ["l", "n", "h"]},
    "p": {"enum": ["q", "s", "h"]},
    "t": {"enum": ["s", "m", "a", "u", "c", "p"]},
    "i": {"enum": ["e", "m", "r", "n"]},
    "o": {"enum": ["n", "h", "t"]},
    "v": {"enum": ["n", "r"]},
    "g": {"type": "array", "items": {"type": "array"}},
    "l": {"type": "array", "items": {"type": "array"}},
}

_DIRECTION_SCHEMA = (
    json.dumps(
        {"properties": {"schema_version": {"const": 1}, "b": {"type": "array", "items": {"properties": _PANEL_PROPERTIES}}}},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    + b"\n"
)


PANEL_DIRECTION_SPEC = StageSpec(
    stage="direction",
    template_version="panel-direction-v2",
    draft_model=DirectionPageDraftV1,
    output_model=DirectionPageDecisionV1,
    system_prompt=_SYSTEM_PROMPT,
    normalize=_normalize_direction_page,
    validate_normalized=_validate_normalized_direction_page,
    schema_bytes=_DIRECTION_SCHEMA,
)


__all__ = [
    "DirectionBlockingV1",
    "DirectionEyelineV1",
    "DirectionPageDecisionV1",
    "DirectionPageDraftV1",
    "DirectionPanelDecisionV1",
    "DirectionPanelDraftV1",
    "DirectionRegionV1",
    "DirectionTextV1",
    "PANEL_DIRECTION_SPEC",
    "validate_direction_decision",
]
