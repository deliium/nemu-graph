"""Deterministic structural SVG golden and readback coverage."""

from __future__ import annotations

import hashlib
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from uuid import UUID, uuid5

from nemu_graph.composition.structural_svg import render_structural_svg
from nemu_graph.domain.structural_nemu import (
    ProjectedBlockingV1,
    ProjectedEyelineV1,
    ProjectedPanelV1,
    ProjectedTextV1,
    StructuralPageInputV1,
    StructuralPageLayoutV1,
    decode_structural_layout,
    encode_structural_layout,
    preset_geometry,
    structural_page_id,
    structural_text_id,
)
from nemu_graph.layout.structural_layout import layout_page

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "structural-nemu"
PROJECT_ID = UUID("11111111-1111-4111-8111-111111111111")
CHAPTER_ID = UUID("10000000-0000-4000-8000-000000000001")
_UPDATE = os.environ.get("NEMU_UPDATE_STRUCTURAL_GOLDENS") == "1"


def _text(page_id: UUID, event_id: int, kind: str, payload: str, preference: str):
    return ProjectedTextV1(
        text_id=structural_text_id(page_id, event_id),
        event_id=event_id,
        kind=kind,  # type: ignore[arg-type]
        text=payload,
        sha256=hashlib.sha256(payload.encode("utf-8")).hexdigest(),
        region_ordinal=2,
        preference=preference,  # type: ignore[arg-type]
    )


def _panel(
    page_id: UUID,
    index: int,
    *,
    shot: str = "medium",
    emphasis: str = "normal",
    location: bool = True,
    blocking: tuple[tuple[str, str, str], ...] = (),
    eyelines: tuple[tuple[str, str, str | None], ...] = (),
    texts: tuple[ProjectedTextV1, ...] = (),
) -> ProjectedPanelV1:
    return ProjectedPanelV1(
        panel_id=uuid5(page_id, f"panel-{index}"),
        beat_ids=(f"beat-{index}",),
        role="story",
        shot_scale=shot,  # type: ignore[arg-type]
        camera_angle="eye_level",
        emphasis=emphasis,  # type: ignore[arg-type]
        location_present=location,
        blocking=tuple(
            ProjectedBlockingV1(
                subject_key=key,
                lane=lane,  # type: ignore[arg-type]
                depth=depth,  # type: ignore[arg-type]
            )
            for key, lane, depth in blocking
        ),
        eyelines=tuple(
            ProjectedEyelineV1(
                subject_key=key,
                look=look,  # type: ignore[arg-type]
                target_subject_key=target,
            )
            for key, look, target in eyelines
        ),
        texts=texts,
    )


def _pages() -> dict[int, StructuralPageInputV1]:
    pages: dict[int, StructuralPageInputV1] = {}
    for number in range(1, 5):
        page_id = structural_page_id(CHAPTER_ID, number)
        if number == 1:
            panels = (
                _panel(
                    page_id,
                    0,
                    shot="wide",
                    location=True,
                    blocking=(("aoi", "left", "foreground"), ("ren", "right", "background")),
                    eyelines=(("aoi", "right", "ren"), ("ren", "left", "aoi")),
                    texts=(_text(page_id, 1, "dialogue", "「待った？」", "upper"),),
                ),
            )
        elif number == 2:
            panels = (
                _panel(
                    page_id,
                    0,
                    shot="medium",
                    location=True,
                    texts=(
                        _text(page_id, 1, "dialogue", "「また明日」", "upper"),
                        _text(page_id, 2, "caption", "The rain answers for her.", "upper"),
                    ),
                ),
                _panel(
                    page_id,
                    1,
                    shot="close",
                    location=False,
                    blocking=(("shadow", "offscreen", "background"),),
                ),
            )
        elif number == 3:
            panels = (
                _panel(
                    page_id,
                    0,
                    shot="detail",
                    location=True,
                    blocking=(("aoi", "center", "middle"),),
                    texts=(_text(page_id, 1, "sfx", "ザアア", "upper"),),
                ),
                _panel(
                    page_id,
                    1,
                    shot="medium",
                    location=True,
                    texts=(_text(page_id, 2, "caption", "あ\tい\r\n\r\nう\r", "lower"),),
                ),
                _panel(
                    page_id,
                    2,
                    shot="medium",
                    location=True,
                    texts=(_text(page_id, 3, "dialogue", "&<script>", "upper"),),
                ),
                _panel(page_id, 3, shot="wide", location=False),
            )
        else:
            panels = (
                _panel(page_id, 0, shot="medium", emphasis="low", location=True),
                _panel(
                    page_id,
                    1,
                    shot="wide",
                    emphasis="high",
                    location=True,
                    texts=(_text(page_id, 1, "dialogue", "「待った？」" * 4, "upper"),),
                ),
                _panel(page_id, 2, shot="medium", emphasis="low", location=True),
                _panel(
                    page_id,
                    3,
                    shot="wide",
                    emphasis="high",
                    location=True,
                    texts=(_text(page_id, 2, "caption", "The streetlights flicker on.", "upper"),),
                ),
                _panel(page_id, 4, shot="medium", emphasis="low", location=False),
            )
        pages[number] = StructuralPageInputV1(
            project_id=PROJECT_ID,
            chapter_id=CHAPTER_ID,
            page_id=page_id,
            page_number=number,
            page_count=4,
            preset="manga",
            panels=panels if isinstance(panels, tuple) else tuple(panels),
        )
    return pages


def _materialize(number: int) -> tuple[StructuralPageInputV1, StructuralPageLayoutV1, bytes]:
    page = _pages()[number]
    result = layout_page(page)
    assert result.ok and result.layout is not None, [item.code for item in result.findings]
    layout = result.layout
    svg = render_structural_svg(page, layout)
    return page, layout, svg


def _paths(number: int) -> tuple[Path, Path, Path]:
    base = f"page-0{number}"
    return (
        FIXTURES / f"{base}.input.json",
        FIXTURES / f"{base}.layout.json",
        FIXTURES / f"{base}.svg",
    )


def _write_goldens() -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    for number in range(1, 5):
        _page, layout, svg = _materialize(number)
        _input_path, layout_path, svg_path = _paths(number)
        layout_path.write_bytes(encode_structural_layout(layout))
        svg_path.write_bytes(svg)


def test_golden_update_rewrites_only_layout_and_svg(tmp_path: Path, monkeypatch) -> None:
    page, layout, svg = _materialize(1)
    module = sys.modules[__name__]
    paths = {
        number: (
            tmp_path / f"page-0{number}.input.json",
            tmp_path / f"page-0{number}.layout.json",
            tmp_path / f"page-0{number}.svg",
        )
        for number in range(1, 5)
    }
    monkeypatch.setattr(module, "FIXTURES", tmp_path)
    monkeypatch.setattr(module, "_materialize", lambda _number: (page, layout, svg))
    monkeypatch.setattr(module, "_paths", lambda number: paths[number])
    sentinel = b"reviewed-input-must-not-change\n"
    for number in range(1, 5):
        paths[number][0].write_bytes(sentinel)

    _write_goldens()

    for number in range(1, 5):
        assert paths[number][0].read_bytes() == sentinel
        assert paths[number][1].is_file()
        assert paths[number][2].is_file()


def test_structural_svg_goldens_are_exact_and_reviewable() -> None:
    if _UPDATE:
        _write_goldens()
    for number in range(1, 5):
        page, _layout, svg = _materialize(number)
        input_path, layout_path, svg_path = _paths(number)
        golden_page = StructuralPageInputV1.model_validate_json(input_path.read_bytes())
        assert golden_page == page
        golden_layout = decode_structural_layout(layout_path.read_bytes())
        assert golden_layout == _layout
        assert render_structural_svg(golden_page, golden_layout) == svg
        assert svg == render_structural_svg(golden_page, golden_layout)
        assert svg_path.read_bytes() == svg


def test_svg_structure_ids_text_and_no_external_references() -> None:
    for number in range(1, 5):
        page, layout, svg = _materialize(number)
        root = ET.fromstring(svg)
        geometry = preset_geometry(layout.preset)
        assert root.attrib["width"] == str(geometry.bleed.width)
        assert root.attrib["height"] == str(geometry.bleed.height)
        assert root.attrib["viewBox"] == (
            f"{geometry.bleed.x} {geometry.bleed.y} {geometry.bleed.width} {geometry.bleed.height}"
        )
        assert root.attrib["id"] == f"page-{page.page_id}"
        panel_nodes = [
            item
            for item in root.iter()
            if item.tag.endswith("g") and item.attrib.get("id", "").startswith("panel-")
        ]
        assert [item.attrib["id"] for item in panel_nodes] == [
            f"panel-{panel.panel_id}" for panel in layout.panels
        ]
        assert [int(item.attrib["data-rtl-ordinal"]) for item in panel_nodes] == [
            panel.z_index + 1 for panel in layout.panels
        ]
        descriptions = [item.text or "" for item in root.iter() if item.tag.endswith("desc")]
        expected = [text.text for panel in page.panels for text in panel.texts]
        assert descriptions == expected
        for node in root.iter():
            for name, value in node.attrib.items():
                if "href" in name:
                    raise AssertionError("external reference")
                if "http" in value and name != "xmlns":
                    raise AssertionError("external URL")
                if value.startswith("url("):
                    assert value.startswith("url(#clip-")
        assert b"<script>" not in svg
        if number == 3:
            assert b"&amp;&lt;script&gt;" in svg


def test_cr_and_whitespace_round_trip_through_xml() -> None:
    page, layout, _svg = _materialize(3)
    payload = "あ\tい\r\n\r\nう\r"
    source = next(text for panel in page.panels for text in panel.texts if text.text == payload)
    reservation = next(
        text for panel in layout.panels for text in panel.texts if text.event_id == source.event_id
    )
    root = ET.fromstring(render_structural_svg(page, layout))
    descendants = [item for item in root.iter() if item.tag.endswith("desc")]
    assert payload in [item.text for item in descendants]
    spans = [
        item
        for item in root.iter()
        if item.tag.endswith("tspan") and item.attrib.get("x") == str(reservation.box.right - 12)
    ]
    assert [item.text or "" for item in spans[:4]] == ["あ    い", "", "う", ""]
    assert spans[0].attrib["textLength"] == "144"


def test_page_four_selects_unequal_template() -> None:
    _page, layout, _svg = _materialize(4)
    assert layout.template_id == "p5-b"
