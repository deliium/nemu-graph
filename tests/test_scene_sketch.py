"""Deterministic scene-guide rendering: geometry, bounds, and provenance."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import composition_support as compose

from nemu_graph.domain.panel_composition import (
    CompositionElementV1,
    CompositionFramingV1,
    PanelCompositionV1,
)
from nemu_graph.scene_sketch.guide_png import (
    encode_grayscale_png,
    guide_digest,
    png_dimensions,
    render_guide_png,
    verify_guide,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "composition" / "bus-panel.guide.png"


def _decode_grayscale(data: bytes) -> tuple[int, int, bytes]:
    width, height = png_dimensions(data)
    offset = 8
    compressed = bytearray()
    color_type = None
    while offset < len(data):
        length = struct.unpack(">I", data[offset : offset + 4])[0]
        kind = data[offset + 4 : offset + 8]
        payload = data[offset + 8 : offset + 8 + length]
        if kind == b"IHDR":
            color_type = payload[9]
        if kind == b"IDAT":
            compressed.extend(payload)
        offset += 12 + length
    assert color_type == 0
    raw = zlib.decompress(bytes(compressed))
    rows = []
    stride = width
    for index in range(height):
        start = index * (stride + 1)
        assert raw[start] == 0
        rows.append(raw[start + 1 : start + 1 + stride])
    return width, height, b"".join(rows)


def _pixel(data: bytes, x: int, y: int) -> int:
    width, height, pixels = _decode_grayscale(data)
    assert 0 <= x < width and 0 <= y < height
    return pixels[y * width + x]


def test_guide_is_deterministic_and_has_exact_dimensions() -> None:
    plan, _ = compose.make_plan(width=128, height=192)
    first = render_guide_png(plan, width=128, height=192)
    second = render_guide_png(plan, width=128, height=192)
    assert first == second
    assert png_dimensions(first) == (128, 192)
    verify_guide(first, width=128, height=192, sha256=guide_digest(first))


def test_guide_matches_the_checked_in_bus_fixture() -> None:
    plan, _ = compose.make_plan(width=128, height=192)
    rendered = render_guide_png(plan, width=128, height=192)
    assert rendered == FIXTURE.read_bytes()
    assert plan.guide.sha256 == guide_digest(rendered)


def test_unknown_and_inferred_geometry_is_not_drawn() -> None:
    plan, _ = compose.make_plan(width=128, height=192)
    payload = plan.model_dump(mode="python")
    payload["elements"] = (
        *payload["elements"],
        CompositionElementV1(
            key="unknown_bus_detail",
            label="bus interior",
            type="other",
            role="prop",
            depth="middle",
            bbox=None,
            grounding="artist",
        ).model_dump(mode="python"),
        CompositionElementV1(
            key="inferred_crowd",
            label="crowd",
            type="other",
            role="background",
            depth="background",
            bbox={"x0": 0, "y0": 0, "x1": 80, "y1": 80},
            grounding="llm_inferred",
            confidence="inferred",
        ).model_dump(mode="python"),
    )
    expanded = PanelCompositionV1.model_validate(payload)
    rendered = render_guide_png(expanded, width=128, height=192)
    # The upper-left corner is deliberately reserved: neither the unknown
    # element nor the inferred crowd may paint there.
    assert _pixel(rendered, 2, 2) == 255


def test_guide_contains_no_page_furniture_or_text_chunks() -> None:
    plan, _ = compose.make_plan(width=128, height=192)
    data = render_guide_png(plan, width=128, height=192)
    assert b"tEXt" not in data
    assert b"iTXt" not in data
    assert b"zTXt" not in data
    assert not data.startswith(b"<svg")
    structural = (
        Path(__file__).resolve().parents[1]
        / "tests"
        / "fixtures"
        / "structural-nemu"
        / "page-02.svg"
    )
    assert structural.read_bytes() != data


def test_vehicle_guide_has_type_level_anatomy_not_a_plain_rectangle() -> None:
    plan, _ = compose.make_plan(width=128, height=192)
    rendered = render_guide_png(plan, width=128, height=192)
    # Bus bbox in the 128 x 192 raster is approximately x=10..117, y=49..145.
    assert _pixel(rendered, 20, 75) == 214  # window band
    assert _pixel(rendered, 20, 110) == 150  # body fill
    assert _pixel(rendered, 64, 140) == 255  # road/ground visible between wheels
    wheel_tones = {_pixel(rendered, x, y) for x, y in ((31, 128), (32, 135), (81, 128), (80, 135))}
    assert any(tone < 80 for tone in wheel_tones)
    assert any(tone == 190 for tone in wheel_tones)
    assert (
        len({_pixel(rendered, x, y) for x, y in ((20, 75), (20, 110), (31, 135), (64, 140))}) >= 3
    )


def test_subject_axis_changes_the_generated_vehicle_silhouette() -> None:
    plan, _ = compose.make_plan(width=128, height=192)
    side_view = plan.model_copy(
        update={
            "framing": CompositionFramingV1(
                horizon_permille=620,
                frame_fill_permille=480,
                subject_axis="ltr",
                orientation="portrait",
            )
        }
    )
    three_quarter = plan.model_copy(
        update={
            "framing": CompositionFramingV1(
                horizon_permille=620,
                frame_fill_permille=480,
                subject_axis="three_quarter_front",
                orientation="portrait",
            )
        }
    )
    assert render_guide_png(side_view, width=128, height=192) != render_guide_png(
        three_quarter, width=128, height=192
    )


def test_part_of_controls_child_layer_order_inside_a_vehicle() -> None:
    plan, _ = compose.make_plan(width=128, height=192)
    without_parts = plan.model_copy(
        update={
            "relations": tuple(
                relation for relation in plan.relations if relation.predicate != "part_of"
            )
        }
    )
    assert render_guide_png(plan, width=128, height=192) != render_guide_png(
        without_parts, width=128, height=192
    )


def test_artist_sketch_guides_are_never_regenerated() -> None:
    plan, guide = compose.make_plan(width=128, height=192)
    payload = plan.model_dump(mode="python")
    payload["guide"] = {
        "kind": "artist_sketch",
        "width": 128,
        "height": 192,
        "sha256": guide_digest(guide),
    }
    artist = PanelCompositionV1.model_validate(payload)
    try:
        render_guide_png(artist, width=128, height=192)
    except ValueError:
        pass
    else:
        raise AssertionError("artist sketches must never be regenerated")


def test_grayscale_encoder_rejects_invalid_buffers() -> None:
    try:
        encode_grayscale_png(2, 2, b"\x00")
    except ValueError:
        pass
    else:
        raise AssertionError("invalid raster must be rejected")
