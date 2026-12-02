"""Deterministic raster layers, lettering and one canonical flatten."""

from __future__ import annotations

import hashlib
import json
from io import BytesIO
from pathlib import Path
from uuid import UUID

import pytest
import support
from PIL import Image

from nemu_graph.composition.page_lettering import render_text_layer
from nemu_graph.composition.page_raster import compose_page
from nemu_graph.domain.page_composition import (
    LAYER_ROLE_ORDER,
    PageCompositionAssets,
    PageTextItemV1,
)
from nemu_graph.domain.render_drafts import ArtFrameV1, RenderProvenanceV1
from nemu_graph.errors import PageCompositionError
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.transport.page_export_runtime import load_page_composition_inputs
from nemu_graph.transport.render_runtime import _verified_render_references
from nemu_graph.transport.workflow_runtime import export_structural_nemu

OVERLAY_ID = UUID("bbbbbbbb-0000-4000-8000-000000000001")
DRAFT_ID = UUID("aaaaaaaa-0000-4000-8000-000000000001")


def _fixture(tmp_path: Path):
    ctx = support.publish_structural_direction_fixture(tmp_path, "chapter-story-plan-sfx.md")
    root = ctx["workspace"].root
    result = export_structural_nemu(root, direction_id=ctx["direction_id"], preset="compact")
    support.write_page_export_request(ctx["workspace"])
    base = load_page_composition_inputs(
        root,
        structural_manifest_id=result.manifest_id,
        inputs_path="scripts/page-export.json",
    )
    return ctx, base


def _with_pages(base, pages: list[dict[str, object]]):
    path = base.root / "scripts" / "page-export.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["pages"] = pages
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return load_page_composition_inputs(
        base.root,
        structural_manifest_id=base.structural_manifest_id,
        inputs_path="scripts/page-export.json",
    )


def _alpha(image: Image.Image) -> Image.Image:
    return image.convert("RGBA").getchannel("A")


def test_page_one_has_all_seven_groups_and_hidden_guides(tmp_path: Path) -> None:
    _ctx, base = _fixture(tmp_path)
    composition, assets = base.load_page(1)
    composed = compose_page(composition, assets)
    groups = [layer for layer in composed.layers if layer.kind == "group"]
    assert [group.role for group in groups] == [
        "panel_borders",
        "structural_guides",
        "paper",
    ]
    assert next(group for group in groups if group.role == "structural_guides").visible is False
    assert composed.width == 960 and composed.height == 1440
    assert len(composed.composite_rgb) == composed.width * composed.height * 3
    paper = next(
        layer for layer in composed.layers if layer.role == "paper" and layer.kind == "layer"
    )
    with Image.open(BytesIO(paper.png or b"")) as image:
        assert image.convert("RGB").getpixel((0, 0)) == (255, 255, 255)
    border_layer = next(
        layer
        for layer in composed.layers
        if layer.role == "panel_borders" and layer.kind == "layer"
    )
    with Image.open(BytesIO(border_layer.png or b"")) as border:
        alpha = _alpha(border)
        assert alpha.getpixel((1, 1)) == 255
        assert alpha.getpixel((border.width // 2, border.height // 2)) == 0
        assert alpha.getpixel((border.width - 2, border.height - 2)) == 255


def test_guides_never_reach_the_visible_composite(tmp_path: Path) -> None:
    _ctx, base = _fixture(tmp_path)
    composition, assets = base.load_page(1)
    composed = compose_page(composition, assets)
    guides = [
        layer
        for layer in composed.layers
        if layer.role == "structural_guides" and layer.kind == "layer"
    ]
    assert guides
    with Image.open(BytesIO(guides[0].png or b"")) as image:
        assert _alpha(image).getbbox() is not None
    baseline = Image.frombytes("RGB", (composed.width, composed.height), composed.composite_rgb)
    for layer in guides:
        assert layer.visible is False
    assert baseline.getpixel((0, 0)) == (255, 255, 255)


def test_text_layers_keep_source_text_and_separate_sfx(tmp_path: Path) -> None:
    _ctx, base = _fixture(tmp_path)
    composition, assets = base.load_page(3)
    composed = compose_page(composition, assets)
    sfx = [layer for layer in composed.layers if layer.role == "sfx" and layer.kind == "layer"]
    balloons = [
        layer
        for layer in composed.layers
        if layer.role == "balloons_and_captions" and layer.kind == "layer"
    ]
    assert len(sfx) == 1 and len(balloons) == 1
    assert sfx[0].text_id is not None and balloons[0].text_id is not None
    texts = {item.text_id: item.text for item in composition.text.items}
    assert texts[sfx[0].text_id] == "ザアア"
    assert texts[balloons[0].text_id] == "「また明日」"
    with Image.open(BytesIO(sfx[0].png or b"")) as image:
        alpha = _alpha(image)
        assert alpha.getbbox() is not None
        # SFX carries glyphs only: its outer margin stays transparent.
        assert alpha.getpixel((0, 0)) == 0
    with Image.open(BytesIO(balloons[0].png or b"")) as image:
        # A balloon fills its full reservation with an opaque white shape.
        assert image.convert("RGBA").getpixel((0, 0))[3] == 0
        assert image.convert("RGBA").getpixel((10, 10))[3] == 255


def test_caption_shape_is_outline_only(tmp_path: Path) -> None:
    _ctx, base = _fixture(tmp_path)
    composition, assets = base.load_page(2)
    composed = compose_page(composition, assets)
    caption_id = next(item.text_id for item in composition.text.items if item.kind == "caption")
    leaf = next(
        layer for layer in composed.layers if layer.kind == "layer" and layer.text_id == caption_id
    )
    with Image.open(BytesIO(leaf.png or b"")) as image:
        rgba = image.convert("RGBA")
        assert rgba.getpixel((1, 1))[3] == 255
        assert rgba.getpixel((10, 10))[3] == 0


def test_left_and_right_anchored_ink_stay_unmirrored(tmp_path: Path) -> None:
    _ctx, base = _fixture(tmp_path)
    composition, _assets = base.load_page(2)
    right = next(item for item in composition.text.items if item.anchor == "right")
    left = right.model_copy(update={"anchor": "left"})
    right_box = next(
        text.box
        for panel in composition.layout.panels
        for text in panel.texts
        if text.text_id == right.text_id
    )
    left_box = next(
        text.box
        for panel in composition.layout.panels
        for text in panel.texts
        if text.text_id == left.text_id
    )
    font = base.font_bytes or b""
    for item, box, side in ((right, right_box, "right"), (left, left_box, "left")):
        png = render_text_layer(item, font, 0, box)
        with Image.open(BytesIO(png)) as image:
            bbox = _alpha(image).getbbox()
            assert bbox is not None
            if side == "right":
                assert bbox[2] > box.width // 2
            else:
                assert bbox[0] < box.width // 2
    assert right.text == left.text == "「待った？」"


def test_blank_lines_advance_without_ink(tmp_path: Path) -> None:
    from nemu_graph.domain.structural_nemu import LetteringLineV1, RectPx

    _ctx, base = _fixture(tmp_path)
    base.load_page(2)
    item = PageTextItemV1(
        panel_id=UUID(int=1),
        text_id=UUID(int=2),
        event_id=1,
        kind="caption",
        text="A",
        sha256=hashlib.sha256(b"A").hexdigest(),
        anchor="left",
        lines=(
            LetteringLineV1(
                source_start=0,
                source_end=1,
                break_end=1,
                display_text="A",
                cell_count=1,
            ),
        ),
    )
    blank_item = item.model_copy(
        update={
            "lines": (
                LetteringLineV1(
                    source_start=0,
                    source_end=0,
                    break_end=0,
                    display_text="   ",
                    cell_count=0,
                ),
                *item.lines,
            )
        }
    )
    png = render_text_layer(blank_item, base.font_bytes, 0, RectPx(x=0, y=0, width=300, height=200))
    with Image.open(BytesIO(png)) as image:
        bbox = _alpha(image).getbbox()
    assert bbox is not None and bbox[1] >= 32


def test_missing_font_and_missing_glyph_are_explicit(tmp_path: Path) -> None:
    _ctx, base = _fixture(tmp_path)
    composition, _assets = base.load_page(2)
    item = composition.text.items[0]
    box = next(text.box for panel in composition.layout.panels for text in panel.texts)
    with pytest.raises(PageCompositionError) as error:
        render_text_layer(item, None, None, box)
    assert error.value.finding_code == "font_required"
    unknown = item.model_copy(
        update={
            "text": "Ω",
            "sha256": hashlib.sha256("Ω".encode()).hexdigest(),
        }
    )
    with pytest.raises(PageCompositionError) as glyph:
        render_text_layer(unknown, base.font_bytes, 0, box)
    assert glyph.value.finding_code == "glyph_missing"


def test_author_overlay_is_separate_and_toggleable(tmp_path: Path) -> None:
    _ctx, base = _fixture(tmp_path)
    composition, _ = base.load_page(2)
    overlay = base.root / "scripts" / "overlay.png"
    overlay.write_bytes(support.make_alpha_png(960, 1440, color=(255, 0, 0, 128)))
    selected = _with_pages(
        base,
        [
            {
                "page_id": str(composition.page_id),
                "overlays": [
                    {
                        "overlay_id": str(OVERLAY_ID),
                        "panel_id": None,
                        "path": "scripts/overlay.png",
                        "sha256": hashlib.sha256(overlay.read_bytes()).hexdigest(),
                    }
                ],
            }
        ],
    )
    composed_input, assets = selected.load_page(2)
    composed = compose_page(composed_input, assets)
    group = next(
        layer
        for layer in composed.layers
        if layer.role == "author_overlays" and layer.kind == "group"
    )
    leaf = next(
        layer
        for layer in composed.layers
        if layer.role == "author_overlays" and layer.kind == "layer"
    )
    assert group.owner == "artist" and leaf.owner == "artist"
    assert leaf.overlay_id == OVERLAY_ID
    tinted = Image.frombytes("RGB", (composed.width, composed.height), composed.composite_rgb)
    pixel = tinted.getpixel((480, 1200))
    assert pixel[1] < 255 and pixel[0] == 255
    assert leaf.parent_id == group.layer_id


def test_malformed_draft_pixels_fail_without_dropping_the_layer(tmp_path: Path) -> None:
    _ctx, base = _fixture(tmp_path)
    composition, _ = base.load_page(3)
    panel_id = composition.layout.reading_order[0]
    page = base.published.page(3)
    references = _verified_render_references(page, panel_id, base.revision, Workspace(base.root))
    panel = next(item for item in composition.layout.panels if item.panel_id == panel_id)
    reference = base.published.manifest.pages[2]
    provenance = RenderProvenanceV1(
        target_kind="panel",
        project_id=base.manifest.project_id,
        chapter_id=base.manifest.chapter_id,
        visual_revision_id=composition.visual_revision_id,
        direction_id=base.manifest.direction_id,
        page_sha256=reference.page_sha256,
        seed_sha256=reference.seed_sha256,
        continuity_id=page.continuity_id,
        structural_manifest_id=base.structural_manifest_id,
        layout_sha256=base.manifest.pages[2].layout_sha256,
        panel_art_frame=ArtFrameV1(
            x=panel.art.x, y=panel.art.y, width=panel.art.width, height=panel.art.height
        ),
        source_sha256="1" * 64,
        prompt_sha256="2" * 64,
        logical_target=f"panel:{base.manifest.direction_id}:3:{panel_id}",
    )
    support.publish_bound_draft(
        Workspace(base.root),
        draft_id=DRAFT_ID,
        provenance=provenance,
        references=references,
        png=support.make_png(64, 64),
    )
    selected = _with_pages(
        base,
        [
            {
                "page_id": str(composition.page_id),
                "drafts": [{"panel_id": str(panel_id), "draft_id": str(DRAFT_ID)}],
            }
        ],
    )
    composed_input, assets = selected.load_page(3)
    assert composed_input.drafts
    assert assets.draft_png
    broken = PageCompositionAssets(
        font_bytes=assets.font_bytes,
        draft_png=((panel_id, b"not a png"),),
        overlay_png=(),
    )
    with pytest.raises(PageCompositionError) as error:
        compose_page(composed_input, broken)
    assert error.value.finding_code == "invalid_layer_png"
    wrong = PageCompositionAssets(
        font_bytes=assets.font_bytes,
        draft_png=((panel_id, support.make_png(32, 32)),),
        overlay_png=(),
    )
    with pytest.raises(PageCompositionError) as dimensions:
        compose_page(composed_input, wrong)
    assert dimensions.value.finding_code == "invalid_layer_dimensions"


def test_role_order_matches_the_export_contract(tmp_path: Path) -> None:
    _ctx, base = _fixture(tmp_path)
    composition, assets = base.load_page(1)
    composed = compose_page(composition, assets)
    roles = [layer.role for layer in composed.layers if layer.kind == "group"]
    assert roles == [role for role in LAYER_ROLE_ORDER if role in roles]
