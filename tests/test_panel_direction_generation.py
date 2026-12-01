"""Offline creative panel-direction normalization and materialization."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import support

from nemu_graph.errors import GenerationInputError
from nemu_graph.generation.panel_direction_stages import (
    PANEL_DIRECTION_SPEC,
    DirectionPageDraftV1,
    StageValidationError,
)
from nemu_graph.generation.stages import StageInput
from nemu_graph.services.generation_gateway import GenerationPolicy
from nemu_graph.services.panel_direction import (
    build_direction_seed,
    build_direction_stage_input,
    direction_payload,
    materialize_direction_page,
)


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
        "f": "wide",
        "a": "eye_level",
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
        "g": [["f", "a"]],
    }


def _wire_body(
    panels: list[dict[str, object]], *, page: int = 1
) -> tuple[dict[str, object], StageInput]:
    payload = _synthetic_payload(page=page)
    used = sorted({int(beat) for panel in panels for beat in panel["b"]})
    payload["beats"] = [beat for beat in payload["beats"] if beat["a"] in used]
    payload["segments"] = [
        segment for segment in payload["segments"] if segment["b"] in used
    ]
    payload["page"]["r"] = []  # type: ignore[index]
    body = {"b": panels}
    stage_input = StageInput(
        payload=payload,
        messages=(),
        digest="",
        estimated_input_tokens=0,
    )
    return body, stage_input


def _synthetic_normalize(
    panels: list[dict[str, object]], *, page: int = 1
):
    body, stage_input = _wire_body(panels, page=page)
    draft = DirectionPageDraftV1.model_validate(body)
    return PANEL_DIRECTION_SPEC.normalize(draft, stage_input)


def test_rejects_missing_beats_and_unknown_text(tmp_path: Path) -> None:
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

    text_mut = copy.deepcopy(body)
    first_story = next(panel for panel in text_mut["b"] if panel["r"] == "story")
    if not first_story["l"]:
        pytest.skip("fixture page has no text")
    first_story["l"][0][0] = 999
    with pytest.raises(StageValidationError) as error:
        _normalize(seed, text_mut)
    assert error.value.validation_class == "text_coverage"


def test_rejects_missing_region_and_unsupported_character(tmp_path: Path) -> None:
    _, bundle = _context(tmp_path)
    seed = max(bundle.pages, key=lambda page: len(page.beats))
    body = _reply(seed)
    mut = copy.deepcopy(body)
    first_story = next(panel for panel in mut["b"] if panel["r"] == "story")
    if not first_story["l"]:
        pytest.skip("fixture page has no text")
    first_story["g"] = first_story["g"][:1]
    with pytest.raises(StageValidationError) as error:
        _normalize(seed, mut)
    assert error.value.validation_class == "missing_text_region"

    character_mut = copy.deepcopy(body)
    first = next(panel for panel in character_mut["b"] if panel["r"] == "story")
    first["c"] = [[99, "center", "middle"]]
    first["e"] = []
    with pytest.raises(StageValidationError) as error:
        _normalize(seed, character_mut)
    assert error.value.validation_class == "character_reference"


def test_rejects_contradictory_eyelines_and_unmotivated_axis_flip() -> None:
    flipped = _wire_panel(1, axis="establish", incoming="start")
    flipped["e"] = [
        [1, "left", 2],
        [2, "left", 1],
    ]
    with pytest.raises(StageValidationError) as error:
        _synthetic_normalize([flipped])
    assert error.value.validation_class == "contradictory_eyeline"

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
    assert reduced.digest == build_direction_stage_input(
        seed, _policy(full.estimated_input_tokens - 20 + 256)
    ).digest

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
