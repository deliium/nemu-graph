"""Pure deterministic ComfyUI panel prompt assembly over validated direction."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest
import support

from nemu_graph.domain.panel_direction import (
    BlockingEntryV1,
    DirectionDesignPinV1,
    DirectionDesignRecordV1,
    EyelineEntryV1,
    PageDirectionV1,
    design_pin_digest,
    design_text_digest,
)
from nemu_graph.domain.values import VersionRef
from nemu_graph.errors import InvalidDataError, NotFoundError
from nemu_graph.generation.panel_direction_stages import PANEL_DIRECTION_SPEC, DirectionPageDraftV1
from nemu_graph.integrations.panel_prompt import (
    MANGA_STORYBOARD_NEGATIVE,
    MANGA_STORYBOARD_POSITIVE,
    MANGA_STORYBOARD_V2_NEGATIVE,
    MANGA_STORYBOARD_V2_STYLE,
    assemble_comfyui_panel_prompt,
)
from nemu_graph.services.generation_gateway import GenerationPolicy
from nemu_graph.services.panel_direction import (
    build_direction_seed,
    build_direction_stage_input,
    materialize_direction_page,
)


def _policy() -> GenerationPolicy:
    return GenerationPolicy(
        backend="fixture",
        model="fixture-v1",
        input_token_ceiling=64_000,
        output_token_ceiling=4096,
        stage_timeout_seconds=30.0,
        request_limit_per_minute=60,
        token_limit_per_minute=1_000_000,
        repair_credits=1,
        throttle_credits=1,
    )


def _page(tmp_path: Path, *, combine: bool = True) -> PageDirectionV1:
    ctx = support.publish_direction_context_fixture(tmp_path)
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
    seed = max(bundle.pages, key=lambda page: len(page.beats))
    if not combine:
        seed = bundle.pages[-1]
    stage_input = build_direction_stage_input(seed, _policy())
    draft = DirectionPageDraftV1.model_validate(
        support.direction_reply_for_seed(seed, combine=combine)
    )
    decision = PANEL_DIRECTION_SPEC.normalize(draft, stage_input)
    return materialize_direction_page(seed, decision)


def _style_pin() -> DirectionDesignPinV1:
    entry = VersionRef(id=UUID("90000000-0000-4000-8000-000000000099"), version=1)
    approval = VersionRef(id=UUID("90000000-0000-4000-8000-000000000098"), version=1)
    variant = VersionRef(id=UUID("90000000-0000-4000-8000-000000000097"), version=1)
    records = (
        DirectionDesignRecordV1(field="ink", text="clean ink lines"),
        DirectionDesignRecordV1(field="mood", text="restrained rain mood"),
    )
    avoid = ("no gore", "no gore", "no blur")
    digest = design_pin_digest(
        kind="project_style",
        subject_id=None,
        entry=entry,
        approval=approval,
        variant=variant,
        assets=(),
        records=records,
        avoid=avoid,
    )
    return DirectionDesignPinV1(
        kind="project_style",
        entry=entry,
        approval=approval,
        variant=variant,
        records=records,
        avoid=avoid,
        sha256=digest,
    )


def _with_panel(page: PageDirectionV1, panel) -> PageDirectionV1:
    return page.model_copy(
        update={"panels": tuple(panel if item.id == panel.id else item for item in page.panels)}
    )


def test_baseline_recipe_keeps_the_generic_prompt_profile(tmp_path: Path) -> None:
    page = _page(tmp_path)
    prompt = assemble_comfyui_panel_prompt(page, page.panels[0].id)
    assert "monochrome manga" not in prompt.prompt.positive
    assert prompt.prompt.negative is None


def test_manga_recipe_uses_storyboard_prompt_and_default_negative(tmp_path: Path) -> None:
    page = _page(tmp_path)
    prompt = assemble_comfyui_panel_prompt(page, page.panels[0].id, recipe_id="manga-storyboard-v1")
    positive = prompt.prompt.positive
    negative = prompt.prompt.negative or ""
    for term in MANGA_STORYBOARD_POSITIVE:
        assert term in positive
    for term in ("photorealistic", "realistic photo", "full color", "blurry"):
        assert term in negative
    assert all(term in MANGA_STORYBOARD_NEGATIVE for term in ("photorealistic", "full color"))
    assert "A quiet beat with readable action." in positive


def test_manga_establishing_panel_without_blocking_keeps_environment_intent(
    tmp_path: Path,
) -> None:
    page = _page(tmp_path)
    panel = page.panels[0].model_copy(
        update={
            "shot_scale": "establishing",
            "camera_angle": "high",
            "blocking": (),
            "eyelines": (),
        }
    )
    page = _with_panel(page, panel)
    prompt = assemble_comfyui_panel_prompt(page, panel.id, recipe_id="manga-storyboard-v1")
    positive = prompt.prompt.positive
    assert "establishing shot" in positive
    assert "high angle" in positive
    assert "establishing environment panel" in positive
    assert "environment consistent with the scene" in positive
    assert "characters as the main visual subject" not in positive
    assert " in the left lane" not in positive
    assert "looking " not in positive


def test_manga_panel_preserves_blocking_and_eyelines(tmp_path: Path) -> None:
    page = _page(tmp_path)
    panel = page.panels[0]
    assert panel.segment is not None
    segment = next(item for item in page.segments if item.alias == panel.segment)
    subject_key = segment.subject_keys[0]
    panel = panel.model_copy(
        update={
            "blocking": (
                BlockingEntryV1(
                    subject_key=subject_key,
                    subject_label="Hero",
                    lane="left",
                    depth="foreground",
                ),
            ),
            "eyelines": (
                EyelineEntryV1(
                    subject_key=subject_key,
                    subject_label="Hero",
                    look="averted",
                ),
            ),
        }
    )
    page = _with_panel(page, panel)
    prompt = assemble_comfyui_panel_prompt(page, panel.id, recipe_id="manga-storyboard-v1")
    positive = prompt.prompt.positive
    assert "Hero in the left lane, foreground" in positive
    assert "Hero looking away" in positive
    assert "characters as the main visual subject" in positive
    assert "readable blocking" in positive


def test_prompt_order_lettering_and_fallback(tmp_path: Path) -> None:
    page = _page(tmp_path)
    prompt = assemble_comfyui_panel_prompt(page, page.panels[0].id)
    parts = [part.strip() for part in prompt.prompt.positive.split(",")]
    assert parts[0].endswith("shot")
    assert "angle" in parts[1]
    assert "A quiet beat with readable action." in prompt.prompt.positive
    assert "restrained tension" in prompt.prompt.positive
    assert any(
        text.text.strip() in prompt.prompt.positive
        for text in page.design_text
        if text.text.strip()
    )
    for forbidden in ("待った", "ザアア", "The rain answers", "visual_focus"):
        assert forbidden not in prompt.prompt.positive
    assert prompt.prompt.negative is None


def test_approved_style_rules_drive_deterministic_negative(tmp_path: Path) -> None:
    page = _page(tmp_path)
    style = _style_pin()
    segments = tuple(
        segment.model_copy(
            update={
                "design_pin_sha256": (*segment.design_pin_sha256, style.sha256),
            }
        )
        for segment in page.segments
    )
    styled = page.model_copy(
        update={
            "design_pins": (style, *page.design_pins),
            "segments": segments,
        }
    )
    prompt = assemble_comfyui_panel_prompt(styled, styled.panels[0].id)
    assert prompt.prompt.negative == "no gore, no blur"
    assert "clean ink lines" in prompt.prompt.positive
    kinds = [reference.kind for reference in prompt.references]
    assert kinds == sorted(kinds)
    style_reference = next(
        reference for reference in prompt.references if reference.kind == "project_style"
    )
    assert style_reference.approval.version == 1


def test_references_are_stable_and_exactly_pinned(tmp_path: Path) -> None:
    page = _page(tmp_path)
    first = assemble_comfyui_panel_prompt(page, page.panels[-1].id)
    second = assemble_comfyui_panel_prompt(page, page.panels[-1].id)
    assert first == second
    for reference in first.references:
        assert reference.digest
        assert reference.entry.version >= 1
        for asset in reference.assets:
            assert asset.blob_sha256


def test_missing_panel_is_not_found(tmp_path: Path) -> None:
    page = _page(tmp_path)
    with pytest.raises(NotFoundError):
        assemble_comfyui_panel_prompt(page, UUID("00000000-0000-4000-8000-000000000000"))


def test_contradictory_empty_story_panel_is_rejected(tmp_path: Path) -> None:
    page = _page(tmp_path)
    with pytest.raises(InvalidDataError):
        empty = page.model_copy(
            update={
                "panels": (
                    page.panels[0].model_copy(update={"beat_ids": ()}),
                    *page.panels[1:],
                )
            }
        )
        assemble_comfyui_panel_prompt(empty, empty.panels[0].id)


def test_prompt_uses_only_the_selected_segment_evidence(tmp_path: Path) -> None:
    page = _page(tmp_path, combine=False)
    lettering = {allocation.text for panel in page.panels for allocation in panel.text_allocations}
    for panel in page.panels:
        assert panel.segment is not None
        segment = next(item for item in page.segments if item.alias == panel.segment)
        prompt = assemble_comfyui_panel_prompt(page, panel.id)
        for text in page.design_text:
            digest = design_text_digest(text)
            allowed = digest in segment.design_text_sha256 and not any(
                payload in text.text for payload in lettering
            )
            if text.kind != "project_style" and not allowed:
                assert text.text.strip() not in prompt.prompt.positive
        for reference in prompt.references:
            assert reference.digest in segment.design_pin_sha256
    assert any(segment.location_name == "Bus stop" for segment in page.segments)
    assert any(segment.location_name == "Evening street" for segment in page.segments)


def test_selected_segment_with_no_design_digests_stays_empty(tmp_path: Path) -> None:
    page = _page(tmp_path, combine=False)
    panel = next(item for item in page.panels if item.segment is not None)
    empty = panel.segment
    segments = tuple(
        item.model_copy(update={"design_pin_sha256": (), "design_text_sha256": ()})
        if item.alias == empty
        else item
        for item in page.segments
    )
    stripped = page.model_copy(update={"segments": segments})
    prompt = assemble_comfyui_panel_prompt(stripped, panel.id)
    assert prompt.references == ()
    assert not any(
        text.text.strip() in prompt.prompt.positive
        for text in stripped.design_text
        if text.text.strip()
    )
    for other in stripped.segments:
        if other.alias != empty:
            assert other.design_pin_sha256 or other.design_text_sha256


def _bus_page(tmp_path: Path) -> PageDirectionV1:
    """The first real panel: last bus, curb, opening doors, wet asphalt."""

    page = _page(tmp_path)
    segments = tuple(
        segment.model_copy(
            update={
                "design_pin_sha256": (),
                "design_text_sha256": (),
                "location_id": None,
                "location_name": None,
            }
        )
        for segment in page.segments
    )
    page = page.model_copy(update={"design_pins": (), "design_text": (), "segments": segments})
    panel = page.panels[0].model_copy(
        update={
            "shot_scale": "establishing",
            "camera_angle": "eye_level",
            "blocking": (),
            "eyelines": (),
            "action_focus": (
                "The last bus hisses to the curb. "
                "Its doors open, warm light spilling onto the wet asphalt."
            ),
            "emotional_intent": (
                "Wide establishing shot of the bus at the curb, "
                "wet asphalt reflecting warm light from the opening doors."
            ),
        }
    )
    return _with_panel(page, panel)


def test_manga_v2_keeps_subject_action_and_environment(tmp_path: Path) -> None:
    page = _bus_page(tmp_path)
    panel = page.panels[0]
    prompt = assemble_comfyui_panel_prompt(page, panel.id, recipe_id="manga-storyboard-v2")
    positive = prompt.prompt.positive

    assert all(term in positive for term in MANGA_STORYBOARD_V2_STYLE)
    assert "establishing shot" in positive
    assert "eye-level angle" in positive
    assert "last bus hisses to the curb" in positive
    assert "doors open" in positive
    assert "warm light spilling onto the wet asphalt" in positive
    # Subject order and de-duplication: the bus is named once, up front.
    assert positive.lower().count("bus") == 1
    assert positive.lower().index("bus") < positive.lower().index("doors")
    assert positive.lower().count("establishing shot") == 1
    # v2 does not pad the scene with the old generic environment sentence.
    assert "environment consistent with the scene" not in positive


def test_manga_v2_establishing_shot_does_not_invent_characters(tmp_path: Path) -> None:
    page = _bus_page(tmp_path)
    panel = page.panels[0]
    prompt = assemble_comfyui_panel_prompt(page, panel.id, recipe_id="manga-storyboard-v2")
    positive = prompt.prompt.positive.lower()

    assert "characters as the main visual subject" not in positive
    words = {word.strip(".,") for word in positive.split()}
    for word in ("character", "person", "people", "man", "woman", "boy", "girl"):
        assert word not in words
    assert "establishing shot" in positive


def test_manga_v2_character_shot_preserves_placement_and_eyelines(tmp_path: Path) -> None:
    page = _page(tmp_path)
    panel = page.panels[0]
    assert panel.segment is not None
    segment = next(item for item in page.segments if item.alias == panel.segment)
    subject_key = segment.subject_keys[0]
    panel = panel.model_copy(
        update={
            "blocking": (
                BlockingEntryV1(
                    subject_key=subject_key,
                    subject_label="Hero",
                    lane="left",
                    depth="foreground",
                ),
            ),
            "eyelines": (
                EyelineEntryV1(
                    subject_key=subject_key,
                    subject_label="Hero",
                    look="averted",
                ),
            ),
        }
    )
    page = _with_panel(page, panel)
    prompt = assemble_comfyui_panel_prompt(page, panel.id, recipe_id="manga-storyboard-v2")
    positive = prompt.prompt.positive

    assert "Hero in the left lane, foreground" in positive
    assert "Hero looking away" in positive
    assert "characters as the main visual subject" in positive
    assert "quiet beat with readable action" in positive
    # Cast identity and placement stay ahead of the generic action fallback.
    assert positive.index("Hero in the left lane") < positive.index("quiet beat")


def test_manga_v2_prompt_is_concise_for_the_bus_panel(tmp_path: Path) -> None:
    page = _bus_page(tmp_path)
    panel = page.panels[0]
    v1 = assemble_comfyui_panel_prompt(page, panel.id, recipe_id="manga-storyboard-v1")
    v2 = assemble_comfyui_panel_prompt(page, panel.id, recipe_id="manga-storyboard-v2")

    # v1 stays byte-for-byte on its original prose-and-anchor profile.
    assert "The last bus hisses to the curb. Its doors open" in v1.prompt.positive
    assert len(v2.prompt.positive.encode("utf-8")) < len(v1.prompt.positive.encode("utf-8"))
    assert len(v2.prompt.positive.split()) < len(v1.prompt.positive.split())
    assert len(v2.prompt.positive.split()) <= 40
    assert not any(part.endswith(".") for part in v2.prompt.positive.split(","))


def test_manga_v2_negative_is_scene_agnostic_and_deduplicated(tmp_path: Path) -> None:
    page = _page(tmp_path)
    style = _style_pin()
    segments = tuple(
        segment.model_copy(update={"design_pin_sha256": (*segment.design_pin_sha256, style.sha256)})
        for segment in page.segments
    )
    styled = page.model_copy(
        update={"design_pins": (style, *page.design_pins), "segments": segments}
    )
    prompt = assemble_comfyui_panel_prompt(
        styled, styled.panels[0].id, recipe_id="manga-storyboard-v2"
    )
    negative = (prompt.prompt.negative or "").lower()

    for term in ("photorealistic", "full color", "blurry"):
        assert term in negative
    assert all(term in MANGA_STORYBOARD_V2_NEGATIVE for term in ("photorealistic", "full color"))
    # No per-scene vocabulary is injected by the recipe itself.
    for leaked in ("vehicle", "bus", "extra doors", "room interior"):
        assert leaked not in negative
    # Approved avoid-rules follow the defaults once, deduplicated.
    assert negative.count("no gore") == 1
    assert "no blur" in negative
