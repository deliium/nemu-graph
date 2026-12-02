"""Deterministic, bounded RGBA layer assembly for one structural page."""

from __future__ import annotations

from io import BytesIO
from typing import Any
from uuid import UUID

from nemu_graph.composition.page_lettering import render_text_layer
from nemu_graph.domain.page_composition import (
    LAYER_ROLE_NAMES,
    LAYER_ROLE_ORDER,
    PAGE_EXPORT_MAX_PIXELS,
    ComposedLayerV1,
    ComposedPageV1,
    PageCompositionAssets,
    PageCompositionInputV1,
    page_export_layer_id,
)
from nemu_graph.domain.structural_nemu import (
    PanelLayoutV1,
    StructuralPageLayoutV1,
    TextReservationV1,
)
from nemu_graph.errors import PageCompositionError

_BLACK = (0, 0, 0, 255)
_WHITE = (255, 255, 255, 255)


def _pillow() -> tuple[Any, Any]:
    try:
        from PIL import Image, ImageDraw
    except ModuleNotFoundError:
        raise PageCompositionError(
            "invalid_layer_png",
            "page export requires the optional page-export codecs",
        ) from None
    return Image, ImageDraw


def _encode_rgba(image: Any) -> bytes:
    output = BytesIO()
    image.save(output, format="PNG", optimize=False, compress_level=6)
    return output.getvalue()


def _decode_png(
    data: bytes,
    *,
    expected: tuple[int, int],
    require_alpha: bool,
    panel_id: UUID | None = None,
    overlay_id: UUID | None = None,
    role: str | None = None,
) -> Any:
    Image, _ = _pillow()
    try:
        with Image.open(BytesIO(data)) as opened:
            if getattr(opened, "n_frames", 1) != 1:
                raise PageCompositionError(
                    "invalid_layer_png",
                    "animated page export layers are unsupported",
                    panel_id=panel_id,
                    overlay_id=overlay_id,
                    role=role,
                )
            if opened.size != expected:
                raise PageCompositionError(
                    "invalid_layer_dimensions",
                    "page export layer dimensions are inconsistent",
                    panel_id=panel_id,
                    overlay_id=overlay_id,
                    role=role,
                )
            if opened.width * opened.height > PAGE_EXPORT_MAX_PIXELS:
                raise PageCompositionError(
                    "invalid_layer_dimensions",
                    "page export layer exceeds its pixel bound",
                    panel_id=panel_id,
                    overlay_id=overlay_id,
                    role=role,
                )
            has_alpha = opened.mode in {"RGBA", "LA", "PA"} or (
                opened.mode == "P" and "transparency" in opened.info
            )
            if require_alpha and not has_alpha:
                raise PageCompositionError(
                    "invalid_layer_png",
                    "page export overlay requires transparency",
                    panel_id=panel_id,
                    overlay_id=overlay_id,
                    role=role,
                )
            opened.load()
            return opened.convert("RGBA")
    except PageCompositionError:
        raise
    except Exception:
        raise PageCompositionError(
            "invalid_layer_png",
            "page export layer pixels are invalid",
            panel_id=panel_id,
            overlay_id=overlay_id,
            role=role,
        ) from None


def _group(
    page_id: UUID, role: str, *, visible: bool = True, owner: str = "generated"
) -> ComposedLayerV1:
    return ComposedLayerV1(
        layer_id=page_export_layer_id(page_id, role, "group", "page"),
        parent_id=None,
        kind="group",
        role=role,  # type: ignore[arg-type]
        owner=owner,  # type: ignore[arg-type]
        name=LAYER_ROLE_NAMES[role],
        visible=visible,
    )


def _leaf(
    page_id: UUID,
    role: str,
    subject: str,
    *,
    parent_id: UUID,
    name: str,
    x: int,
    y: int,
    png: bytes,
    panel_id: UUID | None = None,
    text_id: UUID | None = None,
    overlay_id: UUID | None = None,
    owner: str = "generated",
    visible: bool = True,
) -> ComposedLayerV1:
    return ComposedLayerV1(
        layer_id=page_export_layer_id(page_id, role, "layer", subject),
        parent_id=parent_id,
        kind="layer",
        role=role,  # type: ignore[arg-type]
        owner=owner,  # type: ignore[arg-type]
        name=name,
        visible=visible,
        x=x,
        y=y,
        png=png,
        panel_id=panel_id,
        text_id=text_id,
        overlay_id=overlay_id,
    )


def _panel_index(layout: StructuralPageLayoutV1) -> dict[UUID, PanelLayoutV1]:
    return {panel.panel_id: panel for panel in layout.panels}


def _panel_border(panel: PanelLayoutV1) -> bytes:
    Image, ImageDraw = _pillow()
    width, height = panel.rect.width, panel.rect.height
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle([1, 1, width - 2, height - 2], outline=_BLACK, width=2)
    return _encode_rgba(image)


def _guides(layout: StructuralPageLayoutV1) -> bytes:
    Image, ImageDraw = _pillow()
    width = layout.geometry.trim.width
    height = layout.geometry.trim.height
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    def outline(rect: Any) -> None:
        left = max(0, rect.x)
        top = max(0, rect.y)
        right = min(width - 1, rect.right - 1)
        bottom = min(height - 1, rect.bottom - 1)
        if left > right or top > bottom:
            return
        draw.rectangle([left, top, right, bottom], outline=_BLACK, width=1)

    outline(layout.geometry.safe)
    for panel in layout.panels:
        outline(panel.art)
        outline(panel.note)
    return _encode_rgba(image)


def _shape_and_ink(text: TextReservationV1, ink_png: bytes) -> bytes:
    Image, ImageDraw = _pillow()
    box = text.box
    image = Image.new("RGBA", (box.width, box.height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    extent = [1, 1, box.width - 2, box.height - 2]
    if text.kind == "dialogue":
        draw.rounded_rectangle(extent, radius=12, fill=_WHITE, outline=_BLACK, width=2)
    elif text.kind == "caption":
        draw.rectangle(extent, fill=_WHITE, outline=_BLACK, width=2)
    with Image.open(BytesIO(ink_png)) as ink:
        ink.load()
        image.alpha_composite(ink.convert("RGBA"), (0, 0))
    return _encode_rgba(image)


def _contain(image: Any, frame: Any) -> tuple[Any, int, int]:
    ratio = min(frame.width / image.width, frame.height / image.height)
    new_width = max(1, int(image.width * ratio))
    new_height = max(1, int(image.height * ratio))
    new_width = min(new_width, frame.width)
    new_height = min(new_height, frame.height)
    resized = image.resize((new_width, new_height), resample=_pillow()[0].Resampling.LANCZOS)
    return resized, (frame.width - new_width) // 2, (frame.height - new_height) // 2


def compose_page(
    composition: PageCompositionInputV1,
    assets: PageCompositionAssets,
) -> ComposedPageV1:
    """Build one ordered layer tree and its single canonical RGB composite."""

    Image, _ = _pillow()
    page_id = composition.page_id
    layout = composition.layout
    width = layout.geometry.trim.width
    height = layout.geometry.trim.height
    panels = _panel_index(layout)
    layers: list[ComposedLayerV1] = []
    raster: dict[UUID, object] = {}
    draft_png = dict(assets.draft_png)
    overlay_png = dict(assets.overlay_png)
    font_index = composition.font_index

    by_role: dict[str, list[ComposedLayerV1]] = {role: [] for role in LAYER_ROLE_ORDER}

    if composition.overlays:
        group = _group(page_id, "author_overlays", owner="artist")
        layers.append(group)
        by_role["author_overlays"].append(group)
        for overlay in composition.overlays:
            data = overlay_png.get(overlay.overlay_id)
            if data is None:
                raise PageCompositionError(
                    "invalid_layer_png",
                    "page export overlay bytes are missing",
                    overlay_id=overlay.overlay_id,
                    role="author_overlays",
                )
            if overlay.panel_id is None:
                origin = (0, 0)
                expected = (width, height)
            else:
                panel = panels.get(overlay.panel_id)
                if panel is None:
                    raise PageCompositionError(
                        "invalid_panel",
                        "page export overlay panel is not on the page",
                        panel_id=overlay.panel_id,
                        overlay_id=overlay.overlay_id,
                        role="author_overlays",
                    )
                origin = (panel.rect.x, panel.rect.y)
                expected = (panel.rect.width, panel.rect.height)
            image = _decode_png(
                data,
                expected=expected,
                require_alpha=True,
                panel_id=overlay.panel_id,
                overlay_id=overlay.overlay_id,
                role="author_overlays",
            )
            leaf = _leaf(
                page_id,
                "author_overlays",
                str(overlay.overlay_id),
                parent_id=group.layer_id,
                name=f"Author overlay [{page_export_layer_id(page_id, 'author_overlays', 'layer', str(overlay.overlay_id))}]",
                x=origin[0],
                y=origin[1],
                png=_encode_rgba(image),
                panel_id=overlay.panel_id,
                overlay_id=overlay.overlay_id,
                owner="artist",
            )
            layers.append(leaf)
            by_role["author_overlays"].append(leaf)
            raster[leaf.layer_id] = image

    text_groups = {"sfx": False, "balloons_and_captions": False}
    items = {item.text_id: item for item in composition.text.items}
    for panel in layout.panels:
        for text in panel.texts:
            role = "sfx" if text.kind == "sfx" else "balloons_and_captions"
            if not text_groups[role]:
                text_groups[role] = True
                group = _group(page_id, role)
                layers.append(group)
                by_role[role].append(group)
            item = items.get(text.text_id)
            if item is None:
                raise PageCompositionError(
                    "internal_layer",
                    "page export text reservation is not in the source ledger",
                    panel_id=panel.panel_id,
                    text_id=text.text_id,
                    role=role,
                )
            ink_png = render_text_layer(item, assets.font_bytes, font_index, text.box)
            label = {"dialogue": "Dialogue", "caption": "Caption", "sfx": "SFX"}[text.kind]
            png = ink_png if text.kind == "sfx" else _shape_and_ink(text, ink_png)
            leaf = _leaf(
                page_id,
                role,
                str(text.text_id),
                parent_id=by_role[role][0].layer_id,
                name=f"{label} [{page_export_layer_id(page_id, role, 'layer', str(text.text_id))}]",
                x=text.box.x,
                y=text.box.y,
                png=png,
                panel_id=panel.panel_id,
                text_id=text.text_id,
            )
            layers.append(leaf)
            by_role[role].append(leaf)
            with Image.open(BytesIO(png)) as stored:
                stored.load()
                raster[leaf.layer_id] = stored.convert("RGBA")

    if layout.panels:
        group = _group(page_id, "panel_borders")
        layers.append(group)
        by_role["panel_borders"].append(group)
        for panel in layout.panels:
            png = _panel_border(panel)
            leaf = _leaf(
                page_id,
                "panel_borders",
                str(panel.panel_id),
                parent_id=group.layer_id,
                name=f"Panel border [{page_export_layer_id(page_id, 'panel_borders', 'layer', str(panel.panel_id))}]",
                x=panel.rect.x,
                y=panel.rect.y,
                png=png,
                panel_id=panel.panel_id,
            )
            layers.append(leaf)
            by_role["panel_borders"].append(leaf)
            with Image.open(BytesIO(png)) as stored:
                stored.load()
                raster[leaf.layer_id] = stored.convert("RGBA")

    guides_group = _group(page_id, "structural_guides", visible=False)
    layers.append(guides_group)
    by_role["structural_guides"].append(guides_group)
    guides_png = _guides(layout)
    guides_leaf = _leaf(
        page_id,
        "structural_guides",
        "page",
        parent_id=guides_group.layer_id,
        name=f"Structural guides [{page_export_layer_id(page_id, 'structural_guides', 'layer', 'page')}]",
        x=0,
        y=0,
        png=guides_png,
        visible=False,
    )
    layers.append(guides_leaf)
    by_role["structural_guides"].append(guides_leaf)
    with Image.open(BytesIO(guides_png)) as stored:
        stored.load()
        raster[guides_leaf.layer_id] = stored.convert("RGBA")

    if composition.drafts:
        group = _group(page_id, "generated_drafts")
        layers.append(group)
        by_role["generated_drafts"].append(group)
        for draft in composition.drafts:
            panel = panels.get(draft.panel_id)
            if panel is None:
                raise PageCompositionError(
                    "invalid_panel",
                    "page export draft panel is not on the page",
                    panel_id=draft.panel_id,
                    role="generated_drafts",
                )
            data = draft_png.get(draft.panel_id)
            if data is None:
                raise PageCompositionError(
                    "invalid_layer_png",
                    "page export draft bytes are missing",
                    panel_id=draft.panel_id,
                    role="generated_drafts",
                )
            source = _decode_png(
                data,
                expected=(draft.width, draft.height),
                require_alpha=False,
                panel_id=draft.panel_id,
                role="generated_drafts",
            )
            fitted, offset_x, offset_y = _contain(source, panel.art)
            canvas = Image.new("RGBA", (panel.art.width, panel.art.height), (0, 0, 0, 0))
            canvas.alpha_composite(fitted, (offset_x, offset_y))
            png = _encode_rgba(canvas)
            leaf = _leaf(
                page_id,
                "generated_drafts",
                str(draft.panel_id),
                parent_id=group.layer_id,
                name=f"Generated draft [{page_export_layer_id(page_id, 'generated_drafts', 'layer', str(draft.panel_id))}]",
                x=panel.art.x,
                y=panel.art.y,
                png=png,
                panel_id=draft.panel_id,
            )
            layers.append(leaf)
            by_role["generated_drafts"].append(leaf)
            raster[leaf.layer_id] = canvas

    paper_group = _group(page_id, "paper")
    layers.append(paper_group)
    by_role["paper"].append(paper_group)
    paper = Image.new("RGBA", (width, height), _WHITE)
    paper_png = _encode_rgba(paper)
    paper_leaf = _leaf(
        page_id,
        "paper",
        "page",
        parent_id=paper_group.layer_id,
        name=f"Paper [{page_export_layer_id(page_id, 'paper', 'layer', 'page')}]",
        x=0,
        y=0,
        png=paper_png,
    )
    layers.append(paper_leaf)
    by_role["paper"].append(paper_leaf)
    raster[paper_leaf.layer_id] = paper

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    for role in reversed(LAYER_ROLE_ORDER):
        selected_group = next((item for item in by_role[role] if item.kind == "group"), None)
        if selected_group is None or not selected_group.visible:
            continue
        isolated = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        for leaf in by_role[role]:
            if leaf.kind != "layer" or not leaf.visible:
                continue
            image = raster.get(leaf.layer_id)
            if image is None:
                raise PageCompositionError(
                    "internal_layer",
                    "page export layer raster is missing",
                    role=role,
                )
            isolated.alpha_composite(image, (leaf.x, leaf.y))
        canvas.alpha_composite(isolated, (0, 0))
    composite = canvas.convert("RGB")

    layers = [layer for role in LAYER_ROLE_ORDER for layer in by_role[role]]
    seen: set[UUID] = set()
    for layer in layers:
        if layer.layer_id in seen:
            raise PageCompositionError(
                "internal_layer",
                "page export logical layer is duplicated",
                role=layer.role,
            )
        seen.add(layer.layer_id)
        if layer.kind == "layer" and layer.png is None:
            raise PageCompositionError(
                "internal_layer",
                "page export raster leaf has no bytes",
                role=layer.role,
            )
        if layer.kind == "layer" and (
            layer.x < 0 or layer.y < 0 or layer.x >= width or layer.y >= height
        ):
            raise PageCompositionError(
                "internal_layer",
                "page export layer origin is outside the page",
                role=layer.role,
            )
    return ComposedPageV1(
        page_id=page_id,
        page_number=composition.page_number,
        width=width,
        height=height,
        layers=tuple(layers),
        composite_rgb=composite.tobytes(),
    )


__all__ = ["compose_page"]
