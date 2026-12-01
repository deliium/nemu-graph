"""Deterministic, self-contained SVG serialization of accepted layouts."""

from __future__ import annotations

from nemu_graph.domain.structural_nemu import (
    STRUCTURAL_FONT_SIZE,
    STRUCTURAL_TEXT_PADDING,
    PanelLayoutV1,
    StructuralPageInputV1,
    StructuralPageLayoutV1,
    TextReservationV1,
)
from nemu_graph.layout.structural_layout import validate_layout

_SVG_NS = "http://www.w3.org/2000/svg"
_DEPTH_RADIUS = {"foreground": 12, "middle": 9, "background": 6}
_DEPTH_CENTER = {
    "foreground": (2, 3),
    "middle": (1, 2),
    "background": (1, 3),
}
_LANE_CENTER = {"left": (1, 4), "center": (2, 4), "right": (3, 4)}


def _escape(value: str) -> str:
    return (
        value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\r", "&#13;")
    )


def _attr(value: object) -> str:
    return _escape(str(value)).replace('"', "&quot;")


def _circle(cx: int, cy: int, radius: int) -> str:
    return (
        f'<circle cx="{cx}" cy="{cy}" r="{radius}" fill="#ffffff" '
        'stroke="#000000" stroke-width="2"/>'
    )


def _visible_blocking(panel: PanelLayoutV1) -> dict[tuple[str, str], list[str]]:
    groups: dict[tuple[str, str], list[str]] = {}
    for entry in panel.blocking:
        if entry.lane == "offscreen":
            continue
        groups.setdefault((entry.lane, entry.depth), []).append(entry.subject_key)
    return groups


def _center(panel: PanelLayoutV1, lane: str, depth: str) -> tuple[int, int]:
    art = panel.art
    lane_num, lane_den = _LANE_CENTER[lane]
    depth_num, depth_den = _DEPTH_CENTER[depth]
    return (
        art.x + (art.width * lane_num) // lane_den,
        art.y + (art.height * depth_num) // depth_den,
    )


def _render_art(panel: PanelLayoutV1) -> list[str]:
    art = panel.art
    lines: list[str] = [
        f'<rect x="{art.x + 1}" y="{art.y + 1}" width="{art.width - 2}" '
        f'height="{art.height - 2}" fill="none" stroke="#000000" stroke-width="2"/>'
    ]
    groups = _visible_blocking(panel)
    if panel.location_present:
        horizon = art.y + art.height // 2
        lines.append(
            f'<line x1="{art.x + 2}" y1="{horizon}" x2="{art.right - 2}" '
            f'y2="{horizon}" stroke="#000000" stroke-width="2"/>'
        )
    elif not groups:
        lines.append(
            f'<rect x="{art.x + 2}" y="{art.y + 2}" width="{art.width - 4}" '
            f'height="{art.height - 4}" fill="none" stroke="#000000" '
            'stroke-width="2" stroke-dasharray="8 6"/>'
        )
    centers: dict[str, tuple[int, int]] = {}
    for (lane, depth), subjects in groups.items():
        cx, cy = _center(panel, lane, depth)
        for subject in subjects:
            centers[subject] = (cx, cy)
        lines.append(_circle(cx, cy, _DEPTH_RADIUS[depth]))
        if len(subjects) > 1:
            lines.append(
                f'<text x="{cx}" y="{cy + 4}" text-anchor="middle" '
                f'font-size="12" fill="#000000">{len(subjects)}</text>'
            )
    for eyeline in panel.eyelines:
        if eyeline.look not in ("left", "right"):
            continue
        center = centers.get(eyeline.subject_key)
        if center is None:
            continue
        cx, cy = center
        direction = 1 if eyeline.look == "right" else -1
        start = cx + direction * 18
        tip = cx + direction * 36
        if direction > 0:
            tip = min(tip, art.right - 4)
        else:
            tip = max(tip, art.x + 4)
        lines.append(
            f'<line x1="{start}" y1="{cy}" x2="{tip}" y2="{cy}" stroke="#000000" stroke-width="2"/>'
        )
        lines.append(
            f'<polyline points="{tip - direction * 4},{cy - 4} {tip},{cy} '
            f'{tip - direction * 4},{cy + 4}" fill="none" stroke="#000000" '
            'stroke-width="2"/>'
        )
    return lines


def _render_note(panel: PanelLayoutV1) -> list[str]:
    note = panel.note
    return [
        "<g>",
        f'<text x="{note.x + 2}" y="{note.y + 16}" font-size="16" '
        f'fill="#000000">{_escape(panel.shot_scale)}</text>',
        f'<text x="{note.x + 2}" y="{note.y + 34}" font-size="16" '
        f'fill="#000000">{_escape(panel.camera_angle)}</text>',
        "</g>",
    ]


def _shape(text: TextReservationV1) -> str:
    box = text.box
    if text.kind == "dialogue":
        return (
            f'<rect x="{box.x + 1}" y="{box.y + 1}" width="{box.width - 2}" '
            f'height="{box.height - 2}" rx="12" fill="#ffffff" '
            'stroke="#000000" stroke-width="2"/>'
        )
    if text.kind == "sfx":
        return (
            f'<rect x="{box.x + 1}" y="{box.y + 1}" width="{box.width - 2}" '
            f'height="{box.height - 2}" fill="#ffffff" stroke="#000000" '
            'stroke-width="2" stroke-dasharray="8 6" data-kind="sfx"/>'
        )
    return (
        f'<rect x="{box.x + 1}" y="{box.y + 1}" width="{box.width - 2}" '
        f'height="{box.height - 2}" fill="#ffffff" stroke="#000000" '
        'stroke-width="2"/>'
    )


def _render_text(text: TextReservationV1) -> list[str]:
    box = text.box
    anchor = "end" if text.anchor == "right" else "start"
    x = (
        box.right - STRUCTURAL_TEXT_PADDING
        if text.anchor == "right"
        else box.x + STRUCTURAL_TEXT_PADDING
    )
    lines = [
        f'<g id="text-{text.text_id}" data-event-id="{text.event_id}" '
        f'data-kind="{_attr(text.kind)}">',
        _shape(text),
        f"<desc>{_escape(text.text)}</desc>",
        f'<text direction="ltr" xml:space="preserve" text-anchor="{anchor}" '
        f'x="{x}" font-size="{STRUCTURAL_FONT_SIZE}" fill="#000000">',
    ]
    for index, line in enumerate(text.lines):
        y = box.y + STRUCTURAL_TEXT_PADDING + STRUCTURAL_FONT_SIZE + 32 * index
        if line.cell_count:
            lines.append(
                f'<tspan x="{x}" y="{y}" '
                f'textLength="{STRUCTURAL_FONT_SIZE * line.cell_count}" '
                f'lengthAdjust="spacingAndGlyphs">{_escape(line.display_text)}</tspan>'
            )
        else:
            lines.append(f'<tspan x="{x}" y="{y}"></tspan>')
    lines.extend(["</text>", "</g>"])
    return lines


def _render_panel(panel: PanelLayoutV1) -> list[str]:
    rect = panel.rect
    lines = [
        f'<g id="panel-{panel.panel_id}" data-rtl-ordinal="{panel.z_index + 1}" '
        f'clip-path="url(#clip-{panel.panel_id})">',
        f'<rect x="{rect.x + 1}" y="{rect.y + 1}" width="{rect.width - 2}" '
        f'height="{rect.height - 2}" fill="#ffffff" stroke="#000000" '
        'stroke-width="2"/>',
        *_render_art(panel),
        *_render_note(panel),
    ]
    for text in panel.texts:
        lines.extend(_render_text(text))
    lines.append("</g>")
    return lines


def render_structural_svg(
    page: StructuralPageInputV1,
    layout: StructuralPageLayoutV1,
) -> bytes:
    """Serialize one validated page as canonical UTF-8 SVG bytes."""

    if layout.project_id != page.project_id or layout.page_id != page.page_id:
        raise ValueError("structural layout does not match its input")
    findings = validate_layout(page, layout)
    if findings:
        raise ValueError("structural layout is invalid")
    bleed = layout.geometry.bleed
    lines = [
        f'<svg xmlns="{_SVG_NS}" width="{bleed.width}" height="{bleed.height}" '
        f'viewBox="{bleed.x} {bleed.y} {bleed.width} {bleed.height}" '
        f'xml:lang="ja" id="page-{layout.page_id}">'
    ]
    for panel in layout.panels:
        lines.append(
            f'<clipPath id="clip-{panel.panel_id}"><rect x="{panel.rect.x}" '
            f'y="{panel.rect.y}" width="{panel.rect.width}" '
            f'height="{panel.rect.height}"/></clipPath>'
        )
    lines.append(
        f'<rect x="{bleed.x}" y="{bleed.y}" width="{bleed.width}" '
        f'height="{bleed.height}" fill="#ffffff"/>'
    )
    for panel in layout.panels:
        lines.extend(_render_panel(panel))
    lines.append("</svg>")
    return ("\n".join(lines) + "\n").encode("utf-8")


__all__ = ["render_structural_svg"]
