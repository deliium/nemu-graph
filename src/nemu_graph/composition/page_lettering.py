"""Deterministic raster lettering of verified structural text reservations."""

from __future__ import annotations

from io import BytesIO
from typing import Any

from nemu_graph.domain.page_composition import PageTextItemV1
from nemu_graph.domain.structural_nemu import (
    STRUCTURAL_FONT_SIZE,
    STRUCTURAL_LINE_PITCH,
    STRUCTURAL_TEXT_PADDING,
    RectPx,
)
from nemu_graph.errors import PageCompositionError

_FONT_SIZES = tuple(range(STRUCTURAL_FONT_SIZE, 11, -1))


def _pillow() -> tuple[Any, Any, Any]:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ModuleNotFoundError:
        raise PageCompositionError(
            "font_invalid",
            "page export requires the optional page-export codecs",
            role="balloons_and_captions",
        ) from None
    return Image, ImageDraw, ImageFont


def _font_tools() -> Any:
    try:
        from fontTools.ttLib import TTFont
    except ModuleNotFoundError:
        raise PageCompositionError(
            "font_invalid",
            "page export requires the optional page-export codecs",
            role="balloons_and_captions",
        ) from None
    return TTFont


def check_glyph_coverage(font_bytes: bytes, index: int, text: str) -> None:
    """Reject characters the selected face cannot draw, before raster work."""

    TTFont = _font_tools()
    try:
        font = TTFont(BytesIO(font_bytes), fontNumber=index)
        cmap = font.getBestCmap() or {}
    except Exception:
        raise PageCompositionError(
            "font_invalid",
            "page export font could not be decoded",
            role="balloons_and_captions",
        ) from None
    missing = sorted(
        {
            character
            for character in text
            if character not in {"\n", "\r", "\t", " "} and ord(character) not in cmap
        }
    )
    if missing:
        raise PageCompositionError(
            "glyph_missing",
            "page export font does not cover the source text",
            role="balloons_and_captions",
        )


def _measure(draw: Any, text: str, face: Any) -> tuple[int, int, tuple[int, int, int, int]]:
    bbox = draw.textbbox((0, 0), text, font=face)
    return bbox[2] - bbox[0], bbox[3] - bbox[1], bbox


def _role(item: PageTextItemV1) -> str:
    return "sfx" if item.kind == "sfx" else "balloons_and_captions"


def render_text_layer(
    item: PageTextItemV1,
    font_bytes: bytes | None,
    font_index: int | None,
    box: RectPx,
) -> bytes:
    """Render one reservation as a transparent RGBA PNG of its exact box."""

    if font_bytes is None:
        raise PageCompositionError(
            "font_required",
            "page export requires a pinned font for source text",
            panel_id=item.panel_id,
            text_id=item.text_id,
            role=_role(item),
        )
    Image, ImageDraw, ImageFont = _pillow()
    index = 0 if font_index is None else font_index
    check_glyph_coverage(font_bytes, index, item.text)
    width = box.width
    height = box.height
    padding = STRUCTURAL_TEXT_PADDING
    pitch = STRUCTURAL_LINE_PITCH
    chosen = None
    chosen_metrics: list[tuple[int, int, tuple[int, int, int, int]]] = []
    for size in _FONT_SIZES:
        try:
            face = ImageFont.truetype(BytesIO(font_bytes), size, index=index)
        except Exception:
            raise PageCompositionError(
                "font_invalid",
                "page export font could not be loaded",
                panel_id=item.panel_id,
                text_id=item.text_id,
                role=_role(item),
            ) from None
        probe = Image.new("RGBA", (1, 1))
        draw = ImageDraw.Draw(probe)
        metrics: list[tuple[int, int, tuple[int, int, int, int]]] = []
        fits = True
        for line in item.lines:
            ink_w, ink_h, bbox = _measure(draw, line.display_text, face)
            metrics.append((ink_w, ink_h, bbox))
            if ink_w and ink_w > width - 2 * padding:
                fits = False
        total = (
            padding * 2
            + pitch * (len(item.lines) - 1)
            + max((entry[1] for entry in metrics if entry[0]), default=0)
        )
        if total > height:
            fits = False
        if fits:
            chosen = size
            chosen_metrics = metrics
            break
    if chosen is None:
        raise PageCompositionError(
            "text_unfit",
            "page export text does not fit its reservation",
            panel_id=item.panel_id,
            text_id=item.text_id,
            role=_role(item),
        )
    face = ImageFont.truetype(BytesIO(font_bytes), chosen, index=index)
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    for position, line in enumerate(item.lines):
        ink_w, ink_h, bbox = chosen_metrics[position]
        if not line.display_text.strip() or ink_w <= 0 or ink_h <= 0:
            continue
        cell_top = padding + pitch * position
        y = cell_top + (pitch - ink_h) // 2 - bbox[1]
        if item.anchor == "right":
            x = width - padding - ink_w - bbox[0]
        else:
            x = padding - bbox[0]
        draw.text((x, y), line.display_text, font=face, fill=(0, 0, 0, 255))
    output = BytesIO()
    image.save(output, format="PNG", optimize=False, compress_level=6)
    return output.getvalue()


__all__ = ["check_glyph_coverage", "render_text_layer"]
