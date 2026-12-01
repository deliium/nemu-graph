"""Pure deterministic ComfyUI panel prompt assembly over validated direction."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest
import support

from nemu_graph.domain.panel_direction import (
    DirectionDesignPinV1,
    DirectionDesignRecordV1,
    PageDirectionV1,
    design_pin_digest,
    design_text_digest,
)
from nemu_graph.domain.values import VersionRef
from nemu_graph.errors import InvalidDataError, NotFoundError
from nemu_graph.generation.panel_direction_stages import PANEL_DIRECTION_SPEC, DirectionPageDraftV1
from nemu_graph.integrations.panel_prompt import assemble_comfyui_panel_prompt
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
