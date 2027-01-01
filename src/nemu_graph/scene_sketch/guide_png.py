"""Pure, deterministic grayscale PNG scene guides.

A guide has three deliberately separate layers:

* the semantic **bounding box** on each confirmed composition element;
* the **visual primitive** chosen from that element's semantic type and the
  plan's framing (vehicle silhouettes, openings, ground bands, and so on);
* an optional **artist-authored sketch**, which is stored as an opaque verified
  PNG and never regenerated from the semantic plan.

The deterministic renderer never draws labels, text, page furniture, or an
element whose geometry is unknown. A type-level primitive may draw generic
anatomy inside its bbox (for example a vehicle's wheels and window band), but it
never invents a new semantic object or moves the bbox.
"""

from __future__ import annotations

import hashlib
import struct
import zlib
from collections.abc import Iterator
from dataclasses import dataclass

from nemu_graph.domain.panel_composition import (
    CompositionElementV1,
    CompositionFramingV1,
    PanelCompositionV1,
)

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_BACKGROUND = 255
_OUTLINE = 0
_HORIZON = 232
_WINDOW = 214
_OPENING = 206
_WHEEL = 48
_WHEEL_HUB = 190
_DEPTH_TONE = {"background": 206, "middle": 150, "foreground": 104}
_DEPTH_RANK = {"background": 0, "middle": 1, "foreground": 2}
_ELLIPSE_TYPES = frozenset({"character", "animal", "street_furniture", "prop"})
_ENVIRONMENT_TYPES = frozenset({"road", "sidewalk", "curb", "environment"})
_OPENING_TYPES = frozenset({"door", "window"})
_MAX_GUIDE_BYTES = 32 * 1024 * 1024


def _chunk(kind: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload))
    )


def encode_grayscale_png(width: int, height: int, pixels: bytes) -> bytes:
    """Encode one 8-bit grayscale PNG with fixed filters and compression."""

    if width < 1 or height < 1 or len(pixels) != width * height:
        raise ValueError("guide raster is invalid")
    stride = width
    raw = b"".join(
        b"\x00" + pixels[offset : offset + stride] for offset in range(0, len(pixels), stride)
    )
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    data = (
        _PNG_SIGNATURE
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(raw, 9))
        + _chunk(b"IEND", b"")
    )
    if len(data) > _MAX_GUIDE_BYTES:
        raise ValueError("guide raster exceeds its bound")
    return data


def png_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 33 or not data.startswith(_PNG_SIGNATURE):
        raise ValueError("guide PNG is invalid")
    return struct.unpack(">II", data[16:24])


def _stroke(width: int, height: int) -> int:
    return max(2, min(width, height) // 256)


class _Canvas:
    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height
        self.pixels = bytearray([_BACKGROUND]) * (width * height)

    def line(self, y: int, value: int) -> None:
        if not 0 <= y < self.height:
            return
        offset = y * self.width
        self.pixels[offset : offset + self.width] = bytes([value]) * self.width

    def rect(self, x0: int, y0: int, x1: int, y1: int, value: int) -> None:
        left = max(0, min(self.width, x0))
        right = max(0, min(self.width, x1))
        top = max(0, min(self.height, y0))
        bottom = max(0, min(self.height, y1))
        if left >= right or top >= bottom:
            return
        row = bytes([value]) * (right - left)
        for y in range(top, bottom):
            offset = y * self.width + left
            self.pixels[offset : offset + len(row)] = row

    def ellipse(self, x0: int, y0: int, x1: int, y1: int, value: int) -> None:
        left = max(0, min(self.width, x0))
        right = max(0, min(self.width, x1))
        top = max(0, min(self.height, y0))
        bottom = max(0, min(self.height, y1))
        if left >= right or top >= bottom:
            return
        rx = (right - left) / 2.0
        ry = (bottom - top) / 2.0
        cx = left + rx
        cy = top + ry
        if rx <= 0 or ry <= 0:
            return
        for y in range(top, bottom):
            dy = (y + 0.5 - cy) / ry
            if dy * dy > 1.0:
                continue
            half = rx * (1.0 - dy * dy) ** 0.5
            start = max(left, int(round(cx - half)))
            end = min(right, int(round(cx + half)))
            if start < end:
                offset = y * self.width + start
                self.pixels[offset : offset + (end - start)] = bytes([value]) * (end - start)

    def polygon(self, points: tuple[tuple[int, int], ...], value: int) -> None:
        if len(points) < 3:
            return
        ys = [point[1] for point in points]
        top = max(0, min(ys))
        bottom = min(self.height - 1, max(ys))
        if top > bottom:
            return
        for y in range(top, bottom + 1):
            centre = y + 0.5
            crossings: list[float] = []
            for index, (x0, y0) in enumerate(points):
                x1, y1 = points[(index + 1) % len(points)]
                if y0 == y1:
                    continue
                if min(y0, y1) <= centre < max(y0, y1):
                    crossings.append(x0 + (centre - y0) * (x1 - x0) / (y1 - y0))
            crossings.sort()
            for index in range(0, len(crossings) - 1, 2):
                start = max(0, int(round(crossings[index])))
                end = min(self.width, int(round(crossings[index + 1])))
                if start < end:
                    offset = y * self.width + start
                    self.pixels[offset : offset + (end - start)] = bytes([value]) * (end - start)

    def segment(self, x0: int, y0: int, x1: int, y1: int, value: int, stroke: int) -> None:
        steps = max(abs(x1 - x0), abs(y1 - y0))
        if steps == 0:
            self.rect(x0, y0, x0 + stroke, y0 + stroke, value)
            return
        half = stroke // 2
        for index in range(steps + 1):
            x = round(x0 + (x1 - x0) * index / steps)
            y = round(y0 + (y1 - y0) * index / steps)
            self.rect(x - half, y - half, x - half + stroke, y - half + stroke, value)

    def polygon_outline(self, points: tuple[tuple[int, int], ...], value: int, stroke: int) -> None:
        for index, (x0, y0) in enumerate(points):
            x1, y1 = points[(index + 1) % len(points)]
            self.segment(x0, y0, x1, y1, value, stroke)

    def shape(self, kind: str, box: tuple[int, int, int, int], tone: int, stroke: int) -> None:
        x0, y0, x1, y1 = box
        if x1 - x0 < 4 or y1 - y0 < 4:
            self.rect(x0, y0, x1, y1, tone)
            return
        fill = (x0 + stroke, y0 + stroke, x1 - stroke, y1 - stroke)
        if kind in _ELLIPSE_TYPES:
            self.ellipse(x0, y0, x1, y1, _OUTLINE)
            self.ellipse(fill[0], fill[1], fill[2], fill[3], tone)
        else:
            self.rect(x0, y0, x1, y1, _OUTLINE)
            self.rect(fill[0], fill[1], fill[2], fill[3], tone)


def _box(
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    width: int,
    height: int,
) -> tuple[int, int, int, int]:
    left = x0 * width // 1000
    top = y0 * height // 1000
    right = max(left + 1, x1 * width // 1000)
    bottom = max(top + 1, y1 * height // 1000)
    return left, top, right, bottom


def _parents(composition: PanelCompositionV1) -> dict[str, str]:
    parents: dict[str, str] = {}
    for relation in composition.relations:
        if relation.predicate == "part_of":
            parents[relation.subject] = relation.object
    return parents


def _element_order(element: CompositionElementV1) -> tuple[int, str]:
    return _DEPTH_RANK[element.depth], element.key


def _ordered_elements(
    composition: PanelCompositionV1, parents: dict[str, str]
) -> list[CompositionElementV1]:
    elements = [
        element
        for element in composition.elements
        if element.confidence == "confirmed" and element.bbox is not None
    ]
    by_key = {element.key: element for element in elements}
    children: dict[str, list[CompositionElementV1]] = {}
    roots: list[CompositionElementV1] = []
    for element in elements:
        parent = parents.get(element.key)
        if parent is not None and parent in by_key:
            children.setdefault(parent, []).append(element)
        else:
            roots.append(element)

    visited: set[str] = set()

    def walk(element: CompositionElementV1) -> Iterator[CompositionElementV1]:
        if element.key in visited:
            return
        visited.add(element.key)
        yield element
        for child in sorted(children.get(element.key, ()), key=_element_order):
            yield from walk(child)

    ordered: list[CompositionElementV1] = []
    for root in sorted(roots, key=_element_order):
        ordered.extend(walk(root))
    # Defensive: a malformed part_of cycle has no root. Keep it renderable and
    # deterministic instead of silently dropping those elements.
    for element in sorted(elements, key=_element_order):
        if element.key not in visited:
            ordered.extend(walk(element))
    return ordered


@dataclass(frozen=True, slots=True)
class _SideFace:
    inner_x: int
    outer_x: int
    top_outer: int
    bottom_outer: int
    front_right: bool
    tone: int
    height: int


def _front_on_right(axis: str) -> bool:
    return axis in {"ltr", "three_quarter_front", "diagonal"}


def _draw_vehicle_side(
    canvas: _Canvas,
    box: tuple[int, int, int, int],
    *,
    tone: int,
    axis: str,
    stroke: int,
) -> _SideFace | None:
    x0, y0, x1, y1 = box
    width = x1 - x0
    height = y1 - y0
    if width < 10 * stroke or height < 10 * stroke:
        canvas.shape("other", box, tone, stroke)
        return None

    margin = max(stroke, width // 40)
    wheel_radius = max(stroke * 2, min(width // 12, height // 12))
    wheel_centre = y1 - wheel_radius - height // 40
    roof = y0 + height * 10 // 100
    body_bottom = wheel_centre - wheel_radius // 2

    perspective = axis in {"three_quarter_front", "diagonal"}
    front_width = max(stroke * 3, width * 12 // 100) if perspective else 0
    front_right = _front_on_right(axis)
    body_left = x0 + margin + (front_width if perspective and not front_right else 0)
    body_right = x1 - margin - (front_width if perspective and front_right else 0)
    if body_right - body_left < 8 * stroke:
        canvas.shape("other", box, tone, stroke)
        return None

    canvas.rect(body_left, roof, body_right, body_bottom, _OUTLINE)
    canvas.rect(body_left + stroke, roof + stroke, body_right - stroke, body_bottom - stroke, tone)
    canvas.rect(
        body_left + stroke,
        roof + stroke,
        body_right - stroke,
        roof + stroke * 2,
        _OUTLINE,
    )

    window_left = body_left + width * 4 // 100
    window_right = body_right - width * 4 // 100
    window_top = roof + height * 11 // 100
    window_bottom = roof + height * 28 // 100
    if window_right - window_left > 4 * stroke and window_bottom - window_top > 2 * stroke:
        canvas.rect(window_left, window_top, window_right, window_bottom, _OUTLINE)
        canvas.rect(
            window_left + stroke,
            window_top + stroke,
            window_right - stroke,
            window_bottom - stroke,
            _WINDOW,
        )
        span = window_right - window_left - 2 * stroke
        for index in range(1, 4):
            divider = window_left + stroke + span * index // 4
            canvas.rect(
                divider - stroke // 2,
                window_top + stroke,
                divider + stroke // 2 + 1,
                window_bottom - stroke,
                _OUTLINE,
            )

    skirt = body_bottom - height * 8 // 100
    canvas.rect(body_left + stroke, skirt, body_right - stroke, skirt + stroke, _OUTLINE)

    for centre_x in (body_left + width * 18 // 100, body_right - width * 18 // 100):
        canvas.ellipse(
            centre_x - wheel_radius,
            wheel_centre - wheel_radius,
            centre_x + wheel_radius,
            wheel_centre + wheel_radius,
            _OUTLINE,
        )
        inner = max(1, stroke)
        canvas.ellipse(
            centre_x - wheel_radius + inner,
            wheel_centre - wheel_radius + inner,
            centre_x + wheel_radius - inner,
            wheel_centre + wheel_radius - inner,
            _WHEEL,
        )
        hub = max(1, wheel_radius // 2)
        canvas.ellipse(
            centre_x - hub,
            wheel_centre - hub,
            centre_x + hub,
            wheel_centre + hub,
            _WHEEL_HUB,
        )

    if not perspective:
        return None
    if front_right:
        inner_x = body_right - stroke
        outer_x = min(x1 - margin, body_right + front_width)
    else:
        inner_x = body_left + stroke
        outer_x = max(x0 + margin, body_left - front_width)
    return _SideFace(
        inner_x=inner_x,
        outer_x=outer_x,
        top_outer=roof + height * 2 // 100,
        bottom_outer=body_bottom - height * 2 // 100,
        front_right=front_right,
        tone=tone,
        height=height,
    )


def _draw_side_face(canvas: _Canvas, face: _SideFace, *, stroke: int) -> None:
    inner_x = face.inner_x
    outer_x = face.outer_x
    front_right = face.front_right
    height = face.height
    face_points = (
        (inner_x, face.top_outer - face.height * 2 // 100),
        (outer_x, face.top_outer),
        (outer_x, face.bottom_outer),
        (inner_x, face.bottom_outer + face.height * 2 // 100),
    )
    canvas.polygon(face_points, _OUTLINE)
    inset = max(1, stroke)
    canvas.polygon(
        (
            (inner_x + (inset if front_right else -inset), face_points[0][1] + inset),
            (outer_x - (inset if front_right else -inset), face_points[1][1] + inset),
            (outer_x - (inset if front_right else -inset), face_points[2][1] - inset),
            (inner_x + (inset if front_right else -inset), face_points[3][1] - inset),
        ),
        max(0, face.tone - 16),
    )
    canvas.polygon_outline(face_points, _OUTLINE, stroke)

    face_width = abs(outer_x - inner_x)
    direction = 1 if front_right else -1
    windshield_left = inner_x + direction * face_width * 25 // 100
    windshield_right = outer_x - direction * face_width * 15 // 100
    windshield_top = face.top_outer + height * 8 // 100
    windshield_bottom = face.top_outer + height * 26 // 100
    if abs(windshield_right - windshield_left) > 2 * stroke:
        windshield = (
            (windshield_left, windshield_top),
            (windshield_right, windshield_top + height * 2 // 100),
            (windshield_right, windshield_bottom),
            (windshield_left, windshield_bottom),
        )
        canvas.polygon(windshield, _WINDOW)
        canvas.polygon_outline(windshield, _OUTLINE, stroke)

    headlight_x = outer_x - direction * face_width * 20 // 100
    headlight_y = face.bottom_outer - height * 8 // 100
    headlight_r = max(stroke, height * 3 // 100)
    canvas.ellipse(
        headlight_x - headlight_r,
        headlight_y - headlight_r,
        headlight_x + headlight_r,
        headlight_y + headlight_r,
        _OUTLINE,
    )
    canvas.ellipse(
        headlight_x - headlight_r + stroke,
        headlight_y - headlight_r + stroke,
        headlight_x + headlight_r - stroke,
        headlight_y + headlight_r - stroke,
        _WINDOW,
    )


def _draw_vehicle_front(
    canvas: _Canvas,
    box: tuple[int, int, int, int],
    *,
    tone: int,
    stroke: int,
) -> None:
    x0, y0, x1, y1 = box
    width = x1 - x0
    height = y1 - y0
    if width < 10 * stroke or height < 10 * stroke:
        canvas.shape("other", box, tone, stroke)
        return

    margin = max(stroke * 2, width * 18 // 100)
    body_left = x0 + margin
    body_right = x1 - margin
    roof = y0 + height * 9 // 100
    wheel_radius = max(stroke * 2, min(width // 10, height // 14))
    wheel_centre = y1 - wheel_radius - height // 40
    body_bottom = wheel_centre - wheel_radius // 2

    canvas.rect(body_left, roof, body_right, body_bottom, _OUTLINE)
    canvas.rect(body_left + stroke, roof + stroke, body_right - stroke, body_bottom - stroke, tone)
    canvas.rect(
        body_left + stroke,
        roof + stroke,
        body_right - stroke,
        roof + stroke * 2,
        _OUTLINE,
    )

    window_left = body_left + width * 6 // 100
    window_right = body_right - width * 6 // 100
    window_top = roof + height * 11 // 100
    window_bottom = roof + height * 30 // 100
    canvas.rect(window_left, window_top, window_right, window_bottom, _OUTLINE)
    canvas.rect(
        window_left + stroke,
        window_top + stroke,
        window_right - stroke,
        window_bottom - stroke,
        _WINDOW,
    )
    divider = (window_left + window_right) // 2
    canvas.rect(
        divider - stroke // 2,
        window_top + stroke,
        divider + stroke // 2 + 1,
        window_bottom - stroke,
        _OUTLINE,
    )

    lamp_radius = max(stroke, height * 4 // 100)
    lamp_y = body_bottom - height * 10 // 100
    for lamp_x in (body_left + width * 18 // 100, body_right - width * 18 // 100):
        canvas.ellipse(
            lamp_x - lamp_radius,
            lamp_y - lamp_radius,
            lamp_x + lamp_radius,
            lamp_y + lamp_radius,
            _OUTLINE,
        )
        canvas.ellipse(
            lamp_x - lamp_radius + stroke,
            lamp_y - lamp_radius + stroke,
            lamp_x + lamp_radius - stroke,
            lamp_y + lamp_radius - stroke,
            _WINDOW,
        )

    for centre_x in (body_left + width * 10 // 100, body_right - width * 10 // 100):
        canvas.ellipse(
            centre_x - wheel_radius,
            wheel_centre - wheel_radius,
            centre_x + wheel_radius,
            wheel_centre + wheel_radius,
            _OUTLINE,
        )
        inner = max(1, stroke)
        canvas.ellipse(
            centre_x - wheel_radius + inner,
            wheel_centre - wheel_radius + inner,
            centre_x + wheel_radius - inner,
            wheel_centre + wheel_radius - inner,
            _WHEEL,
        )


def _draw_vehicle(
    canvas: _Canvas,
    element: CompositionElementV1,
    framing: CompositionFramingV1,
    *,
    width: int,
    height: int,
    stroke: int,
    children: tuple[CompositionElementV1, ...],
) -> None:
    bbox = element.bbox
    assert bbox is not None
    box = _box(bbox.x0, bbox.y0, bbox.x1, bbox.y1, width, height)
    tone = _DEPTH_TONE[element.depth]
    if framing.subject_axis in {"toward", "away"}:
        _draw_vehicle_front(canvas, box, tone=tone, stroke=stroke)
        face = None
    else:
        face = _draw_vehicle_side(
            canvas,
            box,
            tone=tone,
            axis=framing.subject_axis,
            stroke=stroke,
        )
    for child in children:
        if child.type in _OPENING_TYPES:
            _draw_opening(canvas, child, width=width, height=height, stroke=stroke)
        else:
            child_bbox = child.bbox
            assert child_bbox is not None
            canvas.shape(
                child.type,
                _box(child_bbox.x0, child_bbox.y0, child_bbox.x1, child_bbox.y1, width, height),
                _DEPTH_TONE[child.depth],
                stroke,
            )
    if face is not None:
        _draw_side_face(canvas, face, stroke=stroke)


def _draw_opening(
    canvas: _Canvas,
    element: CompositionElementV1,
    *,
    width: int,
    height: int,
    stroke: int,
) -> None:
    bbox = element.bbox
    assert bbox is not None
    left, top, right, bottom = _box(bbox.x0, bbox.y0, bbox.x1, bbox.y1, width, height)
    if right - left < 4 * stroke or bottom - top < 4 * stroke:
        canvas.shape(element.type, (left, top, right, bottom), _OPENING, stroke)
        return
    tone = _WINDOW if element.type == "window" else _OPENING
    canvas.rect(left, top, right, bottom, _OUTLINE)
    canvas.rect(left + stroke, top + stroke, right - stroke, bottom - stroke, tone)
    centre = (left + right) // 2
    canvas.rect(
        centre - stroke // 2, top + stroke, centre + stroke // 2 + 1, bottom - stroke, _OUTLINE
    )
    if bottom - top > 20 * stroke:
        handle_y = top + (bottom - top) * 55 // 100
        handle_left = left + (right - left) * 22 // 100
        handle_right = left + (right - left) * 36 // 100
        canvas.rect(handle_left, handle_y, handle_right, handle_y + stroke, _OUTLINE)


def _draw_environment(
    canvas: _Canvas,
    element: CompositionElementV1,
    *,
    width: int,
    height: int,
    stroke: int,
) -> None:
    bbox = element.bbox
    assert bbox is not None
    box = _box(bbox.x0, bbox.y0, bbox.x1, bbox.y1, width, height)
    tone = _DEPTH_TONE[element.depth]
    canvas.shape(element.type, box, tone, stroke)
    if element.type == "curb":
        canvas.rect(box[0], box[1], box[2], box[1] + stroke, _OUTLINE)
        canvas.rect(box[0], box[3] - stroke, box[2], box[3], _OUTLINE)


def render_guide_png(
    composition: PanelCompositionV1,
    *,
    width: int,
    height: int,
) -> bytes:
    """Render one deterministic scene guide at the exact requested dimensions."""

    if width < 64 or height < 64 or width % 8 or height % 8:
        raise ValueError("guide dimensions are invalid")
    if composition.guide.kind != "derived_line":
        raise ValueError("artist sketches are never regenerated")
    stroke = _stroke(width, height)
    canvas = _Canvas(width, height)
    if 0 < composition.framing.horizon_permille < 1000:
        canvas.line(composition.framing.horizon_permille * height // 1000, _HORIZON)
    parents = _parents(composition)
    ordered = _ordered_elements(composition, parents)
    ordered_keys = {item.key for item in ordered}
    children: dict[str, list[CompositionElementV1]] = {}
    for element in ordered:
        parent = parents.get(element.key)
        if parent is not None and parent in ordered_keys:
            children.setdefault(parent, []).append(element)
    drawn: set[str] = set()
    for element in ordered:
        if element.key in drawn:
            continue
        if element.type == "vehicle":
            nested = tuple(children.get(element.key, ()))
            _draw_vehicle(
                canvas,
                element,
                composition.framing,
                width=width,
                height=height,
                stroke=stroke,
                children=nested,
            )
            drawn.update(child.key for child in nested)
        elif element.type in _OPENING_TYPES:
            _draw_opening(canvas, element, width=width, height=height, stroke=stroke)
        elif element.type in _ENVIRONMENT_TYPES:
            _draw_environment(canvas, element, width=width, height=height, stroke=stroke)
        else:
            bbox = element.bbox
            assert bbox is not None
            canvas.shape(
                element.type,
                _box(bbox.x0, bbox.y0, bbox.x1, bbox.y1, width, height),
                _DEPTH_TONE[element.depth],
                stroke,
            )
    return encode_grayscale_png(width, height, bytes(canvas.pixels))


def guide_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_guide(data: bytes, *, width: int, height: int, sha256: str) -> None:
    actual_width, actual_height = png_dimensions(data)
    if (actual_width, actual_height) != (width, height):
        raise ValueError("guide dimensions do not match the composition")
    if guide_digest(data) != sha256:
        raise ValueError("guide digest does not match the composition")


__all__ = [
    "encode_grayscale_png",
    "guide_digest",
    "png_dimensions",
    "render_guide_png",
    "verify_guide",
]
