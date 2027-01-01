"""Offline creative panel-direction normalization and materialization."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
import support
from test_generation_gateway import (
    MemoryGenerationStore,
    _gateway,
)
from test_generation_gateway import (
    _context as _gateway_context,
)
from test_generation_gateway import (
    _policy as _gateway_policy,
)
from test_generation_gateway import (
    _reply as _gateway_reply,
)

from nemu_graph.domain.panel_direction import (
    build_manifest,
    decode_page_direction,
    decode_panel_direction_manifest,
    encode_page_direction,
    page_direction_digest,
)
from nemu_graph.errors import GenerationInputError, StructuredOutputExhaustedError
from nemu_graph.generation.panel_direction_stages import (
    PANEL_DIRECTION_SPEC,
    DirectionEyelineV1,
    DirectionPageDraftV1,
    StageValidationError,
    validate_direction_decision,
)
from nemu_graph.generation.stages import StageInput, build_stage_input
from nemu_graph.integrations.fixtures import FixtureLLMProvider
from nemu_graph.services.generation_gateway import GenerationPolicy
from nemu_graph.services.panel_direction import (
    build_direction_seed,
    build_direction_stage_input,
    direction_payload,
    materialize_direction_page,
)
from nemu_graph.services.workflow_effects import make_page_refs


def _policy(ceiling: int = 64_000) -> GenerationPolicy:
    return GenerationPolicy(
        backend="fixture",
        model="fixture-v1",
        input_token_ceiling=ceiling,
        output_token_ceiling=4096,
        stage_timeout_seconds=30.0,
        request_limit_per_minute=60,
        token_limit_per_minute=1_000_000,
        repair_credits=1,
        throttle_credits=1,
    )


def _context(tmp_path: Path, fixture: str = "chapter-story-plan.md"):
    ctx = support.publish_direction_context_fixture(tmp_path, fixture)
    bundle = build_direction_seed(
        ctx["plan"],
        ctx["plan_id"],
        (ctx["workspace"].root / "scripts" / "chapter.md").read_bytes(),
        ctx["continuity"],
        ctx["continuity_id"],
        ctx["document"],
        ctx["raw"],
        ctx["revision"],
        ctx["revision"],
        lambda base, child: base == child,
    )
    return ctx, bundle


def _reply(seed, *, combine: bool = True) -> dict[str, object]:
    return support.direction_reply_for_seed(seed, combine=combine)


_ROLE_CODES = {"story": "s", "silent": "i", "reaction": "r"}
_SHOT_CODES = {
    "establishing": "e",
    "wide": "w",
    "medium": "m",
    "close": "c",
    "extreme_close": "x",
    "detail": "d",
}
_ANGLE_CODES = {
    "eye_level": "e",
    "high": "h",
    "low": "l",
    "overhead": "o",
    "over_shoulder": "s",
    "oblique": "b",
}
_LANE_CODES = {
    "left": "l",
    "center": "c",
    "right": "r",
    "offscreen": "o",
    "l": "l",
    "c": "c",
    "r": "r",
    "o": "o",
}
_DEPTH_CODES = {
    "foreground": "f",
    "middle": "m",
    "background": "b",
    "f": "f",
    "m": "m",
    "b": "b",
}
_LOOK_CODES = {
    "left": "l",
    "center": "c",
    "right": "r",
    "offscreen": "o",
    "averted": "a",
    "l": "l",
    "c": "c",
    "r": "r",
    "o": "o",
    "a": "a",
}
_EMPHASIS_CODES = {"low": "l", "normal": "n", "high": "h"}
_PACING_CODES = {"quick": "q", "steady": "s", "hold": "h"}
_TRANSITION_CODES = {
    "start": "s",
    "moment": "m",
    "action": "a",
    "subject": "u",
    "scene": "c",
    "aspect": "aspect",
    "page_turn": "p",
}
_AXIS_CODES = {"establish": "e", "maintain": "m", "reset": "r", "neutral": "n"}
_TURN_CODES = {"none": "n", "hold": "h", "tease": "t"}
_REVEAL_CODES = {"none": "n", "reveal": "r"}
_REGION_CODES = {
    "visual_focus": "f",
    "dialogue": "d",
    "caption": "c",
    "sfx": "s",
    "f": "f",
    "d": "d",
    "c": "c",
    "s": "s",
}
_PREFERENCE_CODES = {
    "any": "a",
    "upper": "u",
    "lower": "l",
    "leading": "e",
    "trailing": "t",
    "a": "a",
    "u": "u",
    "l": "l",
    "e": "e",
    "t": "t",
}


def _short_codes(body: dict[str, object]) -> dict[str, object]:
    """Convert a domain-spelling fixture reply into DeepSeek's short codes."""

    panels = body["b"]
    assert isinstance(panels, list)
    for panel in panels:
        assert isinstance(panel, dict)
        panel["r"] = _ROLE_CODES[str(panel["r"])]
        panel["f"] = _SHOT_CODES[str(panel["f"])]
        panel["a"] = _ANGLE_CODES[str(panel["a"])]
        panel["h"] = _EMPHASIS_CODES[str(panel["h"])]
        panel["p"] = _PACING_CODES[str(panel["p"])]
        if "t" in panel:
            panel["t"] = _TRANSITION_CODES[str(panel["t"])]
        if "i" in panel:
            panel["i"] = _AXIS_CODES[str(panel["i"])]
        panel["o"] = _TURN_CODES[str(panel["o"])]
        if "v" in panel:
            panel["v"] = _REVEAL_CODES[str(panel["v"])]
        panel["c"] = [
            [row[0], _LANE_CODES[str(row[1])], _DEPTH_CODES[str(row[2])]] for row in panel["c"]
        ]
        panel["e"] = [[row[0], _LOOK_CODES[str(row[1])], row[2]] for row in panel["e"]]
        panel["g"] = [_PREFERENCE_CODES[str(value)] for value in panel["g"]]
    return body


def _normalize(seed, body, *, payload=None):
    stage_input = build_direction_stage_input(seed, _policy())
    if payload is not None:
        stage_input = StageInput(
            payload=payload,
            messages=stage_input.messages,
            digest=stage_input.digest,
            estimated_input_tokens=stage_input.estimated_input_tokens,
        )
    draft = DirectionPageDraftV1.model_validate(body)
    return PANEL_DIRECTION_SPEC.normalize(draft, stage_input)


def test_compliant_reply_materializes_typed_rtl_page(tmp_path: Path) -> None:
    _, bundle = _context(tmp_path)
    seed = max(bundle.pages, key=lambda page: len(page.beats))
    decision = _normalize(seed, _reply(seed))
    page = materialize_direction_page(seed, decision)
    assert [panel.beat_ids for panel in page.panels if panel.role == "story"]
    assert page.page_number == seed.page_number
    assert any(panel.role == "reaction" for panel in page.panels)
    assert any(len(panel.beat_ids) > 1 for panel in page.panels if panel.role == "story")
    assert page.reveal_event_ids == seed.reveal_event_ids
    for panel in page.panels:
        assert sum(region.kind == "visual_focus" for region in panel.regions) == 1
        for allocation in panel.text_allocations:
            assert allocation.sha256
            assert allocation.text


def test_exact_text_and_reveal_follow_the_published_page(tmp_path: Path) -> None:
    _, bundle = _context(tmp_path)
    seed = bundle.pages[0]
    page = materialize_direction_page(seed, _normalize(seed, _reply(seed)))
    allocated = {
        allocation.event_id: allocation.text
        for panel in page.panels
        for allocation in panel.text_allocations
    }
    for line in seed.text_ledger:
        if line.event_id in allocated:
            assert allocated[line.event_id] == line.payload
    if seed.reveal_event_ids:
        assert page.panels[0].reveal == "reveal"


def test_deepseek_short_code_reply_preserves_verified_bindings(tmp_path: Path) -> None:
    _, bundle = _context(tmp_path)
    seed = max(bundle.pages, key=lambda page: len(page.beats))
    body = _short_codes(_reply(seed))
    decision = _normalize(seed, body)
    page = materialize_direction_page(seed, decision)

    # Reading order and narrative beat references stay exact.
    primary = [panel for panel in page.panels if panel.role == "story"]
    flattened = [beat_id for panel in primary for beat_id in panel.beat_ids]
    assert flattened == [beat.beat_id for beat in seed.beats]

    # Character and location identities are rebased from page-local aliases.
    subject_by_alias = {subject.alias: subject for subject in seed.subjects}
    subject_keys = {
        str(subject.subject_id) if subject.subject_id is not None else f"literal:{subject.alias}"
        for subject in seed.subjects
    }
    for panel in page.panels:
        for entry in panel.blocking:
            assert entry.subject_key in subject_keys
        for look in panel.eyelines:
            assert look.subject_key in subject_keys
            if look.target_subject_key is not None:
                assert look.target_subject_key in subject_keys
    segment_by_alias = {segment.alias: segment for segment in seed.segments}
    for panel in page.panels:
        assert panel.segment is not None
        segment = segment_by_alias[panel.segment]
        assert segment.beat_id in panel.beat_ids

    # Continuity constraints and published evidence are attached unchanged.
    assert page.beats == seed.beats
    assert page.continuity == seed.continuity
    assert page.story_plan_id == seed.story_plan_id
    assert page.continuity_id == seed.continuity_id
    assert page.reveal_event_ids == seed.reveal_event_ids
    assert [
        (segment.alias, segment.location_id, segment.location_name) for segment in page.segments
    ] == [(segment.alias, segment.location_id, segment.location_name) for segment in seed.segments]

    # Dialogue references keep the exact source event, text, and digest.
    ledger = {line.alias: line for line in seed.text_ledger}
    allocated = [allocation for panel in page.panels for allocation in panel.text_allocations]
    for allocation in allocated:
        source = next(line for line in ledger.values() if line.event_id == allocation.event_id)
        assert allocation.text == source.payload
        assert allocation.sha256 == source.sha256
        assert allocation.kind == source.kind

    # Camera direction, composition metadata, and reading order are typed.
    for panel in page.panels:
        assert panel.shot_scale in {
            "establishing",
            "wide",
            "medium",
            "close",
            "extreme_close",
            "detail",
        }
        assert panel.camera_angle in {
            "eye_level",
            "high",
            "low",
            "overhead",
            "over_shoulder",
            "oblique",
        }
        assert [region.ordinal for region in panel.regions] == list(
            range(1, len(panel.regions) + 1)
        )
        assert sum(region.kind == "visual_focus" for region in panel.regions) == 1
    assert subject_by_alias  # fixture must expose at least one staged subject


def test_prompt_and_wire_schema_match_the_direction_draft() -> None:
    schema = json.loads(PANEL_DIRECTION_SPEC.schema())
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["schema_version", "b"]
    assert schema["properties"]["schema_version"] == {"const": 1, "type": "integer"}

    panel = schema["properties"]["b"]["items"]
    assert panel["type"] == "object"
    assert panel["additionalProperties"] is False
    assert panel["required"] == ["b", "r", "f", "a", "x", "m", "h", "p"]
    # Source-owned references and page-position-owned values are accepted for
    # compatibility but are not advertised to the model.
    assert "s" not in panel["properties"]
    assert "l" not in panel["properties"]
    assert "v" not in panel["properties"]
    assert panel["properties"]["r"]["enum"] == ["s", "i", "r"]
    assert panel["properties"]["f"]["enum"] == ["e", "w", "m", "c", "x", "d"]
    assert panel["properties"]["a"]["enum"] == ["e", "h", "l", "o", "s", "b"]
    assert panel["properties"]["t"]["anyOf"][0]["enum"] == ["s", "m", "a", "u", "c", "p"]
    assert panel["properties"]["c"]["items"]["prefixItems"][1]["enum"] == [
        "l",
        "c",
        "r",
        "o",
    ]
    assert panel["properties"]["g"]["items"]["enum"] == ["a", "u", "l", "e", "t"]
    assert "anyOf" in panel["properties"]["t"]
    assert "anyOf" in panel["properties"]["i"]
    prompt = PANEL_DIRECTION_SPEC.system_prompt
    assert "schema_version" in prompt
    assert "backend derives" in prompt
    assert "never emit s, l, or v" in prompt
    assert "omit t and i on the first panel" in prompt
    assert "cover every beat exactly once" in prompt
    assert "turn_out" in prompt
    assert "omit c and e when subjects is empty" in prompt
    assert "c=[[subject,lane,depth],...]" in prompt
    assert PANEL_DIRECTION_SPEC.template_version.endswith("-v7")


def test_gateway_reports_safe_diagnostics_for_deepseek_shapes() -> None:
    base = _wire_panel(1, incoming="start")

    def generate(body: dict[str, object]):
        _, stage_input = _wire_body([base])
        stage_input = build_stage_input(
            PANEL_DIRECTION_SPEC,
            stage_input.payload,
            input_ceiling=4096,
        )
        policy = _gateway_policy(repair_credits=0, output_token_ceiling=256)
        store = MemoryGenerationStore()
        provider = FixtureLLMProvider([_gateway_reply(body)])
        gateway = _gateway(store, provider, policy)
        return gateway.generate(
            _gateway_context(
                spec=PANEL_DIRECTION_SPEC,
                stage_input=stage_input,
                policy=policy,
            )
        )

    accepted = generate({"schema_version": 1, "b": [base]})
    assert accepted.output.panels[0].beat_aliases == (1,)
    assert accepted.output.panels[0].role == "story"

    cases: tuple[tuple[dict[str, object], str, str], ...] = (
        (
            {"b": [base]},
            "schema_version",
            "missing",
        ),
        (
            {"schema_version": 1, "b": [{**base, "r": "hero"}]},
            "b.0.r",
            "enum",
        ),
        (
            {"schema_version": 1, "b": [{**base, "c": [[1, "left"]]}]},
            "b.0.c",
            "missing",
        ),
        (
            {"schema_version": 1, "b": [{**base, "g": ["visual_focus"]}]},
            "b.0.g.0",
            "enum",
        ),
    )
    for body, field_path, category in cases:
        with pytest.raises(StructuredOutputExhaustedError) as excinfo:
            generate(body)
        finding = excinfo.value.findings[0]
        assert finding["code"] == "schema_mismatch"
        assert finding["schema"] == "DirectionPageDraftV1"
        assert str(finding["field_path"]).startswith(field_path)
        assert finding["category"] == category
        assert finding["expected"]
        assert "hero" not in json.dumps(finding)


def _synthetic_payload(*, page: int = 1, count: int = 1) -> dict[str, object]:
    return {
        "page": {"n": page, "c": count, "t": page > 1, "r": []},
        "beats": [
            {"a": 1, "e": [1], "x": "Aoi waits."},
            {"a": 2, "e": [2], "x": "Ren answers."},
            {"a": 3, "e": [3], "x": "The rain falls."},
            {"a": 4, "e": [4], "x": "The street darkens."},
        ],
        "subjects": [
            {"a": 1, "k": "character", "n": "Aoi", "c": None, "b": [1, 2, 3, 4]},
            {"a": 2, "k": "character", "n": "Ren", "c": None, "b": [1, 2, 3, 4]},
        ],
        "text": [],
        "segments": [
            {"a": 1, "b": 1, "c": 1, "u": [1, 2]},
            {"a": 2, "b": 2, "c": 1, "u": [1, 2]},
            {"a": 3, "b": 3, "c": 1, "u": [1, 2]},
            {"a": 4, "b": 4, "c": 1, "u": [1, 2]},
        ],
        "design": {"approved": [], "text": []},
        "redirect": {"n": None, "p": None},
    }


def _wire_panel(
    beat: int,
    *,
    segment: int | None = None,
    axis: str = "establish",
    incoming: str = "moment",
    camera: str = "wide",
    angle: str = "eye_level",
    lane_one: str = "left",
    lane_two: str = "right",
    look_one: str = "right",
    look_two: str = "left",
    blocking: list[list[object]] | None = None,
    eyelines: list[list[object]] | None = None,
) -> dict[str, object]:
    return {
        "b": [beat],
        "s": segment if segment is not None else beat,
        "r": "story",
        "f": camera,
        "a": angle,
        "c": blocking
        if blocking is not None
        else [
            [1, lane_one, "middle"],
            [2, lane_two, "middle"],
        ],
        "e": eyelines
        if eyelines is not None
        else [
            [1, look_one, 2],
            [2, look_two, 1],
        ],
        "x": "Readable action.",
        "m": "restrained tension",
        "h": "normal",
        "p": "steady",
        "t": incoming,
        "i": axis,
        "o": "none",
        "v": "none",
        "l": [],
        "g": [],
    }


def _wire_body(
    panels: list[dict[str, object]], *, page: int = 1
) -> tuple[dict[str, object], StageInput]:
    payload = _synthetic_payload(page=page)
    used = sorted({int(beat) for panel in panels for beat in panel["b"]})
    payload["beats"] = [beat for beat in payload["beats"] if beat["a"] in used]
    payload["segments"] = [segment for segment in payload["segments"] if segment["b"] in used]
    payload["page"]["r"] = []  # type: ignore[index]
    body = {"schema_version": 1, "b": panels}
    stage_input = StageInput(
        payload=payload,
        messages=(),
        digest="",
        estimated_input_tokens=0,
    )
    return body, stage_input


def _synthetic_normalize(panels: list[dict[str, object]], *, page: int = 1):
    body, stage_input = _wire_body(panels, page=page)
    draft = DirectionPageDraftV1.model_validate(body)
    return PANEL_DIRECTION_SPEC.normalize(draft, stage_input)


def test_rejects_missing_or_duplicated_story_beats(tmp_path: Path) -> None:
    _, bundle = _context(tmp_path)
    seed = max(bundle.pages, key=lambda page: len(page.beats))
    body = _reply(seed, combine=False)
    mut = copy.deepcopy(body)
    panels = mut["b"]
    assert isinstance(panels, list)
    story = [panel for panel in panels if panel["r"] == "story"]
    if len(story) < 2:
        pytest.skip("fixture produced one story panel")
    story[-1]["b"] = list(story[0]["b"])
    with pytest.raises(StageValidationError) as error:
        _normalize(seed, mut)
    assert error.value.validation_class == "beat_coverage"


def test_no_text_panels_derive_only_visual_focus() -> None:
    story = _wire_panel(1, incoming="start")
    story["g"] = ["u", "l", "e"]
    decision = _synthetic_normalize([story])
    assert [region.kind for region in decision.panels[0].regions] == ["visual_focus"]
    assert decision.panels[0].regions[0].preference == "upper"
    assert decision.panels[0].texts == ()

    supplemental = _wire_panel(1, incoming="moment")
    supplemental["r"] = "i"
    supplemental["c"] = []
    supplemental["e"] = []
    supplemental["i"] = "neutral"
    supplemental["g"] = ["l"]
    decision = _synthetic_normalize([_wire_panel(1, incoming="start"), supplemental])
    assert [region.kind for region in decision.panels[1].regions] == ["visual_focus"]
    assert decision.panels[1].regions[0].preference == "lower"


def test_text_regions_and_allocations_are_derived_from_source() -> None:
    page_four = _normalize(_persisted_seed(4), _persisted_reply(4))
    first = page_four.panels[0]
    assert [region.kind for region in first.regions] == ["visual_focus", "dialogue"]
    assert first.regions[0].preference == "upper"
    assert first.regions[1].preference == "any"
    assert [(item.text_alias, item.region) for item in first.texts] == [(1, 2)]

    # Placement advice is positional and optional; kinds and counts still come
    # from the verified text ledger.
    payload: dict[str, object] = {
        "page": {"n": 1, "c": 1, "t": False, "r": []},
        "beats": [{"a": 1, "e": [1], "x": "Two lines."}],
        "subjects": [],
        "text": [
            {"a": 1, "e": 1, "k": "dialogue", "p": "One."},
            {"a": 2, "e": 1, "k": "caption", "p": "Two."},
        ],
        "segments": [{"a": 1, "b": 1, "c": 1, "u": []}],
        "design": {"approved": [], "text": []},
        "redirect": {"n": None, "p": None},
    }
    panel = _wire_panel(1, incoming="start")
    panel["c"] = []
    panel["e"] = []
    panel["g"] = ["l", "u", "e", "t"]
    body = {"schema_version": 1, "b": [panel]}
    decision = _normalize_payload(payload, body)
    assert [region.kind for region in decision.panels[0].regions] == [
        "visual_focus",
        "dialogue",
        "caption",
    ]
    assert [region.preference for region in decision.panels[0].regions] == [
        "lower",
        "upper",
        "leading",
    ]
    assert [(item.text_alias, item.region) for item in decision.panels[0].texts] == [
        (1, 2),
        (2, 3),
    ]


def test_text_region_diagnostics_distinguish_failure_categories() -> None:
    seed = _persisted_seed(4)
    stage_input = build_direction_stage_input(seed, _policy())
    decision = _normalize(seed, _persisted_reply(4))
    panel = decision.panels[0]
    focus = panel.regions[0]
    dialogue = panel.regions[1]

    missing_focus = decision.model_copy(
        update={"panels": (panel.model_copy(update={"regions": (dialogue,), "texts": ()}),)}
    )
    with pytest.raises(StageValidationError) as error:
        validate_direction_decision(missing_focus, stage_input)
    assert error.value.validation_class == "missing_text_region"
    assert error.value.error_category == "missing_focus"
    assert error.value.panel_index == 0

    duplicate_focus = decision.model_copy(
        update={"panels": (panel.model_copy(update={"regions": (focus, focus, dialogue)}),)}
    )
    with pytest.raises(StageValidationError) as error:
        validate_direction_decision(duplicate_focus, stage_input)
    assert error.value.error_category == "duplicate_focus"
    assert error.value.region_ordinal == 2

    unknown = decision.model_copy(
        update={
            "panels": (
                panel.model_copy(
                    update={
                        "regions": (focus, dialogue),
                        "texts": (panel.texts[0].model_copy(update={"region": 3}),),
                    }
                ),
            )
        }
    )
    with pytest.raises(StageValidationError) as error:
        validate_direction_decision(unknown, stage_input)
    assert error.value.error_category == "unknown_ordinal"

    kind_mismatch = decision.model_copy(
        update={
            "panels": (
                panel.model_copy(
                    update={
                        "regions": (
                            focus,
                            dialogue.model_copy(update={"kind": "caption"}),
                        ),
                    }
                ),
            )
        }
    )
    with pytest.raises(StageValidationError) as error:
        validate_direction_decision(kind_mismatch, stage_input)
    assert error.value.error_category == "kind_mismatch"

    unused = decision.model_copy(
        update={
            "panels": (
                panel.model_copy(
                    update={
                        "regions": (
                            focus,
                            dialogue,
                            dialogue.model_copy(update={"kind": "caption"}),
                        ),
                    }
                ),
            )
        }
    )
    with pytest.raises(StageValidationError) as error:
        validate_direction_decision(unused, stage_input)
    assert error.value.error_category == "unused"
    assert error.value.region_ordinal == 3

    page_one = _normalize(_persisted_seed(1), _persisted_reply(1))
    page_one_input = build_direction_stage_input(_persisted_seed(1), _policy())
    supplemental = page_one.panels[1]
    supplemental_bad = page_one.model_copy(
        update={
            "panels": (
                page_one.panels[0],
                supplemental.model_copy(
                    update={"regions": (focus.model_copy(update={"kind": "caption"}),)}
                ),
            )
        }
    )
    with pytest.raises(StageValidationError) as error:
        validate_direction_decision(supplemental_bad, page_one_input)
    assert error.value.error_category == "supplemental_text_region"
    assert error.value.panel_index == 1


def test_ignores_legacy_region_rows_and_rejects_unsupported_character(tmp_path: Path) -> None:
    _, bundle = _context(tmp_path)
    seed = max(bundle.pages, key=lambda page: len(page.beats))
    body = _reply(seed)

    character_mut = copy.deepcopy(body)
    first = next(panel for panel in character_mut["b"] if panel["r"] == "story")
    first["c"] = [[99, "center", "middle"]]
    first["e"] = []
    with pytest.raises(StageValidationError) as error:
        _normalize(seed, character_mut)
    assert error.value.validation_class == "character_reference"


def test_rejects_contradictory_eyelines_and_unmotivated_axis_flip() -> None:
    self_target = _wire_panel(1, axis="establish", incoming="start")
    self_target["e"] = [
        [1, "left", 1],
        [2, "left", 1],
    ]
    with pytest.raises(StageValidationError) as error:
        _synthetic_normalize([self_target])
    assert error.value.validation_class == "contradictory_eyeline"
    assert error.value.error_category == "self_target"
    assert error.value.invariant == "eyeline.target_not_self"
    assert error.value.subject_alias == 1
    assert error.value.target_alias == 1

    reversal = [
        _wire_panel(1, axis="establish", incoming="start"),
        _wire_panel(2, axis="maintain"),
        _wire_panel(
            3,
            axis="maintain",
            lane_one="right",
            lane_two="left",
            look_one="left",
            look_two="right",
        ),
    ]
    with pytest.raises(StageValidationError) as error:
        _synthetic_normalize(reversal)
    assert error.value.validation_class == "contradictory_eyeline"
    assert error.value.error_category == "axis_reversal"
    assert error.value.invariant == "axis.continuity"
    assert error.value.page_number == 1
    assert error.value.panel_index == 2
    assert error.value.subject_alias == 1
    assert error.value.target_alias == 2
    assert error.value.expected_relationship
    assert error.value.actual_relationship
    assert error.value.expected_relationship != error.value.actual_relationship


def test_rejects_axis_reversal_after_offscreen_and_accepts_neutral_reset() -> None:
    offscreen = [
        _wire_panel(1, axis="establish", incoming="start"),
        _wire_panel(
            2,
            axis="maintain",
            blocking=[
                [1, "left", "middle"],
                [2, "offscreen", "background"],
            ],
            eyelines=[
                [1, "offscreen", 2],
                [2, "averted", None],
            ],
        ),
        _wire_panel(
            3,
            axis="maintain",
            lane_one="right",
            lane_two="left",
            look_one="left",
            look_two="right",
        ),
    ]
    with pytest.raises(StageValidationError) as error:
        _synthetic_normalize(offscreen)
    assert error.value.validation_class == "contradictory_eyeline"

    neutral = [
        _wire_panel(1, axis="establish", incoming="start"),
        _wire_panel(2, axis="neutral"),
        _wire_panel(
            3,
            axis="reset",
            lane_one="right",
            lane_two="left",
            look_one="left",
            look_two="right",
        ),
        _wire_panel(
            4,
            axis="maintain",
            lane_one="right",
            lane_two="left",
            look_one="left",
            look_two="right",
        ),
    ]
    decision = _synthetic_normalize(neutral)
    assert [panel.axis for panel in decision.panels] == [
        "establish",
        "neutral",
        "reset",
        "maintain",
    ]


def test_rejects_named_target_without_blocking_entry() -> None:
    panel = _wire_panel(
        1,
        axis="establish",
        incoming="start",
        blocking=[[1, "left", "middle"]],
        eyelines=[[1, "right", 2]],
    )
    with pytest.raises(StageValidationError) as error:
        _synthetic_normalize([panel])
    assert error.value.validation_class == "contradictory_eyeline"
    assert error.value.error_category == "missing_target_blocking"
    assert error.value.invariant == "eyeline.target_blocked"
    assert error.value.page_number == 1
    assert error.value.panel_index == 0
    assert error.value.subject_alias == 1
    assert error.value.target_alias == 2
    assert error.value.expected_relationship
    assert error.value.actual_relationship


def test_eyeline_diagnostics_cover_each_rejection_branch() -> None:
    panel = _wire_panel(
        1,
        incoming="start",
        axis="establish",
        blocking=[
            [1, "left", "middle"],
            [2, "right", "middle"],
        ],
        eyelines=[[1, "right", 2], [2, "left", 1]],
    )
    body, stage_input = _wire_body([panel])
    baseline = _normalize_payload(stage_input, body)
    base_panel = baseline.panels[0]
    first, second = base_panel.blocking

    def decision(
        eyelines: tuple[DirectionEyelineV1, ...],
        *,
        blocking: tuple[object, ...] | None = None,
    ):
        updates: dict[str, object] = {"eyelines": eyelines}
        if blocking is not None:
            updates["blocking"] = blocking
        return baseline.model_copy(update={"panels": (base_panel.model_copy(update=updates),)})

    cases = (
        (
            decision(
                (DirectionEyelineV1(subject_alias=1, look="right", target_alias=2),),
                blocking=(second,),
            ),
            "missing_looker",
            "eyeline.looker_blocked",
            1,
            2,
        ),
        (
            decision((base_panel.eyelines[0], base_panel.eyelines[0])),
            "duplicate_looker",
            "eyeline.looker_unique",
            1,
            2,
        ),
        (
            decision((DirectionEyelineV1(subject_alias=1, look="right", target_alias=1),)),
            "self_target",
            "eyeline.target_not_self",
            1,
            1,
        ),
        (
            decision((DirectionEyelineV1(subject_alias=1, look="averted", target_alias=2),)),
            "averted_target",
            "eyeline.averted_no_target",
            1,
            2,
        ),
        (
            decision(
                (DirectionEyelineV1(subject_alias=1, look="right", target_alias=2),),
                blocking=(first,),
            ),
            "missing_target_blocking",
            "eyeline.target_blocked",
            1,
            2,
        ),
        (
            decision((DirectionEyelineV1(subject_alias=1, look="offscreen", target_alias=2),)),
            "offscreen_target",
            "eyeline.offscreen_target_lane",
            1,
            2,
        ),
        (
            decision((DirectionEyelineV1(subject_alias=1, look="left", target_alias=2),)),
            "gaze_direction",
            "eyeline.look_matches_blocking",
            1,
            2,
        ),
    )
    for mutated, category, invariant, subject_alias, target_alias in cases:
        with pytest.raises(StageValidationError) as error:
            validate_direction_decision(mutated, stage_input)
        caught = error.value
        assert caught.validation_class == "contradictory_eyeline"
        assert caught.error_category == category
        assert caught.invariant == invariant
        assert caught.page_number == 1
        assert caught.panel_index == 0
        assert caught.subject_alias == subject_alias
        assert caught.target_alias == target_alias
        assert caught.expected_relationship
        assert caught.actual_relationship


def test_direct_gaze_without_a_named_target_preserves_page_seven_choice() -> None:
    seed = _persisted_seed(7)
    body = copy.deepcopy(_persisted_reply(7))
    panels = body["b"]
    assert isinstance(panels, list) and isinstance(panels[0], dict)
    panels[0]["e"] = [[1, "l", None]]

    decision = _normalize(seed, body)

    assert decision.page_number == 7
    assert decision.panels[0].beat_aliases == (1, 2)
    assert [
        (look.subject_alias, look.look, look.target_alias) for look in decision.panels[0].eyelines
    ] == [(1, "left", None)]


def test_accepts_offscreen_and_same_lane_center_look(tmp_path: Path) -> None:
    _, bundle = _context(tmp_path)
    seed = bundle.pages[0]
    body = _reply(seed)
    story = [panel for panel in body["b"] if panel["r"] == "story"]
    aliases = story[0]["c"]
    if len(aliases) < 2:
        pytest.skip("fixture page has fewer than two visible subjects")
    story[0]["c"] = [
        [aliases[0][0], "center", "middle"],
        [aliases[1][0], "center", "middle"],
    ]
    story[0]["e"] = [
        [aliases[0][0], "center", aliases[1][0]],
        [aliases[1][0], "center", aliases[0][0]],
    ]
    decision = _normalize(seed, body)
    page = materialize_direction_page(seed, decision)
    assert page.panels[0].eyelines[0].look == "center"


def test_absent_cast_is_rejected_even_with_a_literal_mention(tmp_path: Path) -> None:
    _, bundle = _context(tmp_path)
    seed = bundle.pages[0]
    body = _reply(seed)
    payload = direction_payload(seed)
    segments = payload["segments"]
    assert isinstance(segments, list)
    alias = next(
        (item for segment in segments for item in segment["u"]),
        None,
    )
    if alias is None:
        pytest.skip("fixture page has no visible character")
    for segment in segments:
        segment["u"] = [item for item in segment["u"] if item != alias]
    first = next(panel for panel in body["b"] if panel["r"] == "story")
    first["c"] = [[alias, "center", "middle"]]
    first["e"] = [[alias, "offscreen", None]]
    with pytest.raises(StageValidationError) as error:
        _normalize(seed, body, payload=payload)
    assert error.value.validation_class == "character_reference"


def test_oversize_input_fails_before_dispatch(tmp_path: Path) -> None:
    _, bundle = _context(tmp_path)
    with pytest.raises(GenerationInputError):
        build_direction_stage_input(bundle.pages[0], _policy(ceiling=1))


def test_budget_reduction_preserves_required_records_and_fails_closed(
    tmp_path: Path,
) -> None:
    _, bundle = _context(tmp_path)
    seed = max(bundle.pages, key=lambda page: len(page.beats))
    full = build_direction_stage_input(seed, _policy(64_000))
    reduced = build_direction_stage_input(
        seed,
        _policy(full.estimated_input_tokens - 20 + 256),
    )
    assert reduced.estimated_input_tokens < full.estimated_input_tokens
    assert reduced.payload["text"] == full.payload["text"]
    assert reduced.payload["segments"] == full.payload["segments"]
    assert reduced.payload["page"] == full.payload["page"]
    assert reduced.payload["design"]["approved"] == full.payload["design"]["approved"]
    assert (
        reduced.digest
        == build_direction_stage_input(seed, _policy(full.estimated_input_tokens - 20 + 256)).digest
    )

    with pytest.raises(GenerationInputError):
        build_direction_stage_input(seed, _policy(300))


def test_legacy_v1_seed_can_be_redirected_from_stored_capture_evidence(
    tmp_path: Path,
) -> None:
    from nemu_graph.domain.panel_direction import (
        DirectionPageSeedV1,
        decode_direction_seed,
        encode_direction_seed,
    )

    _, bundle = _context(tmp_path)
    current = bundle.pages[0]
    legacy = DirectionPageSeedV1.model_validate(
        {
            **current.model_dump(mode="json"),
            "schema_version": 1,
            "segments": [],
        }
    )
    assert encode_direction_seed(legacy) == encode_direction_seed(
        decode_direction_seed(encode_direction_seed(legacy))
    )
    payload = direction_payload(legacy)
    assert payload["segments"]
    stage_input = build_direction_stage_input(legacy, _policy())
    draft = DirectionPageDraftV1.model_validate(support.direction_reply_for_seed(legacy))
    decision = PANEL_DIRECTION_SPEC.normalize(draft, stage_input)
    page = materialize_direction_page(legacy, decision)
    assert page.schema_version == 2
    assert page.segments
    assert all(panel.segment is not None for panel in page.panels)


_DIRECTION_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "direction"


def _persisted_seed(page_number: int):
    from nemu_graph.domain.panel_direction import DirectionPageSeedV1

    raw = (_DIRECTION_FIXTURES / f"seed-page-{page_number}.json").read_text(encoding="utf-8")
    return DirectionPageSeedV1.model_validate(json.loads(raw))


def _persisted_reply(page_number: int) -> dict[str, object]:
    raw = (_DIRECTION_FIXTURES / "realistic-short-code-replies.json").read_text(encoding="utf-8")
    replies = json.loads(raw)
    assert isinstance(replies, dict)
    reply = replies[str(page_number)]
    assert isinstance(reply, dict)
    return reply


def _normalize_payload(
    payload: StageInput | dict[str, object],
    body: dict[str, object],
):
    stage_input = (
        payload
        if isinstance(payload, StageInput)
        else StageInput(
            payload=payload,
            messages=(),
            digest="",
            estimated_input_tokens=0,
        )
    )
    return PANEL_DIRECTION_SPEC.normalize(
        DirectionPageDraftV1.model_validate(body),
        stage_input,
    )


def test_persisted_seven_page_realistic_replies_generate_every_page() -> None:
    for page_number in range(1, 8):
        seed = _persisted_seed(page_number)
        decision = _normalize(seed, _persisted_reply(page_number))
        page = materialize_direction_page(seed, decision)

        assert page.page_number == page_number
        assert page.beats == seed.beats
        story = [panel for panel in page.panels if panel.role == "story"]
        flattened = [beat_id for panel in story for beat_id in panel.beat_ids]
        assert flattened == [beat.beat_id for beat in seed.beats]

        allocated = {
            allocation.event_id: allocation
            for panel in page.panels
            for allocation in panel.text_allocations
        }
        assert set(allocated) == {line.event_id for line in seed.text_ledger}
        for line in seed.text_ledger:
            assert allocated[line.event_id].text == line.payload
            assert allocated[line.event_id].sha256 == line.sha256
            assert allocated[line.event_id].kind == line.kind


def test_realistic_replies_derive_segments_text_and_canonical_groups() -> None:
    for page_number in range(1, 8):
        body = _persisted_reply(page_number)
        panels = body["b"]
        assert isinstance(panels, list)
        for panel in panels:
            assert isinstance(panel, dict)
            assert "s" not in panel
            assert "l" not in panel

    page_one = _normalize(_persisted_seed(1), _persisted_reply(1))
    assert page_one.panels[0].beat_aliases == (1, 2)

    page_four = _normalize(_persisted_seed(4), _persisted_reply(4))
    assert page_four.panels[0].segment == 1
    assert [(item.text_alias, item.region) for item in page_four.panels[0].texts] == [(1, 2)]
    assert page_four.panels[0].regions[1].kind == "dialogue"

    page_seven = _normalize(_persisted_seed(7), _persisted_reply(7))
    assert page_seven.panels[0].segment == 2
    assert [(item.text_alias, item.region) for item in page_seven.panels[0].texts] == [(1, 2)]


def test_beat_coverage_diagnostics_are_machine_readable() -> None:
    seed = _persisted_seed(1)

    missing = copy.deepcopy(_persisted_reply(1))
    missing_panels = missing["b"]
    assert isinstance(missing_panels, list)
    assert isinstance(missing_panels[0], dict)
    missing_panels[0]["b"] = [1]
    with pytest.raises(StageValidationError) as error:
        _normalize(seed, missing)
    caught = error.value
    assert caught.validation_class == "beat_coverage"
    assert caught.error_category == "missing_beats"
    assert caught.invariant == "beat.coverage.exact_once_in_order"
    assert caught.panel_index == 0
    assert caught.expected_beat_range == (1, 2)
    assert caught.actual_beat_aliases == (1,)

    duplicate = copy.deepcopy(_persisted_reply(1))
    duplicate_panels = duplicate["b"]
    assert isinstance(duplicate_panels, list)
    assert isinstance(duplicate_panels[1], dict)
    duplicate_panels[1]["r"] = "s"
    duplicate_panels[1]["b"] = [2]
    with pytest.raises(StageValidationError) as error:
        _normalize(seed, duplicate)
    caught = error.value
    assert caught.validation_class == "beat_coverage"
    assert caught.error_category == "duplicate_beats"
    assert caught.actual_beat_aliases == (1, 2, 2)

    reordered = copy.deepcopy(_persisted_reply(1))
    reordered_panels = reordered["b"]
    assert isinstance(reordered_panels, list)
    first = copy.deepcopy(reordered_panels[0])
    second = copy.deepcopy(reordered_panels[0])
    assert isinstance(first, dict) and isinstance(second, dict)
    first["b"] = [2]
    first["t"] = "s"
    first["i"] = "e"
    second["b"] = [1]
    second["t"] = "m"
    second["i"] = "m"
    reordered["b"] = [first, second]
    with pytest.raises(StageValidationError) as error:
        _normalize(seed, reordered)
    caught = error.value
    assert caught.validation_class == "beat_order"
    assert caught.error_category == "out_of_order_beats"
    assert caught.panel_index == 0
    assert caught.actual_beat_aliases == (2, 1)

    unknown = copy.deepcopy(_persisted_reply(1))
    unknown_panels = unknown["b"]
    assert isinstance(unknown_panels, list)
    assert isinstance(unknown_panels[0], dict)
    unknown_panels[0]["b"] = [1, 9]
    with pytest.raises(StageValidationError) as error:
        _normalize(seed, unknown)
    caught = error.value
    assert caught.validation_class == "beat_coverage"
    assert caught.error_category == "unknown_beat"
    assert caught.actual_beat_aliases == (1, 9)

    reaction_panels = _persisted_reply(1)["b"]
    assert isinstance(reaction_panels, list)
    reaction_only = {"schema_version": 1, "b": [copy.deepcopy(reaction_panels[1])]}
    with pytest.raises(StageValidationError) as error:
        _normalize(seed, reaction_only)
    caught = error.value
    assert caught.validation_class == "beat_coverage"
    assert caught.error_category == "no_story_panel"
    assert caught.invariant == "beat.coverage.story_required"
    assert caught.expected_beat_range == (1, 2)
    assert caught.actual_beat_aliases == ()


def test_supplemental_echo_diagnostics_reject_new_beat_references() -> None:
    reaction = _wire_panel(1, incoming="moment")
    reaction["r"] = "i"
    reaction["c"] = []
    reaction["e"] = []
    reaction["i"] = "neutral"
    reaction["g"] = []
    body, payload = _wire_body(
        [
            _wire_panel(1, incoming="start"),
            _wire_panel(2, incoming="moment"),
            reaction,
        ]
    )
    with pytest.raises(StageValidationError) as error:
        _normalize_payload(payload, body)
    caught = error.value
    assert caught.validation_class == "beat_coverage"
    assert caught.error_category == "supplemental_echo"
    assert caught.invariant == "beat.coverage.supplemental_echo"
    assert caught.panel_index == 2
    assert caught.actual_beat_aliases == (1,)


def test_segment_binding_is_derived_and_rejects_cross_scene_groups() -> None:
    body, payload = _wire_body(
        [
            _wire_panel(1, segment=2, incoming="start"),
            _wire_panel(2, segment=1, incoming="moment"),
        ]
    )
    decision = _normalize_payload(payload, body)
    assert [panel.segment for panel in decision.panels] == [1, 2]

    cross_scene: dict[str, object] = {
        "page": {"n": 1, "c": 1, "t": False, "r": []},
        "beats": [
            {"a": 1, "e": [1], "x": "One."},
            {"a": 2, "e": [2], "x": "Two."},
        ],
        "subjects": [],
        "text": [],
        "segments": [
            {"a": 1, "b": 1, "c": 1, "u": []},
            {"a": 2, "b": 2, "c": 2, "u": []},
        ],
        "design": {"approved": [], "text": []},
        "redirect": {"n": None, "p": None},
    }
    combined = _wire_panel(1, incoming="start")
    combined["b"] = [1, 2]
    combined["c"] = []
    combined["e"] = []
    with pytest.raises(StageValidationError) as error:
        _normalize_payload(cross_scene, {"schema_version": 1, "b": [combined]})
    caught = error.value
    assert caught.validation_class == "segment_binding"
    assert caught.error_category == "missing_segment"
    assert caught.invariant == "segment.binding"
    assert caught.panel_index == 0
    assert caught.actual_beat_aliases == (1, 2)


def test_multi_scene_singleton_requires_axis_reset() -> None:
    payload: dict[str, object] = {
        "page": {"n": 1, "c": 1, "t": False, "r": []},
        "beats": [{"a": 1, "e": [1], "x": "One cross-scene beat."}],
        "subjects": [],
        "text": [],
        "segments": [
            {"a": 1, "b": 1, "c": 1, "u": []},
            {"a": 2, "b": 1, "c": 2, "u": []},
        ],
        "design": {"approved": [], "text": []},
        "redirect": {"n": None, "p": None},
    }
    maintain = _wire_panel(1, segment=1, incoming="start", axis="maintain")
    maintain["c"] = []
    maintain["e"] = []
    body = {"schema_version": 1, "b": [maintain]}
    with pytest.raises(StageValidationError) as error:
        _normalize_payload(payload, body)
    caught = error.value
    assert caught.validation_class == "transition_contract"
    assert caught.error_category == "cross_scene_axis"
    assert caught.invariant == "axis.cross_scene_singleton"
    assert caught.segment_alias == 1
    assert caught.scene_alias == 1

    reset = _wire_panel(1, segment=1, incoming="start", axis="reset")
    reset["c"] = []
    reset["e"] = []
    body = {"schema_version": 1, "b": [reset]}
    decision = _normalize_payload(payload, body)
    assert decision.panels[0].axis == "reset"


def test_page_owned_transitions_and_reveals_are_derived() -> None:
    page_two = _persisted_seed(2)
    body = copy.deepcopy(_persisted_reply(2))
    panels = body["b"]
    assert isinstance(panels, list)
    assert isinstance(panels[0], dict)
    panels[0]["t"] = "s"
    panels[0]["i"] = "maintain"
    decision = _normalize(page_two, body)
    assert decision.panels[0].incoming_transition == "page_turn"

    page_one = _persisted_seed(1)
    late_start = copy.deepcopy(_persisted_reply(1))
    late_panels = late_start["b"]
    assert isinstance(late_panels, list)
    assert isinstance(late_panels[1], dict)
    late_panels[1]["t"] = "s"
    decision = _normalize(page_one, late_start)
    assert decision.panels[0].incoming_transition == "start"
    assert decision.panels[1].incoming_transition == "moment"

    bad_turn = copy.deepcopy(_persisted_reply(1))
    turn_panels = bad_turn["b"]
    assert isinstance(turn_panels, list)
    assert isinstance(turn_panels[0], dict)
    turn_panels[0]["o"] = "h"
    with pytest.raises(StageValidationError) as error:
        _normalize(page_one, bad_turn)
    caught = error.value
    assert caught.validation_class == "transition_contract"
    assert caught.error_category == "turn_out_placement"
    assert caught.invariant == "turn_out.page_end"
    assert caught.panel_index == 0
    assert caught.page_number == 1
    assert caught.actual == "hold"

    reveal_seed = type(page_one).model_validate(
        {**page_one.model_dump(mode="json"), "reveal_event_ids": [1]}
    )
    missing_reveal = copy.deepcopy(_persisted_reply(1))
    decision = _normalize(reveal_seed, missing_reveal)
    assert decision.panels[0].reveal == "reveal"
    assert all(panel.reveal == "none" for panel in decision.panels[1:])

    no_reveal = copy.deepcopy(_persisted_reply(1))
    no_reveal_panels = no_reveal["b"]
    assert isinstance(no_reveal_panels, list)
    assert isinstance(no_reveal_panels[0], dict)
    no_reveal_panels[0]["v"] = "r"
    decision = _normalize(page_one, no_reveal)
    assert all(panel.reveal == "none" for panel in decision.panels)


def test_multiple_dialogue_allocations_are_derived_in_source_order() -> None:
    payload: dict[str, object] = {
        "page": {"n": 1, "c": 1, "t": False, "r": []},
        "beats": [{"a": 1, "e": [1], "x": "Two lines."}],
        "subjects": [],
        "text": [
            {"a": 1, "e": 1, "k": "dialogue", "p": "One."},
            {"a": 2, "e": 1, "k": "dialogue", "p": "Two."},
        ],
        "segments": [{"a": 1, "b": 1, "c": 1, "u": []}],
        "design": {"approved": [], "text": []},
        "redirect": {"n": None, "p": None},
    }
    panel = _wire_panel(1, incoming="start")
    panel["c"] = []
    panel["e"] = []
    panel["g"] = ["u", "a", "l"]
    body = {"schema_version": 1, "b": [panel]}
    decision = _normalize_payload(payload, body)
    assert [(item.text_alias, item.region) for item in decision.panels[0].texts] == [
        (1, 2),
        (2, 3),
    ]
    assert [region.preference for region in decision.panels[0].regions] == [
        "upper",
        "any",
        "lower",
    ]


def test_valid_camera_and_eyeline_arrangement_is_accepted() -> None:
    panel = _wire_panel(
        1,
        incoming="start",
        camera="w",
        angle="s",
        blocking=[
            [1, "left", "foreground"],
            [2, "right", "background"],
        ],
        eyelines=[[1, "right", 2], [2, "left", 1]],
    )
    body, payload = _wire_body([panel])
    decision = _normalize_payload(payload, body)
    assert decision.panels[0].camera_angle == "over_shoulder"
    assert [(item.subject_alias, item.lane) for item in decision.panels[0].blocking] == [
        (1, "left"),
        (2, "right"),
    ]
    assert [(item.subject_alias, item.look) for item in decision.panels[0].eyelines] == [
        (1, "right"),
        (2, "left"),
    ]


def test_gateway_persists_alias_level_beat_coverage_findings() -> None:
    seed = _persisted_seed(1)
    body = copy.deepcopy(_persisted_reply(1))
    panels = body["b"]
    assert isinstance(panels, list)
    assert isinstance(panels[0], dict)
    panels[0]["b"] = [1]

    stage_input = build_direction_stage_input(seed, _policy())
    policy = _gateway_policy(repair_credits=0, output_token_ceiling=1024)
    store = MemoryGenerationStore()
    provider = FixtureLLMProvider([_gateway_reply(body)])
    gateway = _gateway(store, provider, policy)
    with pytest.raises(StructuredOutputExhaustedError) as excinfo:
        gateway.generate(
            _gateway_context(
                spec=PANEL_DIRECTION_SPEC,
                stage_input=stage_input,
                policy=policy,
            )
        )
    finding = excinfo.value.findings[0]
    assert finding["code"] == "beat_coverage"
    assert finding["category"] == "missing_beats"
    assert finding["invariant"] == "beat.coverage.exact_once_in_order"
    assert finding["panel_index"] == 0
    assert finding["expected_beat_range"] == [1, 2]
    assert finding["actual_beat_aliases"] == [1]
    rendered = json.dumps(finding)
    assert "Rain" not in rendered
    assert "Aoi" not in rendered


def test_direction_repair_hint_carries_alias_level_diagnostics() -> None:
    from nemu_graph.domain.execution import ExecutionControl
    from nemu_graph.generation.models import StructuredLLMResult, TokenUsage

    seed = _persisted_seed(1)
    stage_input = build_direction_stage_input(seed, _policy())
    bad = copy.deepcopy(_persisted_reply(1))
    bad_panels = bad["b"]
    assert isinstance(bad_panels, list)
    assert isinstance(bad_panels[0], dict)
    bad_panels[0]["b"] = [1]
    good = _persisted_reply(1)
    seen: list[tuple[str, ...]] = []

    def factory(request, execution: ExecutionControl) -> StructuredLLMResult:
        del execution
        seen.append(tuple(message.content for message in request.messages))
        body = bad if len(seen) == 1 else good
        return StructuredLLMResult(
            text=json.dumps(body, ensure_ascii=False, separators=(",", ":")),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=100, output_tokens=50, total_tokens=150),
            latency_ms=1,
        )

    provider = FixtureLLMProvider(factory=factory)
    policy = _gateway_policy(
        repair_credits=1,
        input_token_ceiling=8192,
        output_token_ceiling=1024,
    )
    store = MemoryGenerationStore()
    gateway = _gateway(store, provider, policy)
    outcome = gateway.generate(
        _gateway_context(
            spec=PANEL_DIRECTION_SPEC,
            stage_input=stage_input,
            policy=policy,
        )
    )
    assert outcome.disposition == "completed"
    assert len(seen) == 2
    repair = json.loads(seen[1][-1])
    assert repair["repair"]["validation_class"] == "beat_coverage"
    assert repair["repair"]["category"] == "missing_beats"
    assert repair["repair"]["panel_index"] == 0
    assert repair["repair"]["expected_beat_range"] == [1, 2]
    assert repair["repair"]["actual_beat_aliases"] == [1]
    assert "Rain" not in seen[1][-1]
    assert "Aoi" not in seen[1][-1]


def test_empty_subject_catalog_repairs_invented_blocking_to_a_valid_reply() -> None:
    from nemu_graph.domain.execution import ExecutionControl
    from nemu_graph.generation.models import StructuredLLMResult, TokenUsage

    seed = _persisted_seed(1)
    assert seed.subjects == ()
    valid = _persisted_reply(1)
    invented = copy.deepcopy(valid)
    story = next(panel for panel in invented["b"] if panel["r"] in ("s", "story"))
    story["c"] = [[1, "center", "middle"]]
    story["e"] = []

    seen: list[tuple[str, ...]] = []

    def factory(request, execution: ExecutionControl) -> StructuredLLMResult:
        del execution
        seen.append(tuple(message.content for message in request.messages))
        body = invented if len(seen) == 1 else valid
        return StructuredLLMResult(
            text=json.dumps(body, ensure_ascii=False, separators=(",", ":")),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=100, output_tokens=50, total_tokens=150),
            latency_ms=1,
        )

    provider = FixtureLLMProvider(factory=factory)
    policy = _gateway_policy(
        repair_credits=1,
        input_token_ceiling=8192,
        output_token_ceiling=1024,
    )
    store = MemoryGenerationStore()
    gateway = _gateway(store, provider, policy)
    outcome = gateway.generate(
        _gateway_context(
            spec=PANEL_DIRECTION_SPEC,
            stage_input=build_direction_stage_input(seed, _policy()),
            policy=policy,
        )
    )

    assert outcome.disposition == "completed"
    assert outcome.attempts == 2
    assert len(seen) == 2
    attempts = store.attempts("e" * 64)
    assert [attempt.outcome for attempt in attempts] == ["invalid", "completed"]
    assert attempts[0].error_code == "character_reference"
    repair = json.loads(seen[1][-1])
    assert repair["repair"]["validation_class"] == "character_reference"
    assert repair["repair"]["category"] == "blocking_subject"
    assert repair["repair"]["invariant"] == "subject.segment_scope"


def test_direction_repair_prompt_preserves_schema_and_required_fields() -> None:
    from nemu_graph.domain.execution import ExecutionControl
    from nemu_graph.generation.models import StructuredLLMResult, TokenUsage

    seed = _persisted_seed(1)
    valid = _persisted_reply(1)
    flattened = copy.deepcopy(valid)
    flattened_story = next(panel for panel in flattened["b"] if panel["r"] in ("s", "story"))
    flattened_story["c"] = [1, "center", "middle"]

    seen: list[tuple[str, ...]] = []

    def factory(request, execution: ExecutionControl) -> StructuredLLMResult:
        del execution
        seen.append(tuple(message.content for message in request.messages))
        body = flattened if len(seen) == 1 else valid
        return StructuredLLMResult(
            text=json.dumps(body, ensure_ascii=False, separators=(",", ":")),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=100, output_tokens=50, total_tokens=150),
            latency_ms=1,
        )

    provider = FixtureLLMProvider(factory=factory)
    policy = _gateway_policy(
        repair_credits=1,
        input_token_ceiling=8192,
        output_token_ceiling=1024,
    )
    stage_input = build_direction_stage_input(seed, _policy())
    gateway = _gateway(MemoryGenerationStore(), provider, policy)
    outcome = gateway.generate(
        _gateway_context(spec=PANEL_DIRECTION_SPEC, stage_input=stage_input, policy=policy)
    )

    assert outcome.disposition == "completed"
    assert len(seen) == 2
    assert seen[1][0] == stage_input.messages[0].content
    assert seen[1][1] == stage_input.messages[1].content
    user = seen[1][1]
    schema_text = user.split("<output_schema>\n", 1)[1].split("\n</output_schema>", 1)[0]
    schema = json.loads(schema_text)
    assert schema["required"] == ["schema_version", "b"]
    panel = schema["properties"]["b"]["items"]
    assert panel["required"] == ["b", "r", "f", "a", "x", "m", "h", "p"]
    assert panel["properties"]["c"]["type"] == "array"
    assert panel["properties"]["c"]["items"]["type"] == "array"
    assert panel["properties"]["c"]["items"]["prefixItems"][0]["type"] == "integer"
    assert panel["properties"]["e"]["type"] == "array"
    assert panel["properties"]["e"]["items"]["type"] == "array"
    assert "repair" not in schema["properties"]

    repair = json.loads(seen[1][-1])
    assert repair["repair"]["field_path"] == "b.0.c.0"
    assert repair["repair"]["category"] == "type"
    instruction = repair["instruction"]
    assert "satisfying the supplied JSON Schema and all required fields" in instruction


def test_direction_repair_corrects_eyeline_and_preserves_page_seven_contract() -> None:
    from nemu_graph.domain.execution import ExecutionControl
    from nemu_graph.generation.models import StructuredLLMResult, TokenUsage

    seed = _persisted_seed(7)
    valid = _persisted_reply(7)
    invalid = copy.deepcopy(valid)
    story = next(panel for panel in invalid["b"] if panel["r"] in ("s", "story"))
    story["e"] = [[1, "l", 1]]

    seen: list[tuple[str, ...]] = []

    def factory(request, execution: ExecutionControl) -> StructuredLLMResult:
        del execution
        seen.append(tuple(message.content for message in request.messages))
        body = invalid if len(seen) == 1 else valid
        return StructuredLLMResult(
            text=json.dumps(body, ensure_ascii=False, separators=(",", ":")),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=100, output_tokens=50, total_tokens=150),
            latency_ms=1,
        )

    policy = _gateway_policy(
        repair_credits=1,
        input_token_ceiling=5120,
        output_token_ceiling=4096,
    )
    stage_input = build_direction_stage_input(seed, _policy())
    gateway = _gateway(MemoryGenerationStore(), FixtureLLMProvider(factory=factory), policy)
    outcome = gateway.generate(
        _gateway_context(spec=PANEL_DIRECTION_SPEC, stage_input=stage_input, policy=policy)
    )

    assert outcome.disposition == "completed"
    assert outcome.attempts == 2
    repair = json.loads(seen[1][-1])
    assert repair["repair"]["validation_class"] == "contradictory_eyeline"
    assert repair["repair"]["category"] == "self_target"
    assert repair["repair"]["invariant"] == "eyeline.target_not_self"
    assert repair["repair"]["page_number"] == 7
    assert repair["repair"]["panel_index"] == 0
    assert repair["repair"]["subject_alias"] == 1
    assert repair["repair"]["target_alias"] == 1
    assert repair["repair"]["actual_relationship"] == "target_alias == subject_alias"
    assert "Under the first streetlight" not in seen[1][-1]
    assert "また明日" not in seen[1][-1]

    output = outcome.output
    assert output.page_number == 7
    assert output.panels[0].beat_aliases == (1, 2)
    assert [
        (look.subject_alias, look.look, look.target_alias) for look in output.panels[0].eyelines
    ] == [(1, "averted", None)]
    assert output.panels[0].action_focus
    assert output.panels[0].emotional_intent
    assert output.panels[0].texts
    assert output.panels[0].regions

    schema = json.loads(
        seen[1][1].split("<output_schema>\n", 1)[1].split("\n</output_schema>", 1)[0]
    )
    panel_schema = schema["properties"]["b"]["items"]
    assert panel_schema["required"] == ["b", "r", "f", "a", "x", "m", "h", "p"]
    assert panel_schema["properties"]["c"]["items"]["prefixItems"][0]["type"] == "integer"
    assert len(panel_schema["properties"]["c"]["items"]["prefixItems"]) == 3
    assert panel_schema["properties"]["e"]["items"]["prefixItems"][2]["anyOf"][1]["type"] == "null"
    assert len(panel_schema["properties"]["e"]["items"]["prefixItems"]) == 3


@pytest.mark.parametrize(
    ("mutation", "field_path", "category"),
    (
        ("angle", "b.0.a", "enum"),
        ("nested_array", "b.0.c.0", "type"),
    ),
)
def test_malformed_eyeline_repair_is_rejected_with_precise_diagnostics(
    mutation: str, field_path: str, category: str
) -> None:
    from nemu_graph.domain.execution import ExecutionControl
    from nemu_graph.generation.models import StructuredLLMResult, TokenUsage

    seed = _persisted_seed(7)
    valid = _persisted_reply(7)
    invalid = copy.deepcopy(valid)
    story = next(panel for panel in invalid["b"] if panel["r"] in ("s", "story"))
    story["e"] = [[1, "l", 1]]
    malformed = copy.deepcopy(valid)
    malformed_story = next(panel for panel in malformed["b"] if panel["r"] in ("s", "story"))
    invalid_literal = "not_an_angle"
    if mutation == "angle":
        malformed_story["a"] = invalid_literal
    else:
        malformed_story["c"] = [1, "l", "m"]

    seen = 0

    def factory(request, execution: ExecutionControl) -> StructuredLLMResult:
        nonlocal seen
        del request, execution
        body = invalid if seen == 0 else malformed
        seen += 1
        return StructuredLLMResult(
            text=json.dumps(body, ensure_ascii=False, separators=(",", ":")),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=100, output_tokens=50, total_tokens=150),
            latency_ms=1,
        )

    policy = _gateway_policy(
        repair_credits=1,
        input_token_ceiling=5120,
        output_token_ceiling=4096,
    )
    stage_input = build_direction_stage_input(seed, _policy())
    gateway = _gateway(MemoryGenerationStore(), FixtureLLMProvider(factory=factory), policy)
    with pytest.raises(StructuredOutputExhaustedError) as excinfo:
        gateway.generate(
            _gateway_context(spec=PANEL_DIRECTION_SPEC, stage_input=stage_input, policy=policy)
        )

    finding = excinfo.value.findings[0]
    assert finding["code"] == "schema_mismatch"
    assert finding["schema"] == "DirectionPageDraftV1"
    assert finding["field_path"] == field_path
    assert finding["category"] == category
    assert finding["expected"]
    assert invalid_literal not in json.dumps(finding)


def test_gateway_persists_eyeline_alias_and_relationship_diagnostics() -> None:
    seed = _persisted_seed(7)
    invalid = copy.deepcopy(_persisted_reply(7))
    story = next(panel for panel in invalid["b"] if panel["r"] in ("s", "story"))
    story["e"] = [[1, "l", 1]]

    policy = _gateway_policy(
        repair_credits=0,
        input_token_ceiling=5120,
        output_token_ceiling=4096,
    )
    stage_input = build_direction_stage_input(seed, _policy())
    gateway = _gateway(
        MemoryGenerationStore(),
        FixtureLLMProvider([_gateway_reply(invalid)]),
        policy,
    )
    with pytest.raises(StructuredOutputExhaustedError) as excinfo:
        gateway.generate(
            _gateway_context(spec=PANEL_DIRECTION_SPEC, stage_input=stage_input, policy=policy)
        )

    finding = excinfo.value.findings[0]
    assert finding["code"] == "contradictory_eyeline"
    assert finding["category"] == "self_target"
    assert finding["invariant"] == "eyeline.target_not_self"
    assert finding["page_number"] == 7
    assert finding["panel_index"] == 0
    assert finding["subject_alias"] == 1
    assert finding["target_alias"] == 1
    assert finding["expected_relationship"] == "target_alias != subject_alias"
    assert finding["actual_relationship"] == "target_alias == subject_alias"
    assert "Under the first streetlight" not in json.dumps(finding)


def test_page_one_heading_only_beat_can_be_staged_as_supplemental() -> None:
    seed = _persisted_seed(1)
    story = _wire_panel(2, incoming="start")
    story["c"] = []
    story["e"] = []
    story["g"] = []
    reaction = _wire_panel(1, incoming="moment")
    reaction["r"] = "r"
    reaction["c"] = []
    reaction["e"] = []
    reaction["i"] = "neutral"
    reaction["g"] = []

    decision = _normalize(seed, {"schema_version": 1, "b": [story, reaction]})
    assert decision.panels[0].beat_aliases == (1, 2)
    assert decision.panels[1].beat_aliases == (2,)
    page = materialize_direction_page(seed, decision)
    assert page.panels[0].role == "story"
    assert page.panels[1].role == "reaction"


def test_omitted_heading_only_beat_is_attached_not_dropped() -> None:
    seed = _persisted_seed(1)
    story = _wire_panel(2, incoming="start")
    story["c"] = []
    story["e"] = []
    story["g"] = []
    reaction = _wire_panel(2, incoming="moment")
    reaction["r"] = "i"
    reaction["c"] = []
    reaction["e"] = []
    reaction["i"] = "neutral"
    reaction["g"] = []

    decision = _normalize(seed, {"schema_version": 1, "b": [story, reaction]})
    assert decision.panels[0].beat_aliases == (1, 2)
    page = materialize_direction_page(seed, decision)
    assert [beat.alias for beat in page.beats] == [1, 2]


@pytest.mark.parametrize("page_number", range(1, 8))
def test_opening_transition_is_page_position_owned(page_number: int) -> None:
    seed = _persisted_seed(page_number)
    expected = "start" if page_number == 1 else "page_turn"
    for code in _TRANSITION_CODES.values():
        body = copy.deepcopy(_persisted_reply(page_number))
        panels = body["b"]
        assert isinstance(panels, list) and isinstance(panels[0], dict)
        panels[0]["t"] = code
        decision = _normalize(seed, body)
        assert decision.panels[0].incoming_transition == expected


@pytest.mark.parametrize("page_number", range(1, 8))
def test_later_page_markers_are_normalized_to_derived_cuts(page_number: int) -> None:
    seed = _persisted_seed(page_number)
    body = copy.deepcopy(_persisted_reply(page_number))
    panels = body["b"]
    assert isinstance(panels, list)
    for panel in panels[1:]:
        assert isinstance(panel, dict)
        panel["t"] = "p"
    decision = _normalize(seed, body)
    assert all(
        panel.incoming_transition not in ("start", "page_turn") for panel in decision.panels[1:]
    )


@pytest.mark.parametrize("page_number", range(1, 8))
@pytest.mark.parametrize("axis", ["e", "m", "r", "n"])
def test_first_panel_axis_is_not_forced_to_one_metadata_value(page_number: int, axis: str) -> None:
    seed = _persisted_seed(page_number)
    body = copy.deepcopy(_persisted_reply(page_number))
    panels = body["b"]
    assert isinstance(panels, list) and isinstance(panels[0], dict)
    panels[0]["i"] = axis
    decision = _normalize(seed, body)
    assert (
        decision.panels[0].axis
        == {
            "e": "establish",
            "m": "maintain",
            "r": "reset",
            "n": "neutral",
        }[axis]
    )
    assert materialize_direction_page(seed, decision).page_number == page_number


def test_scene_cut_rejects_axis_maintain_with_machine_readable_evidence() -> None:
    payload: dict[str, object] = {
        "page": {"n": 1, "c": 1, "t": False, "r": []},
        "beats": [
            {"a": 1, "e": [1], "x": "One."},
            {"a": 2, "e": [2], "x": "Two."},
        ],
        "subjects": [],
        "text": [],
        "segments": [
            {"a": 1, "b": 1, "c": 1, "u": []},
            {"a": 2, "b": 2, "c": 2, "u": []},
        ],
        "design": {"approved": [], "text": []},
        "redirect": {"n": None, "p": None},
    }
    first = _wire_panel(1, incoming="start", axis="establish")
    first["c"] = []
    first["e"] = []
    second = _wire_panel(2, incoming="moment", axis="maintain")
    second["c"] = []
    second["e"] = []
    with pytest.raises(StageValidationError) as error:
        _normalize_payload(payload, {"schema_version": 1, "b": [first, second]})
    caught = error.value
    assert caught.validation_class == "transition_contract"
    assert caught.error_category == "axis_scene_cut"
    assert caught.invariant == "axis.scene_cut"
    assert caught.page_number == 1
    assert caught.panel_index == 1
    assert caught.actual == "maintain"


def test_explicit_axis_reset_is_allowed_without_a_scene_cut() -> None:
    flipped = _wire_panel(
        3,
        incoming="moment",
        axis="maintain",
        lane_one="right",
        lane_two="left",
        look_one="left",
        look_two="right",
    )
    body, payload = _wire_body(
        [
            _wire_panel(1, incoming="start", axis="establish"),
            _wire_panel(2, incoming="moment", axis="reset"),
            flipped,
        ]
    )
    decision = _normalize_payload(payload, body)
    assert [panel.axis for panel in decision.panels] == ["establish", "reset", "maintain"]


def test_eyelines_are_optional_but_named_targets_derive_look() -> None:
    optional = _wire_panel(1, incoming="start")
    optional["e"] = []
    body, payload = _wire_body([optional])
    decision = _normalize_payload(payload, body)
    assert decision.panels[0].blocking
    assert decision.panels[0].eyelines == ()

    named = _wire_panel(1, incoming="start")
    named["e"] = [[1, "left", 2], [2, "left", 1]]
    body, payload = _wire_body([named])
    decision = _normalize_payload(payload, body)
    assert [(look.subject_alias, look.look) for look in decision.panels[0].eyelines] == [
        (1, "right"),
        (2, "left"),
    ]


def test_region_preferences_never_change_source_owned_region_structure() -> None:
    preference_sets = ([], ["l"], ["u", "a"], ["a"] * 10)
    for page_number in range(1, 8):
        seed = _persisted_seed(page_number)
        baseline = _normalize(seed, _persisted_reply(page_number))
        for preferences in preference_sets:
            body = copy.deepcopy(_persisted_reply(page_number))
            panels = body["b"]
            assert isinstance(panels, list)
            for panel in panels:
                assert isinstance(panel, dict)
                panel["g"] = preferences
            decision = _normalize(seed, body)
            for expected, actual in zip(baseline.panels, decision.panels, strict=True):
                assert [region.kind for region in expected.regions] == [
                    region.kind for region in actual.regions
                ]
                assert expected.texts == actual.texts


def test_gateway_persists_transition_invariant_page_and_actual() -> None:
    seed = _persisted_seed(1)
    body = copy.deepcopy(_persisted_reply(1))
    panels = body["b"]
    assert isinstance(panels, list) and isinstance(panels[0], dict)
    panels[0]["o"] = "h"

    stage_input = build_direction_stage_input(seed, _policy())
    policy = _gateway_policy(repair_credits=0, output_token_ceiling=1024)
    store = MemoryGenerationStore()
    provider = FixtureLLMProvider([_gateway_reply(body)])
    gateway = _gateway(store, provider, policy)
    with pytest.raises(StructuredOutputExhaustedError) as excinfo:
        gateway.generate(
            _gateway_context(
                spec=PANEL_DIRECTION_SPEC,
                stage_input=stage_input,
                policy=policy,
            )
        )
    finding = excinfo.value.findings[0]
    assert finding["code"] == "transition_contract"
    assert finding["category"] == "turn_out_placement"
    assert finding["invariant"] == "turn_out.page_end"
    assert finding["page_number"] == 1
    assert finding["panel_index"] == 0
    assert finding["actual"] == "hold"


def test_transition_validator_diagnostics_cover_each_invariant() -> None:
    seed = _persisted_seed(1)
    stage_input = build_direction_stage_input(seed, _policy())
    decision = _normalize(seed, _persisted_reply(1))

    opening = decision.model_copy(
        update={
            "panels": (
                decision.panels[0].model_copy(update={"incoming_transition": "moment"}),
                *decision.panels[1:],
            )
        }
    )
    with pytest.raises(StageValidationError) as error:
        validate_direction_decision(opening, stage_input)
    assert error.value.invariant == "transition.page_opening"
    assert error.value.page_number == 1
    assert error.value.panel_index == 0
    assert error.value.actual == "moment"

    later = decision.model_copy(
        update={
            "panels": (
                decision.panels[0],
                decision.panels[1].model_copy(update={"incoming_transition": "start"}),
            )
        }
    )
    with pytest.raises(StageValidationError) as error:
        validate_direction_decision(later, stage_input)
    assert error.value.invariant == "transition.later_panels"
    assert error.value.panel_index == 1
    assert error.value.actual == "start"

    unexpected_reveal = decision.model_copy(
        update={
            "panels": (
                decision.panels[0].model_copy(update={"reveal": "reveal"}),
                *decision.panels[1:],
            )
        }
    )
    with pytest.raises(StageValidationError) as error:
        validate_direction_decision(unexpected_reveal, stage_input)
    assert error.value.invariant == "reveal.source_owned"
    assert error.value.panel_index == 0

    reveal_seed = type(seed).model_validate(
        {**seed.model_dump(mode="json"), "reveal_event_ids": [1]}
    )
    reveal_input = build_direction_stage_input(reveal_seed, _policy())
    reveal_decision = _normalize(reveal_seed, _persisted_reply(1))
    missing = reveal_decision.model_copy(
        update={
            "panels": (
                reveal_decision.panels[0].model_copy(update={"reveal": "none"}),
                *reveal_decision.panels[1:],
            )
        }
    )
    with pytest.raises(StageValidationError) as error:
        validate_direction_decision(missing, reveal_input)
    assert error.value.invariant == "reveal.first_story_panel"
    assert error.value.panel_index == 0


def test_persisted_seven_pages_form_a_complete_publishable_manifest() -> None:
    seeds = tuple(_persisted_seed(page_number) for page_number in range(1, 8))
    pages = []
    for seed in seeds:
        decision = _normalize(seed, _persisted_reply(seed.page_number))
        page = materialize_direction_page(seed, decision)
        encoded = encode_page_direction(page)
        assert decode_page_direction(encoded) == page
        pages.append(page)

    refs = make_page_refs(seeds, tuple(pages))
    assert [ref.page_number for ref in refs] == list(range(1, 8))
    assert all(
        ref.page_sha256 == page_direction_digest(encode_page_direction(page))
        for ref, page in zip(refs, pages, strict=True)
    )
    manifest, direction_id, payload = build_manifest(
        project_id=seeds[0].project_id,
        chapter_id=seeds[0].chapter_id,
        base_revision_id=seeds[0].base_revision_id,
        visual_revision_id=seeds[0].visual_revision_id,
        story_plan_id=seeds[0].story_plan_id,
        continuity_id=seeds[0].continuity_id,
        pages=refs,
    )
    assert len(direction_id) == 64
    assert decode_panel_direction_manifest(payload) == manifest
    assert all(page.page_count == 7 for page in pages)


def test_omitted_heading_inside_a_group_is_repaired_in_place() -> None:
    payload: dict[str, object] = {
        "page": {"n": 1, "c": 1, "t": False, "r": []},
        "beats": [
            {"a": 1, "e": [1], "x": "One."},
            {"a": 2, "e": [2], "x": "## Two"},
            {"a": 3, "e": [3], "x": "Three."},
        ],
        "subjects": [],
        "text": [],
        "segments": [
            {"a": 1, "b": 1, "c": 1, "u": []},
            {"a": 2, "b": 2, "c": 1, "u": []},
            {"a": 3, "b": 3, "c": 1, "u": []},
        ],
        "design": {"approved": [], "text": []},
        "redirect": {"n": None, "p": None},
    }
    panel = _wire_panel(1, incoming="start")
    panel["b"] = [1, 3]
    panel["c"] = []
    panel["e"] = []
    decision = _normalize_payload(payload, {"schema_version": 1, "b": [panel]})
    assert decision.panels[0].beat_aliases == (1, 2, 3)


def test_seven_persisted_pages_pass_the_structured_gateway() -> None:
    policy = _gateway_policy(
        repair_credits=0,
        input_token_ceiling=64_000,
        output_token_ceiling=1024,
    )
    store = MemoryGenerationStore()
    provider = FixtureLLMProvider(
        [_gateway_reply(_persisted_reply(page_number)) for page_number in range(1, 8)]
    )
    gateway = _gateway(store, provider, policy)
    for page_number in range(1, 8):
        seed = _persisted_seed(page_number)
        stage_input = build_direction_stage_input(seed, _policy())
        outcome = gateway.generate(
            _gateway_context(
                spec=PANEL_DIRECTION_SPEC,
                stage_input=stage_input,
                policy=policy,
                effect=f"{page_number:064x}",
            )
        )
        assert outcome.output.page_number == page_number
        assert outcome.disposition == "completed"


def test_cross_scene_reset_is_allowed_after_a_non_neutral_panel() -> None:
    payload: dict[str, object] = {
        "page": {"n": 1, "c": 1, "t": False, "r": []},
        "beats": [
            {"a": 1, "e": [1], "x": "One."},
            {"a": 2, "e": [2], "x": "Two."},
        ],
        "subjects": [],
        "text": [],
        "segments": [
            {"a": 1, "b": 1, "c": 1, "u": []},
            {"a": 2, "b": 2, "c": 1, "u": []},
            {"a": 3, "b": 2, "c": 2, "u": []},
        ],
        "design": {"approved": [], "text": []},
        "redirect": {"n": None, "p": None},
    }
    first = _wire_panel(1, incoming="start", axis="establish")
    first["c"] = []
    first["e"] = []
    second = _wire_panel(2, incoming="moment", axis="reset")
    second["c"] = []
    second["e"] = []
    decision = _normalize_payload(payload, {"schema_version": 1, "b": [first, second]})
    assert [panel.axis for panel in decision.panels] == ["establish", "reset"]
