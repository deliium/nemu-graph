"""Creative panel-direction stage: alias-only replies normalized deterministically.

The model chooses beat grouping, shot language, blocking, eyelines, emphasis,
pace, and semantic text regions. Source-owned references (the depicted segment
and text bindings) are derived from verified page evidence unless a legacy reply
supplies them explicitly. The model never sees or returns identifiers, exact
dialogue, design references, geometry, or prompts. Every alias is rebased onto
verified page evidence by the service layer after this contract accepts it. The
wire schema uses short keys and positional rows to fit the default generation
budget; the typed validator remains authoritative.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Annotated, Literal, cast

from pydantic import Field, model_validator
from pydantic.json_schema import SkipJsonSchema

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
    canonical_json_bytes,
)

_LOGGER = logging.getLogger("nemu_graph.generation.panel_direction_stages")

LocalAlias = Annotated[int, Field(strict=True, ge=1)]

# Wire codes are the authoritative JSON enum. Both the compact short code and
# the domain spelling are accepted so a model that follows either representation
# remains valid; ``_domain_value`` maps both onto the domain literal.
WireRole = Literal["s", "i", "r", "story", "silent", "reaction"]
WireShot = Literal[
    "e",
    "w",
    "m",
    "c",
    "x",
    "d",
    "establishing",
    "wide",
    "medium",
    "close",
    "extreme_close",
    "detail",
]
WireAngle = Literal[
    "e",
    "h",
    "l",
    "o",
    "s",
    "b",
    "eye_level",
    "high",
    "low",
    "overhead",
    "over_shoulder",
    "oblique",
]
WireLane = Literal["l", "c", "r", "o", "left", "center", "right", "offscreen"]
WireDepth = Literal["f", "m", "b", "foreground", "middle", "background"]
WireLook = Literal["l", "c", "r", "o", "a", "left", "center", "right", "offscreen", "averted"]
WireEmphasis = Literal["l", "n", "h", "low", "normal", "high"]
WirePacing = Literal["q", "s", "h", "quick", "steady", "hold"]
WireTransition = Literal[
    "s",
    "m",
    "a",
    "u",
    "c",
    "p",
    "start",
    "moment",
    "action",
    "subject",
    "scene",
    "aspect",
    "page_turn",
]
WireAxis = Literal["e", "m", "r", "n", "establish", "maintain", "reset", "neutral"]
WireTurnOut = Literal["n", "h", "t", "none", "hold", "tease"]
WireReveal = Literal["n", "r", "none", "reveal"]
WirePreference = Literal["a", "u", "l", "e", "t", "any", "upper", "lower", "leading", "trailing"]


def _codes(short: dict[str, str], names: tuple[str, ...]) -> dict[str, str]:
    mapping = {value: value for value in names}
    mapping.update(short)
    return mapping


_ROLE = _codes({"s": "story", "i": "silent", "r": "reaction"}, ("story", "silent", "reaction"))
_SHOT = _codes(
    {
        "e": "establishing",
        "w": "wide",
        "m": "medium",
        "c": "close",
        "x": "extreme_close",
        "d": "detail",
    },
    ("establishing", "wide", "medium", "close", "extreme_close", "detail"),
)
_ANGLE = _codes(
    {
        "e": "eye_level",
        "h": "high",
        "l": "low",
        "o": "overhead",
        "s": "over_shoulder",
        "b": "oblique",
    },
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
    # ``s``, ``v``, and ``l`` are source-owned references. They remain accepted
    # for compatibility with already-recorded replies but are hidden from the
    # advertised schema; normalization derives them from verified page evidence.
    s: Annotated[LocalAlias | None, SkipJsonSchema()] = None
    r: WireRole
    f: WireShot
    a: WireAngle
    c: tuple[tuple[LocalAlias, WireLane, WireDepth], ...] = ()
    e: tuple[tuple[LocalAlias, WireLook, LocalAlias | None], ...] = ()
    x: NonBlankText
    m: NonBlankText
    h: WireEmphasis
    p: WirePacing
    # Page position owns the opening transition and the default axis baseline.
    # Later-panel transitions and deliberate axis resets remain creative.
    t: WireTransition | None = None
    i: WireAxis | None = None
    o: WireTurnOut = "n"
    v: Annotated[WireReveal | None, SkipJsonSchema()] = None
    # A compact placement hint: one preference per derived region, starting
    # with the visual-focus region. Region kinds, counts, and text bindings are
    # derived from the verified beat grouping and text ledger.
    g: tuple[WirePreference, ...] = Field(default=(), max_length=32)
    l: Annotated[  # noqa: E741
        tuple[tuple[LocalAlias, LocalAlias], ...], SkipJsonSchema()
    ] = ()

    @model_validator(mode="after")
    def _aliases_are_unique(self) -> DirectionPanelDraftV1:
        # Grouping is a set decision. The wire order inside one group is
        # canonicalized by normalization, so only duplicate references are a
        # schema error here.
        if len(set(self.b)) != len(self.b):
            raise ValueError("panel: beat_alias_duplicate")
        return self


class DirectionPageDraftV1(DomainModel):
    schema_version: Literal[1]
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


def _text_evidence_indexes(
    stage_input: StageInput,
) -> tuple[dict[int, list[int]], dict[int, str]]:
    """Index text aliases by event and by alias without exposing their payload."""

    by_alias = _text_index(_text_table(stage_input))
    by_event: dict[int, list[int]] = {}
    kinds: dict[int, str] = {}
    for alias, source in by_alias.items():
        event_id = source.get("e")
        kind = source.get("k")
        if type(event_id) is not int or not isinstance(kind, str):
            continue
        by_event.setdefault(event_id, []).append(alias)
        kinds[alias] = kind
    return by_event, kinds


def _panel_events(
    panel: DirectionPanelDraftV1,
    beats: dict[int, dict[str, object]],
) -> set[int] | None:
    events: set[int] = set()
    for alias in panel.b:
        beat = beats.get(alias)
        if beat is None:
            return None
        values = beat.get("e")
        if not isinstance(values, list) or not all(type(value) is int for value in values):
            return None
        events.update(int(value) for value in values)
    return events


def _canonical_panel(panel: DirectionPanelDraftV1) -> DirectionPanelDraftV1:
    """Canonicalize a group's beat references without changing its membership."""

    ordered = tuple(sorted(panel.b))
    if ordered == panel.b:
        return panel
    return panel.model_copy(update={"b": ordered})


def _expected_text_aliases(
    events: set[int],
    text_by_event: dict[int, list[int]],
) -> list[int]:
    """Return the page-local text aliases owned by the panel's event set."""

    return sorted({alias for event_id in events for alias in text_by_event.get(event_id, ())})


_HEADING_LINE = re.compile(r"^#{1,6}\s")


def _heading_only_beat(beat: Mapping[str, object]) -> bool:
    """Return true when a beat carries scene-title metadata but no visual prose.

    Story-plan headings become real event anchors, but they are not dialogue or
    action. A small model may omit them or stage them as a title panel. We treat
    them as structural so coverage can be repaired deterministically.
    """

    excerpt = beat.get("x")
    if not isinstance(excerpt, str):
        return False
    lines = [line.strip() for line in excerpt.splitlines() if line.strip()]
    return bool(lines) and all(_HEADING_LINE.match(line) is not None for line in lines)


def _panel_common_scenes(
    panel: DirectionPanelDraftV1,
    beat_scenes: Mapping[int, set[str]],
) -> set[str]:
    if not panel.b:
        return set()
    common = set(beat_scenes.get(panel.b[0], set()))
    for alias in panel.b[1:]:
        common.intersection_update(beat_scenes.get(alias, set()))
    return common


def _repair_heading_coverage(
    panels: list[DirectionPanelDraftV1],
    beats: dict[int, dict[str, object]],
    beat_scenes: Mapping[int, set[str]],
) -> list[DirectionPanelDraftV1]:
    """Attach omitted heading-only beats to the nearest compatible story panel.

    Headings are not visual story prose. Without this repair a compliant small
    model that narrates only the visible prose fails ``beat_coverage`` for a
    scene title. Non-heading beats are never repaired and still fail closed.
    """

    heading_aliases = {alias for alias, beat in beats.items() if _heading_only_beat(beat)}
    if not heading_aliases:
        return panels
    story_indexes = [index for index, panel in enumerate(panels) if _ROLE[panel.r] == "story"]
    if not story_indexes:
        return panels
    covered = {alias for index in story_indexes for alias in panels[index].b}
    additions: dict[int, list[int]] = {}
    for alias in sorted(heading_aliases - covered):
        heading_scenes = beat_scenes.get(alias, set())
        following = next(
            (index for index in story_indexes if min(panels[index].b) > alias),
            None,
        )
        straddling = next(
            (
                index
                for index in story_indexes
                if min(panels[index].b) < alias < max(panels[index].b)
            ),
            None,
        )
        preceding = next(
            (index for index in reversed(story_indexes) if max(panels[index].b) < alias),
            None,
        )
        target: int | None = None
        for candidate in (straddling, following, preceding):
            if candidate is None:
                continue
            if heading_scenes & _panel_common_scenes(panels[candidate], beat_scenes):
                target = candidate
                break
        if target is None:
            target = next(
                (
                    candidate
                    for candidate in (straddling, following, preceding)
                    if candidate is not None
                ),
                None,
            )
        if target is not None:
            additions.setdefault(target, []).append(alias)
    if not additions:
        return panels
    repaired = list(panels)
    for index, extra in additions.items():
        group = tuple(sorted((*panels[index].b, *extra)))
        repaired[index] = panels[index].model_copy(update={"b": group})
        _LOGGER.debug(
            "direction heading coverage repaired",
            extra={
                "event": "direction_heading_coverage_repaired",
                "panel_index": index,
                "added_aliases": extra,
            },
        )
    return repaired


def _repair_heading_supplementals(
    panels: list[DirectionPanelDraftV1],
    beats: Mapping[int, dict[str, object]],
) -> list[DirectionPanelDraftV1]:
    """Keep heading-only supplemental echoes adjacent to the repaired story group."""

    heading_aliases = {alias for alias, beat in beats.items() if _heading_only_beat(beat)}
    if not heading_aliases:
        return panels
    story_ids = {index for index, panel in enumerate(panels) if _ROLE[panel.r] == "story"}
    repaired = list(panels)
    for index, panel in enumerate(panels):
        if index in story_ids or len(panel.b) != 1:
            continue
        alias = panel.b[0]
        if alias not in heading_aliases:
            continue
        previous = next(
            (repaired[position] for position in reversed(range(index)) if position in story_ids),
            None,
        )
        following = next(
            (
                repaired[position]
                for position in range(index + 1, len(panels))
                if position in story_ids
            ),
            None,
        )
        allowed = {
            candidate
            for candidate in (
                None if following is None else following.b[0],
                None if previous is None else previous.b[-1],
            )
            if candidate is not None
        }
        if alias in allowed or not allowed:
            continue
        if following is not None:
            replacement = following.b[0]
        elif previous is not None:
            replacement = previous.b[-1]
        else:
            continue
        repaired[index] = panel.model_copy(update={"b": (replacement,)})
        _LOGGER.debug(
            "direction heading supplemental normalized",
            extra={
                "event": "direction_heading_supplemental_normalized",
                "panel_index": index,
                "replacement_alias": replacement,
            },
        )
    return repaired


def _beat_scene_sets(segments: dict[int, dict[str, object]]) -> dict[int, set[str]]:
    scenes: dict[int, set[str]] = {}
    for segment in segments.values():
        beat_alias = segment.get("b")
        scene = segment.get("c")
        if type(beat_alias) is not int or type(scene) is not int:
            raise StageValidationError("schema_mismatch")
        scenes.setdefault(beat_alias, set()).add(str(scene))
    return scenes


def _derive_segment_alias(
    panel: DirectionPanelDraftV1,
    *,
    panel_index: int,
    segments: dict[int, dict[str, object]],
    beat_scenes: dict[int, set[str]],
) -> int:
    """Resolve the depicted capture that is implied by the beat grouping."""

    candidates: list[int] = []
    for alias, segment in segments.items():
        beat_alias = segment.get("b")
        scene = segment.get("c")
        if type(beat_alias) is not int or type(scene) is not int:
            continue
        if beat_alias not in panel.b:
            continue
        if any(str(scene) not in beat_scenes.get(beat, set()) for beat in panel.b):
            continue
        candidates.append(alias)
    if not candidates:
        raise StageValidationError(
            "segment_binding",
            error_category="missing_segment",
            invariant="segment.binding",
            panel_index=panel_index,
            expected="a segment whose scene covers every beat in b",
            expected_beat_range=(min(panel.b), max(panel.b)),
            actual_beat_aliases=panel.b,
        )
    referenced = {row[0] for row in panel.c}
    referenced.update(row[0] for row in panel.e)
    referenced.update(row[2] for row in panel.e if row[2] is not None)
    if referenced:
        matching: list[int] = []
        for alias in candidates:
            scope = segments[alias].get("u")
            values = (
                {value for value in scope if type(value) is int}
                if isinstance(scope, list)
                else set()
            )
            if referenced.issubset(values):
                matching.append(alias)
        if matching:
            return min(matching)
    return min(candidates)


def _transition_error(
    category: str,
    *,
    invariant: str,
    page_number: int,
    panel_index: int,
    expected: str,
    actual: str | None = None,
) -> StageValidationError:
    return StageValidationError(
        "transition_contract",
        error_category=category,
        invariant=invariant,
        page_number=page_number,
        panel_index=panel_index,
        expected=expected,
        actual=actual,
    )


def _segment_scene_index(segments: Mapping[int, dict[str, object]]) -> dict[int, str]:
    scenes: dict[int, str] = {}
    for alias, segment in segments.items():
        scene = segment.get("c")
        if type(scene) is not int:
            raise StageValidationError("schema_mismatch")
        scenes[alias] = str(scene)
    return scenes


def _derive_regions(
    panel: DirectionPanelDraftV1,
    *,
    events: set[int],
    story: bool,
    text_by_event: Mapping[int, list[int]],
    text_kind: Mapping[int, str],
) -> tuple[tuple[DirectionRegionV1, ...], tuple[DirectionTextV1, ...]]:
    """Derive region kinds/count and text bindings from verified source evidence.

    The model may only suggest placement preferences positionally. Region kinds,
    region count, and every text allocation are source-owned.
    """

    aliases = _expected_text_aliases(events, dict(text_by_event)) if story else []
    kinds: list[RegionKind] = ["visual_focus"]
    for alias in aliases:
        kind = text_kind.get(alias)
        if kind not in ("dialogue", "caption", "sfx"):
            raise StageValidationError("schema_mismatch")
        kinds.append(cast(RegionKind, kind))
    preferences = [_PREFERENCE[value] for value in panel.g]
    while len(preferences) < len(kinds):
        preferences.append("any")
    regions = tuple(
        DirectionRegionV1(
            kind=kind,
            preference=cast(RegionPreference, preferences[index]),
        )
        for index, kind in enumerate(kinds)
    )
    texts = tuple(
        DirectionTextV1(text_alias=alias, region=index + 2) for index, alias in enumerate(aliases)
    )
    if len(panel.g) > len(kinds):
        _LOGGER.debug(
            "direction region preferences truncated",
            extra={
                "event": "direction_region_preferences_truncated",
                "provided": len(panel.g),
                "derived": len(kinds),
            },
        )
    return regions, texts


def _derive_eyelines(
    panel: DirectionPanelDraftV1,
    lanes: Mapping[int, BlockingLane],
) -> tuple[DirectionEyelineV1, ...]:
    """Normalize gaze; a named target makes the look mechanically determined."""

    rows: list[DirectionEyelineV1] = []
    for row in panel.e:
        subject_alias, raw_look, target_alias = row
        look = cast(EyelineLook, _domain_value(raw_look, _LOOK))
        if target_alias is not None:
            subject_lane = lanes.get(subject_alias)
            target_lane = lanes.get(target_alias)
            if subject_lane is not None and target_lane is not None:
                look = _lane_look(subject_lane, target_lane)
        rows.append(
            DirectionEyelineV1(
                subject_alias=subject_alias,
                look=look,
                target_alias=target_alias,
            )
        )
    return tuple(rows)


def _normalize_direction_page(draft: object, stage_input: StageInput) -> DirectionPageDecisionV1:
    parsed = draft if isinstance(draft, DirectionPageDraftV1) else None
    if parsed is None:
        raise StageValidationError("contract_violation")
    page = _page_table(stage_input)
    page_number = page.get("n")
    page_count = page.get("c")
    reveal_events = page.get("r")
    if (
        type(page_number) is not int
        or page_number < 1
        or type(page_count) is not int
        or page_count < page_number
        or not isinstance(reveal_events, list)
    ):
        raise StageValidationError("schema_mismatch")
    beats = _beat_index(_beat_table(stage_input))
    segments = _segment_index(_segment_table(stage_input))
    segment_scenes = _segment_scene_index(segments)
    beat_scenes = _beat_scene_sets(segments)
    text_by_event, text_kind = _text_evidence_indexes(stage_input)
    expected_range = (1, len(beats)) if beats else (1, 0)
    canonical = [_canonical_panel(panel) for panel in parsed.b]
    for panel_index, panel in enumerate(canonical):
        unknown = [alias for alias in panel.b if alias not in beats]
        if unknown:
            raise _coverage_error(
                "unknown_beat",
                invariant="beat.coverage.known_aliases",
                panel_index=panel_index,
                expected="aliases from the page beat table",
                expected_beat_range=expected_range,
                actual_beat_aliases=panel.b,
            )
    canonical = _repair_heading_coverage(canonical, beats, beat_scenes)
    canonical = _repair_heading_supplementals(canonical, beats)
    segment_aliases = [
        _derive_segment_alias(
            panel,
            panel_index=panel_index,
            segments=segments,
            beat_scenes=beat_scenes,
        )
        for panel_index, panel in enumerate(canonical)
    ]
    has_reveal = bool(reveal_events)
    if has_reveal and _ROLE[canonical[0].r] != "story":
        raise _transition_error(
            "reveal_placement",
            invariant="reveal.first_story_panel",
            page_number=page_number,
            panel_index=0,
            expected="the first panel must be a story panel when the page reveals",
            actual=_ROLE[canonical[0].r],
        )
    panels_out: list[DirectionPanelDecisionV1] = []
    previous_scene: str | None = None
    for panel_index, panel in enumerate(canonical):
        role = cast(Role, _domain_value(panel.r, _ROLE))
        story = role == "story"
        events = _panel_events(panel, beats)
        if events is None:
            raise StageValidationError("schema_mismatch")
        segment_alias = segment_aliases[panel_index]
        selected_scene = segment_scenes[segment_alias]
        cross_scene_singleton = len(panel.b) == 1 and len(beat_scenes.get(panel.b[0], set())) > 1
        scene_changed = previous_scene is not None and selected_scene != previous_scene
        explicit_transition = None if panel.t is None else _domain_value(panel.t, _TRANSITION)
        if panel_index == 0:
            incoming = "start" if page_number == 1 else "page_turn"
        elif explicit_transition is None or explicit_transition in ("start", "page_turn"):
            incoming = "scene" if scene_changed else "moment"
        else:
            incoming = explicit_transition
        explicit_axis = None if panel.i is None else _domain_value(panel.i, _AXIS)
        if explicit_axis is not None:
            axis = explicit_axis
        elif cross_scene_singleton:
            axis = "reset"
        elif panel_index == 0:
            axis = "establish"
        elif scene_changed or incoming in ("scene", "start", "page_turn"):
            axis = "establish"
        else:
            axis = "maintain"
        turn_out = cast(TurnOut, _domain_value(panel.o, _TURN))
        if turn_out != "none" and (page_number >= page_count or panel_index != len(canonical) - 1):
            raise _transition_error(
                "turn_out_placement",
                invariant="turn_out.page_end",
                page_number=page_number,
                panel_index=panel_index,
                expected="turn_out only on the last panel of a non-final page",
                actual=turn_out,
            )
        reveal: RevealMode = "reveal" if has_reveal and panel_index == 0 else "none"
        regions, texts = _derive_regions(
            panel,
            events=events,
            story=story,
            text_by_event=text_by_event,
            text_kind=text_kind,
        )
        blocking = tuple(
            DirectionBlockingV1(
                subject_alias=row[0],
                lane=cast(BlockingLane, _domain_value(row[1], _LANE)),
                depth=cast(BlockingDepth, _domain_value(row[2], _DEPTH)),
            )
            for row in panel.c
        )
        lanes = {item.subject_alias: item.lane for item in blocking}
        panels_out.append(
            DirectionPanelDecisionV1(
                role=role,
                beat_aliases=panel.b,
                segment=segment_alias,
                shot_scale=cast(ShotScale, _domain_value(panel.f, _SHOT)),
                camera_angle=cast(CameraAngle, _domain_value(panel.a, _ANGLE)),
                blocking=blocking,
                eyelines=_derive_eyelines(panel, lanes),
                action_focus=panel.x,
                emotional_intent=panel.m,
                emphasis=cast(PanelEmphasis, _domain_value(panel.h, _EMPHASIS)),
                pacing=cast(PanelPacing, _domain_value(panel.p, _PACE)),
                incoming_transition=cast(IncomingTransition, incoming),
                axis=cast(AxisMode, axis),
                turn_out=turn_out,
                reveal=reveal,
                texts=texts,
                regions=regions,
            )
        )
        previous_scene = selected_scene
    normalized = DirectionPageDecisionV1(page_number=page_number, panels=tuple(panels_out))
    validate_direction_decision(normalized, stage_input)
    return normalized


def validate_direction_decision(decision: DirectionPageDecisionV1, stage_input: StageInput) -> None:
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
    page_number = page.get("n")
    if type(page_number) is not int or page_number < 1:
        raise StageValidationError("schema_mismatch")
    primary = [panel for panel in panels if panel.role == "story"]
    _validate_beat_coverage(panels, primary, beat_by_alias)
    beat_scenes, segment_scenes = _validate_segments(
        panels,
        beat_by_alias,
        segment_by_alias,
        page_number=page_number,
    )
    _validate_text_allocations(panels, text_by_alias, beat_by_alias)
    _validate_subjects(
        panels,
        subject_by_alias,
        segment_by_alias,
        page_number=page_number,
    )
    _validate_eyelines(panels, page_number=page_number)
    _validate_axes(panels, beat_scenes, segment_scenes, page_number=page_number)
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


def _decision_panel_event_ids(
    panel: DirectionPanelDecisionV1,
    beats: dict[int, dict[str, object]],
) -> tuple[int, ...]:
    return tuple(
        sorted({event_id for alias in panel.beat_aliases for event_id in _event_ids(beats[alias])})
    )


def _text_region_error(
    category: str,
    *,
    panel_index: int,
    expected: str,
    event_ids: tuple[int, ...] = (),
    region_ordinal: int | None = None,
    text_alias: int | None = None,
) -> StageValidationError:
    """Build a safe diagnostic without raw text, prompts, or reply payloads."""

    field_path = f"panels[{panel_index}].regions"
    if region_ordinal is not None:
        field_path += f"[{region_ordinal - 1}]"
    return StageValidationError(
        "missing_text_region",
        event_ids=event_ids,
        field_path=field_path,
        error_category=category,
        expected=expected,
        panel_index=panel_index,
        region_ordinal=region_ordinal,
        text_alias=text_alias,
    )


def _coverage_error(
    category: str,
    *,
    invariant: str,
    validation_class: str = "beat_coverage",
    panel_index: int | None = None,
    expected: str | None = None,
    expected_beat_range: tuple[int, int] | None = None,
    actual_beat_aliases: tuple[int, ...] | None = None,
    segment_alias: int | None = None,
    scene_alias: int | None = None,
) -> StageValidationError:
    """Build a structural coverage diagnostic with alias-level evidence."""

    return StageValidationError(
        validation_class,
        error_category=category,
        expected=expected,
        invariant=invariant,
        panel_index=panel_index,
        expected_beat_range=expected_beat_range,
        actual_beat_aliases=actual_beat_aliases,
        segment_alias=segment_alias,
        scene_alias=scene_alias,
    )


def _segment_error(
    category: str,
    *,
    panel_index: int,
    segment_alias: int,
    actual_beat_aliases: tuple[int, ...],
    expected: str,
    scene_alias: int | None = None,
) -> StageValidationError:
    return _coverage_error(
        category,
        invariant="segment.binding",
        validation_class="segment_binding",
        panel_index=panel_index,
        expected=expected,
        expected_beat_range=(min(actual_beat_aliases), max(actual_beat_aliases)),
        actual_beat_aliases=actual_beat_aliases,
        segment_alias=segment_alias,
        scene_alias=scene_alias,
    )


def _validate_beat_coverage(
    panels: tuple[DirectionPanelDecisionV1, ...],
    primary: list[DirectionPanelDecisionV1],
    beats: dict[int, dict[str, object]],
) -> None:
    expected_all = list(range(1, len(beats) + 1))
    expected_range = (1, len(beats)) if beats else (1, 0)
    if not primary:
        raise _coverage_error(
            "no_story_panel",
            invariant="beat.coverage.story_required",
            expected="at least one story panel",
            expected_beat_range=expected_range,
            actual_beat_aliases=(),
        )

    flattened: list[int] = []
    for panel_index, panel in enumerate(primary):
        aliases = list(panel.beat_aliases)
        if any(alias not in beats for alias in aliases):
            raise _coverage_error(
                "unknown_beat",
                invariant="beat.coverage.known_aliases",
                panel_index=panel_index,
                expected="aliases from the page beat table",
                expected_beat_range=expected_range,
                actual_beat_aliases=tuple(aliases),
            )
        if aliases != list(range(aliases[0], aliases[0] + len(aliases))):
            raise _coverage_error(
                "non_contiguous_group",
                invariant="beat.coverage.contiguous_group",
                validation_class="beat_order",
                panel_index=panel_index,
                expected="contiguous ascending beat aliases",
                expected_beat_range=expected_range,
                actual_beat_aliases=tuple(aliases),
            )
        flattened.extend(aliases)

    if flattened != expected_all:
        counts = {alias: flattened.count(alias) for alias in set(flattened)}
        missing = sorted(set(expected_all) - set(flattened))
        duplicates = sorted(alias for alias, count in counts.items() if count > 1)
        if missing and duplicates:
            category = "coverage_mismatch"
        elif missing:
            category = "missing_beats"
        elif duplicates:
            category = "duplicate_beats"
        else:
            category = "out_of_order_beats"
        offending_index: int | None = None
        position = 0
        for panel_index, panel in enumerate(primary):
            for alias in panel.beat_aliases:
                if position >= len(expected_all) or alias != expected_all[position]:
                    offending_index = panel_index
                    break
                position += 1
            if offending_index is not None:
                break
        if offending_index is None:
            offending_index = len(primary) - 1
        raise _coverage_error(
            category,
            invariant="beat.coverage.exact_once_in_order",
            validation_class="beat_order" if category == "out_of_order_beats" else "beat_coverage",
            panel_index=offending_index,
            expected="each page beat exactly once in ascending order",
            expected_beat_range=expected_range,
            actual_beat_aliases=tuple(flattened),
        )

    primary_ids = {id(panel) for panel in primary}
    positions: list[int] = []
    position_panels: list[int] = []
    for index, panel in enumerate(panels):
        if id(panel) in primary_ids:
            positions.extend(panel.beat_aliases)
            position_panels.extend([index] * len(panel.beat_aliases))
            continue
        aliases = list(panel.beat_aliases)
        if len(aliases) != 1:
            raise _coverage_error(
                "supplemental_beat_count",
                invariant="beat.coverage.supplemental_single",
                panel_index=index,
                expected="exactly one adjacent story beat alias",
                expected_beat_range=expected_range,
                actual_beat_aliases=tuple(aliases),
            )
        alias = aliases[0]
        if alias not in beats:
            raise _coverage_error(
                "unknown_beat",
                invariant="beat.coverage.known_aliases",
                panel_index=index,
                expected="an alias from the page beat table",
                expected_beat_range=expected_range,
                actual_beat_aliases=(alias,),
            )
        previous = next(
            (item for item in reversed(panels[:index]) if id(item) in primary_ids), None
        )
        following = next((item for item in panels[index + 1 :] if id(item) in primary_ids), None)
        allowed = {
            candidate
            for candidate in (
                None if following is None else following.beat_aliases[0],
                None if previous is None else previous.beat_aliases[-1],
            )
            if candidate is not None
        }
        if alias not in allowed:
            raise _coverage_error(
                "supplemental_echo",
                invariant="beat.coverage.supplemental_echo",
                panel_index=index,
                expected=f"one of adjacent story beat aliases {sorted(allowed)}",
                expected_beat_range=expected_range,
                actual_beat_aliases=(alias,),
            )
        if panel.texts:
            raise StageValidationError(
                "text_coverage",
                error_category="supplemental_text",
                invariant="text.coverage.supplemental_forbidden",
                panel_index=index,
                expected="no text allocations on supplemental panels",
                actual_beat_aliases=(alias,),
            )
        for ordinal, region in enumerate(panel.regions, start=1):
            if region.kind != "visual_focus":
                raise _text_region_error(
                    "supplemental_text_region",
                    panel_index=index,
                    region_ordinal=ordinal,
                    expected="only visual_focus region",
                    event_ids=_decision_panel_event_ids(panel, beats),
                )
        positions.append(alias)
        position_panels.append(index)

    if positions != sorted(positions):
        offending_index = next(
            (
                position_panels[position]
                for position in range(1, len(positions))
                if positions[position] < positions[position - 1]
            ),
            None,
        )
        raise _coverage_error(
            "out_of_order_beats",
            invariant="beat.coverage.reading_order",
            validation_class="beat_order",
            panel_index=offending_index,
            expected="non-decreasing beat order across panels",
            expected_beat_range=expected_range,
            actual_beat_aliases=tuple(positions),
        )


def _validate_segments(
    panels: tuple[DirectionPanelDecisionV1, ...],
    beats: dict[int, dict[str, object]],
    segments: dict[int, dict[str, object]],
    *,
    page_number: int,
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
    for panel_index, panel in enumerate(panels):
        selected = segments.get(panel.segment)
        if selected is None:
            raise _segment_error(
                "unknown_segment",
                panel_index=panel_index,
                segment_alias=panel.segment,
                actual_beat_aliases=panel.beat_aliases,
                expected="a known segment alias",
            )
        beat_alias = selected.get("b")
        scene = selected.get("c")
        if type(scene) is not int:
            raise StageValidationError("schema_mismatch")
        if type(beat_alias) is not int or beat_alias not in panel.beat_aliases:
            raise _segment_error(
                "segment_beat",
                panel_index=panel_index,
                segment_alias=panel.segment,
                actual_beat_aliases=panel.beat_aliases,
                expected="a segment whose beat is covered by the panel",
            )
        for alias in panel.beat_aliases:
            if str(scene) not in beat_scenes.get(alias, set()):
                raise _segment_error(
                    "segment_scene",
                    panel_index=panel_index,
                    segment_alias=panel.segment,
                    scene_alias=scene,
                    actual_beat_aliases=panel.beat_aliases,
                    expected="a scene shared by every panel beat",
                )
        if len(panel.beat_aliases) > 1:
            continue
        if len(beat_scenes.get(beat_alias, set())) > 1 and panel.axis not in (
            "establish",
            "reset",
            "neutral",
        ):
            raise StageValidationError(
                "transition_contract",
                error_category="cross_scene_axis",
                invariant="axis.cross_scene_singleton",
                panel_index=panel_index,
                expected="axis establish, reset, or neutral for a cross-scene capture",
                actual=panel.axis,
                actual_beat_aliases=panel.beat_aliases,
                segment_alias=panel.segment,
                scene_alias=scene,
                page_number=page_number,
            )
    return beat_scenes, segment_scenes


def _validate_text_allocations(
    panels: tuple[DirectionPanelDecisionV1, ...],
    texts: dict[int, dict[str, object]],
    beats: dict[int, dict[str, object]],
) -> None:
    used: dict[int, int] = {}
    flattened: list[int] = []
    for panel_index, panel in enumerate(panels):
        if panel.role != "story":
            continue
        event_ids = _decision_panel_event_ids(panel, beats)
        panel_events = set(event_ids)
        regions = list(panel.regions)
        if len(regions) > 32:
            raise StageValidationError("schema_mismatch")
        focus = [index for index, region in enumerate(regions) if region.kind == "visual_focus"]
        if len(focus) != 1:
            raise _text_region_error(
                "missing_focus" if not focus else "duplicate_focus",
                panel_index=panel_index,
                region_ordinal=(focus[1] + 1 if len(focus) > 1 else None),
                expected="exactly one visual_focus region",
                event_ids=event_ids,
            )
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
                raise _text_region_error(
                    "unknown_ordinal",
                    panel_index=panel_index,
                    region_ordinal=text.region,
                    text_alias=text.text_alias,
                    expected=f"region ordinal 1..{len(regions)}",
                    event_ids=event_ids,
                )
            region = regions[text.region - 1]
            if region.kind != kind:
                raise _text_region_error(
                    "kind_mismatch",
                    panel_index=panel_index,
                    region_ordinal=text.region,
                    text_alias=text.text_alias,
                    expected=f"region kind {kind}",
                    event_ids=event_ids,
                )
            if text.region in used_regions:
                raise _text_region_error(
                    "duplicate_region",
                    panel_index=panel_index,
                    region_ordinal=text.region,
                    text_alias=text.text_alias,
                    expected="one text allocation per region",
                    event_ids=event_ids,
                )
            if text.text_alias in flattened:
                raise StageValidationError("text_coverage")
            flattened.append(text.text_alias)
            used_regions.add(text.region)
        text_region_ordinals = {
            index + 1 for index, region in enumerate(regions) if region.kind != "visual_focus"
        }
        if used_regions != text_region_ordinals:
            missing = sorted(text_region_ordinals - used_regions)
            extra = sorted(used_regions - text_region_ordinals)
            raise _text_region_error(
                "unused" if missing else "unknown_ordinal",
                panel_index=panel_index,
                region_ordinal=(missing[0] if missing else extra[0]),
                expected=(
                    "one text allocation using this region"
                    if missing
                    else "a non-focus text region"
                ),
                event_ids=event_ids,
            )
    if flattened != sorted(texts):
        raise StageValidationError("text_coverage")
    if [source.get("e") for source in texts.values()] != sorted(
        source.get("e")
        for source in texts.values()  # type: ignore[type-var]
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
    *,
    page_number: int,
) -> None:
    for panel_index, panel in enumerate(panels):
        selected = segments.get(panel.segment)
        if selected is None:
            raise _segment_error(
                "unknown_segment",
                panel_index=panel_index,
                segment_alias=panel.segment,
                actual_beat_aliases=panel.beat_aliases,
                expected="a known segment alias",
            )
        scope = _segment_scope(selected)
        for item in panel.blocking:
            if (
                item.subject_alias not in subjects
                or item.subject_alias not in scope
                or subjects[item.subject_alias].get("k") != "character"
            ):
                raise StageValidationError(
                    "character_reference",
                    error_category="blocking_subject",
                    invariant="subject.segment_scope",
                    page_number=page_number,
                    panel_index=panel_index,
                    subject_alias=item.subject_alias,
                    expected="a character visible in the selected segment",
                    actual="the blocking subject is absent from the segment scope",
                    expected_relationship="blocking subject is visible in the selected segment",
                    actual_relationship="blocking subject is not visible in the selected segment",
                    actual_beat_aliases=panel.beat_aliases,
                    segment_alias=panel.segment,
                )
        for look in panel.eyelines:
            if (
                look.subject_alias not in subjects
                or look.subject_alias not in scope
                or subjects[look.subject_alias].get("k") != "character"
            ):
                raise StageValidationError(
                    "character_reference",
                    error_category="eyeline_subject",
                    invariant="subject.segment_scope",
                    page_number=page_number,
                    panel_index=panel_index,
                    subject_alias=look.subject_alias,
                    target_alias=look.target_alias,
                    expected="a character visible in the selected segment",
                    actual="the eyeline subject is absent from the segment scope",
                    expected_relationship="eyeline subject is visible in the selected segment",
                    actual_relationship="eyeline subject is not visible in the selected segment",
                    actual_beat_aliases=panel.beat_aliases,
                    segment_alias=panel.segment,
                )
            if look.target_alias is not None and (
                look.target_alias not in subjects
                or look.target_alias not in scope
                or subjects[look.target_alias].get("k") != "character"
            ):
                raise StageValidationError(
                    "character_reference",
                    error_category="eyeline_target",
                    invariant="subject.segment_scope",
                    page_number=page_number,
                    panel_index=panel_index,
                    subject_alias=look.subject_alias,
                    target_alias=look.target_alias,
                    expected="a visible character target in the selected segment",
                    actual="the eyeline target is absent from the segment scope",
                    expected_relationship="eyeline target is visible in the selected segment",
                    actual_relationship="eyeline target is not visible in the selected segment",
                    actual_beat_aliases=panel.beat_aliases,
                    segment_alias=panel.segment,
                )


def _eyeline_error(
    category: str,
    *,
    invariant: str,
    page_number: int,
    panel_index: int,
    subject_alias: int,
    target_alias: int | None,
    expected: str,
    actual: str,
    expected_relationship: str,
    actual_relationship: str,
) -> StageValidationError:
    """Build alias-level eyeline evidence without reply text or payloads."""

    return StageValidationError(
        "contradictory_eyeline",
        error_category=category,
        invariant=invariant,
        page_number=page_number,
        panel_index=panel_index,
        subject_alias=subject_alias,
        target_alias=target_alias,
        expected=expected,
        actual=actual,
        expected_relationship=expected_relationship,
        actual_relationship=actual_relationship,
    )


def _validate_eyelines(
    panels: tuple[DirectionPanelDecisionV1, ...],
    *,
    page_number: int,
) -> None:
    for panel_index, panel in enumerate(panels):
        blocking: dict[int, DirectionBlockingV1] = {}
        for item in panel.blocking:
            if item.subject_alias in blocking:
                raise StageValidationError("character_reference")
            blocking[item.subject_alias] = item
        lookers: set[int] = set()
        for look in panel.eyelines:
            if look.subject_alias not in blocking:
                raise _eyeline_error(
                    "missing_looker",
                    invariant="eyeline.looker_blocked",
                    page_number=page_number,
                    panel_index=panel_index,
                    subject_alias=look.subject_alias,
                    target_alias=look.target_alias,
                    expected="the looker has a blocking entry",
                    actual="the looker has no blocking entry",
                    expected_relationship="subject participates in panel.blocking",
                    actual_relationship="subject is absent from panel.blocking",
                )
            if look.subject_alias in lookers:
                raise _eyeline_error(
                    "duplicate_looker",
                    invariant="eyeline.looker_unique",
                    page_number=page_number,
                    panel_index=panel_index,
                    subject_alias=look.subject_alias,
                    target_alias=look.target_alias,
                    expected="one eyeline row per blocked subject",
                    actual="a duplicate eyeline subject",
                    expected_relationship="subject appears once in panel.eyelines",
                    actual_relationship="subject appears more than once in panel.eyelines",
                )
            lookers.add(look.subject_alias)
            if look.target_alias == look.subject_alias:
                raise _eyeline_error(
                    "self_target",
                    invariant="eyeline.target_not_self",
                    page_number=page_number,
                    panel_index=panel_index,
                    subject_alias=look.subject_alias,
                    target_alias=look.target_alias,
                    expected="a target alias different from the subject alias",
                    actual="the subject alias as its own target",
                    expected_relationship="target_alias != subject_alias",
                    actual_relationship="target_alias == subject_alias",
                )
            if look.look == "averted":
                if look.target_alias is not None:
                    raise _eyeline_error(
                        "averted_target",
                        invariant="eyeline.averted_no_target",
                        page_number=page_number,
                        panel_index=panel_index,
                        subject_alias=look.subject_alias,
                        target_alias=look.target_alias,
                        expected="no target for an averted look",
                        actual="a target on an averted look",
                        expected_relationship="averted look has no named target",
                        actual_relationship="averted look names a target",
                    )
                continue
            if look.target_alias is None:
                # Direct gaze (left/center/right/offscreen) without a named
                # target is a creative blocking choice, not a contradiction.
                # Only named targets can be cross-checked against lanes.
                continue
            target = blocking.get(look.target_alias)
            if target is None:
                raise _eyeline_error(
                    "missing_target_blocking",
                    invariant="eyeline.target_blocked",
                    page_number=page_number,
                    panel_index=panel_index,
                    subject_alias=look.subject_alias,
                    target_alias=look.target_alias,
                    expected="the named target has a blocking entry",
                    actual="the named target has no blocking entry",
                    expected_relationship="target participates in panel.blocking",
                    actual_relationship="target is absent from panel.blocking",
                )
            if look.look == "offscreen":
                if target.lane != "offscreen":
                    raise _eyeline_error(
                        "offscreen_target",
                        invariant="eyeline.offscreen_target_lane",
                        page_number=page_number,
                        panel_index=panel_index,
                        subject_alias=look.subject_alias,
                        target_alias=look.target_alias,
                        expected="an offscreen target lane",
                        actual=f"target lane {target.lane}",
                        expected_relationship="offscreen look targets an offscreen lane",
                        actual_relationship=f"offscreen look targets lane {target.lane}",
                    )
                continue
            expected = _lane_look(blocking[look.subject_alias].lane, target.lane)
            if look.look != expected:
                subject_lane = blocking[look.subject_alias].lane
                raise _eyeline_error(
                    "gaze_direction",
                    invariant="eyeline.look_matches_blocking",
                    page_number=page_number,
                    panel_index=panel_index,
                    subject_alias=look.subject_alias,
                    target_alias=look.target_alias,
                    expected=expected,
                    actual=look.look,
                    expected_relationship=(
                        f"look {expected} from subject lane {subject_lane} "
                        f"to target lane {target.lane}"
                    ),
                    actual_relationship=(
                        f"look {look.look} from subject lane {subject_lane} "
                        f"to target lane {target.lane}"
                    ),
                )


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
    lanes = {item.subject_alias: order[item.lane] for item in panel.blocking if item.lane in order}
    keys = sorted(lanes)
    pairs: dict[tuple[int, int], int] = {}
    for index, left in enumerate(keys):
        for right in keys[index + 1 :]:
            difference = lanes[left] - lanes[right]
            if difference == 0:
                continue
            pairs[(left, right)] = 1 if difference < 0 else -1
    return pairs


def _pair_relationship(first_alias: int, second_alias: int, sign: int) -> str:
    relation = "left of" if sign > 0 else "right of"
    return f"subject {first_alias} is {relation} subject {second_alias}"


def _validate_axes(
    panels: tuple[DirectionPanelDecisionV1, ...],
    beat_scenes: dict[int, set[str]],
    segment_scenes: dict[int, str],
    *,
    page_number: int,
) -> None:
    baseline: dict[tuple[int, int], int] = {}
    previous: DirectionPanelDecisionV1 | None = None
    previous_scene: str | None = None
    for panel_index, panel in enumerate(panels):
        scenes = beat_scenes.get(panel.beat_aliases[0], set())
        selected_scene = segment_scenes.get(panel.segment)
        cross_scene_singleton = len(panel.beat_aliases) == 1 and len(scenes) > 1
        first = previous is None
        scene_cut = not first and (
            selected_scene != previous_scene
            or panel.incoming_transition in ("start", "page_turn", "scene")
        )
        if cross_scene_singleton:
            baseline.clear()
        if panel.axis in ("neutral", "reset"):
            # Both deliberately discard the current baseline. A reset is a
            # creative 180-degree break, not an error merely because no scene
            # change occurred.
            baseline.clear()
        elif panel.axis == "establish":
            baseline.clear()
            baseline.update(_visible_pairs(panel))
        else:
            if scene_cut:
                raise _transition_error(
                    "axis_scene_cut",
                    invariant="axis.scene_cut",
                    page_number=page_number,
                    panel_index=panel_index,
                    expected="establish, reset, or neutral at a scene cut",
                    actual=panel.axis,
                )
            if cross_scene_singleton:
                raise _transition_error(
                    "axis_cross_scene",
                    invariant="axis.cross_scene_singleton",
                    page_number=page_number,
                    panel_index=panel_index,
                    expected="establish, reset, or neutral for a cross-scene capture",
                    actual=panel.axis,
                )
            current = _visible_pairs(panel)
            for pair, sign in current.items():
                known = baseline.get(pair)
                if known is not None and known != sign:
                    first_alias, second_alias = pair
                    expected_relationship = _pair_relationship(first_alias, second_alias, known)
                    actual_relationship = _pair_relationship(first_alias, second_alias, sign)
                    raise StageValidationError(
                        "contradictory_eyeline",
                        error_category="axis_reversal",
                        invariant="axis.continuity",
                        page_number=page_number,
                        panel_index=panel_index,
                        subject_alias=first_alias,
                        target_alias=second_alias,
                        expected="blocking lanes consistent with the established axis",
                        actual=panel.axis,
                        expected_relationship=expected_relationship,
                        actual_relationship=actual_relationship,
                    )
            baseline.update(current)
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
        raise _transition_error(
            "page_opening",
            invariant="transition.page_opening",
            page_number=page_number,
            panel_index=0,
            expected=expected,
            actual=panels[0].incoming_transition,
        )
    for panel_index, panel in enumerate(panels[1:], start=1):
        if panel.incoming_transition in ("start", "page_turn"):
            raise _transition_error(
                "later_page_marker",
                invariant="transition.later_panels",
                page_number=page_number,
                panel_index=panel_index,
                expected="moment, action, subject, scene, or aspect after panel one",
                actual=panel.incoming_transition,
            )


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
            raise _transition_error(
                "turn_out_placement",
                invariant="turn_out.page_end",
                page_number=number,
                panel_index=index,
                expected="turn_out only on the last panel of a non-final page",
                actual=panel.turn_out,
            )


def _validate_reveal(panels: tuple[DirectionPanelDecisionV1, ...], page: dict[str, object]) -> None:
    reveal = page.get("r")
    if not isinstance(reveal, list):
        raise StageValidationError("schema_mismatch")
    number = page.get("n")
    if type(number) is not int or number < 1:
        raise StageValidationError("schema_mismatch")
    revealing = [panel for panel in panels if panel.reveal == "reveal"]
    if reveal:
        if len(revealing) != 1 or panels[0].reveal != "reveal" or panels[0].role != "story":
            raise _transition_error(
                "reveal_placement",
                invariant="reveal.first_story_panel",
                page_number=number,
                panel_index=0,
                expected="exactly one reveal on the first story panel",
                actual=panels[0].reveal,
            )
    elif revealing:
        raise _transition_error(
            "unexpected_reveal",
            invariant="reveal.source_owned",
            page_number=number,
            panel_index=0,
            expected="no reveal panels when the page carries no reveal events",
            actual="reveal",
        )


def _validate_normalized_direction_page(output: object, stage_input: StageInput) -> None:
    if not isinstance(output, DirectionPageDecisionV1):
        raise StageValidationError("contract_violation")
    try:
        validate_direction_decision(output, stage_input)
    except StageValidationError:
        raise
    except Exception:
        raise StageValidationError("schema_mismatch") from None


_SYSTEM_PROMPT = (
    "You are a manga panel director. Return exactly one JSON object with integer "
    "schema_version 1 and a non-empty b array of panels in reading order. Panel keys: "
    "b,r,f,a,x,m,h,p are required; c,e,t,i,o,g are optional. Use short codes. Group only "
    "adjacent beats from the same scene; story-panel b groups must be contiguous ascending "
    "and, in order, cover every beat exactly once. Heading-only beats are structural: group "
    "them with an adjacent scene beat rather than inventing a silent title panel. "
    "Silent/reaction panels (r=i or r=r) echo exactly one adjacent story beat, carry no text, "
    "and should omit c/e/g. The backend derives the depicted segment and every text region "
    "and allocation from verified evidence; never emit s, l, or v. If the page has reveal "
    "events, its first panel must be r=s; the backend sets the reveal. "
    "Page position owns the opening transition and default axis: omit t and i on the first "
    "panel. On later panels t is optional; omit for a normal cut, or use m/a/u/c/aspect; "
    "never use start or page_turn after panel one. On later panels i is optional; omit to "
    "keep the axis, or use n/r only to deliberately reset it. At a scene change omit i so the "
    "backend establishes it. "
    "g is optional placement advice, not a region list: give one preference code (a,u,l,e,t) "
    "per derived region, starting with the visual-focus region, then the panel's text lines "
    "in source order. Missing entries default to a; extra entries are ignored. "
    "o (turn_out) may be h or t only on the last panel and only when page number is less than "
    "page count; otherwise omit it or use n. "
    "Stage only visible characters; omit c and e when subjects is empty. "
    "c=[[subject,lane,depth],...]. e=[[subject,look,target|null],...] is optional; a named "
    "target derives look from lane order, averted has no target, and an offscreen look has "
    "an offscreen target. Blocked characters may omit eyelines. x and m must be nonblank."
)

_DIRECTION_SCHEMA_DROP_KEYS = frozenset({"title", "description", "$schema", "$defs", "default"})


def _inline_schema(value: object, definitions: Mapping[str, object]) -> object:
    """Inline local ``$ref`` targets and drop documentation-only schema keys."""

    if isinstance(value, dict):
        reference = value.get("$ref")
        if isinstance(reference, str) and reference.startswith("#/$defs/"):
            name = reference.rsplit("/", 1)[-1]
            target = definitions.get(name)
            if target is None:
                raise ValueError("direction schema reference is unresolved")
            return _inline_schema(target, definitions)
        return {
            key: _inline_schema(item, definitions)
            for key, item in value.items()
            if key not in _DIRECTION_SCHEMA_DROP_KEYS
        }
    if isinstance(value, list):
        return [_inline_schema(item, definitions) for item in value]
    return value


def _direction_schema() -> bytes:
    """Render the Pydantic draft schema without refs or documentation noise.

    The draft accepts both compact codes and domain spellings for backwards
    compatibility. The advertised wire schema keeps only compact codes so the
    prompt stays small; ``required``, tuple arity, types, and bounds are taken
    directly from the authoritative Pydantic model.
    """

    source = DirectionPageDraftV1.model_json_schema()
    definitions = source.get("$defs")
    inlined = _inline_schema(source, definitions if isinstance(definitions, dict) else {})
    return canonical_json_bytes(_prune_wire_enums(inlined)) + b"\n"


def _prune_wire_enums(value: object) -> object:
    if isinstance(value, dict):
        pruned = {key: _prune_wire_enums(item) for key, item in value.items()}
        enum = pruned.get("enum")
        if isinstance(enum, list):
            short = [item for item in enum if isinstance(item, str) and len(item) == 1]
            if short:
                pruned["enum"] = short
                if pruned.get("type") == "string":
                    del pruned["type"]
        return pruned
    if isinstance(value, list):
        return [_prune_wire_enums(item) for item in value]
    return value


PANEL_DIRECTION_SPEC = StageSpec(
    stage="direction",
    template_version="panel-direction-v7",
    draft_model=DirectionPageDraftV1,
    output_model=DirectionPageDecisionV1,
    system_prompt=_SYSTEM_PROMPT,
    normalize=_normalize_direction_page,
    validate_normalized=_validate_normalized_direction_page,
    schema_bytes=_direction_schema(),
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
