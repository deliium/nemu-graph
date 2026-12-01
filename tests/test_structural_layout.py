"""Geometry, coverage, overflow, and fallback coverage for structural layout."""

from __future__ import annotations

import hashlib
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from nemu_graph.domain.structural_nemu import (
    LetteringLineV1,
    ProjectedPanelV1,
    ProjectedTextV1,
    StructuralPageInputV1,
    StructuralPageLayoutV1,
    structural_page_id,
    structural_text_id,
)
from nemu_graph.layout.structural_layout import (
    _TextUnfit,
    _validate_invariants,
    layout_page,
    measure_text,
    validate_layout,
)

CHAPTER_ID = UUID("10000000-0000-4000-8000-000000000001")
PROJECT_ID = UUID("11111111-1111-4111-8111-111111111111")


def _text(page_id: UUID, event_id: int, text: str, *, preference: str = "upper"):
    return ProjectedTextV1(
        text_id=structural_text_id(page_id, event_id),
        event_id=event_id,
        kind="dialogue",
        text=text,
        sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        region_ordinal=2,
        preference=preference,  # type: ignore[arg-type]
    )


def _page(
    count: int,
    *,
    preset: str = "manga",
    texts: dict[int, tuple[str, ...]] | None = None,
    preference: str = "upper",
) -> StructuralPageInputV1:
    page_id = structural_page_id(CHAPTER_ID, 1)
    panels = []
    for index in range(count):
        items = [
            _text(page_id, index + 1 + offset * 100, payload, preference=preference)
            for offset, payload in enumerate((texts or {}).get(index, ()))
        ]
        panels.append(
            ProjectedPanelV1(
                panel_id=uuid4(),
                beat_ids=(f"beat-{index}",),
                role="story",
                shot_scale="medium",
                camera_angle="eye_level",
                emphasis="normal",
                location_present=True,
                texts=tuple(items),
            )
        )
    return StructuralPageInputV1(
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        page_id=page_id,
        page_number=1,
        page_count=1,
        preset=preset,  # type: ignore[arg-type]
        panels=tuple(panels),
    )


def test_layouts_are_nonoverlapping_contained_and_valid() -> None:
    for count in (1, 2, 4, 5):
        page = _page(count)
        result = layout_page(page)
        assert result.ok and result.layout is not None
        assert validate_layout(page, result.layout) == ()
        for panel in result.layout.panels:
            assert panel.rect.contains(panel.note)
            assert panel.rect.contains(panel.art)
            assert panel.note.bottom <= panel.art.y


def test_validate_layout_rejects_wrong_template_geometry() -> None:
    page = _page(4)
    result = layout_page(page)
    assert result.layout is not None
    layout = result.layout
    mutated = layout.model_copy(
        update={
            "panels": (
                layout.panels[0].model_copy(
                    update={
                        "rect": layout.panels[0].rect.model_copy(
                            update={"x": layout.panels[0].rect.x + 1}
                        )
                    }
                ),
                *layout.panels[1:],
            )
        }
    )
    codes = {item.code for item in validate_layout(page, mutated)}
    assert "panel_clipped" in codes


def test_invariants_detect_overlap_gutter_and_reading_order() -> None:
    page = _page(2)
    result = layout_page(page)
    assert result.layout is not None
    layout = result.layout
    overlap = layout.model_copy(
        update={
            "panels": (
                layout.panels[0].model_copy(
                    update={
                        "rect": layout.panels[1].rect,
                        "normalized": layout.panels[1].normalized,
                    }
                ),
                layout.panels[1],
            )
        }
    )
    assert "panel_overlap" in {item.code for item in _validate_invariants(page, overlap)}
    reversed_order = layout.model_copy(
        update={"reading_order": tuple(reversed(layout.reading_order))}
    )
    assert "reading_order" in {item.code for item in _validate_invariants(page, reversed_order)}


def test_invariants_detect_gutter_violation() -> None:
    page = _page(4)
    result = layout_page(page)
    assert result.layout is not None
    layout = result.layout
    left = layout.panels[2]
    right = layout.panels[1]
    touching = layout.model_copy(
        update={
            "panels": (
                layout.panels[0],
                right.model_copy(
                    update={"rect": right.rect.model_copy(update={"x": left.rect.right})}
                ),
                left,
                layout.panels[3],
            )
        }
    )
    assert "gutter_too_small" in {item.code for item in _validate_invariants(page, touching)}


def test_invariants_detect_normalized_mismatch_and_clipped_region() -> None:
    page = _page(1)
    result = layout_page(page)
    assert result.layout is not None
    layout = result.layout
    panel = layout.panels[0]
    mismatched = layout.model_copy(
        update={
            "panels": (
                panel.model_copy(
                    update={"art": panel.art.model_copy(update={"height": panel.art.height + 1})}
                ),
            )
        }
    )
    codes = {item.code for item in _validate_invariants(page, mismatched)}
    assert "region_clipped" in codes


def test_invariants_detect_substituted_text() -> None:
    page = _page(1, texts={0: ("one", "two")})
    result = layout_page(page)
    assert result.layout is not None
    panel = result.layout.panels[0]
    swapped = layout_copy = result.layout.model_copy(
        update={"panels": (panel.model_copy(update={"texts": (panel.texts[1], panel.texts[0])}),)}
    )
    del layout_copy
    assert "text_coverage" in {item.code for item in _validate_invariants(page, swapped)}


def test_measurement_preserves_empty_lines_tabs_and_break_offsets() -> None:
    lines = measure_text("あ\tい\r\n\r\nう\r", 400)
    assert [
        (line.source_start, line.source_end, line.break_end, line.display_text) for line in lines
    ] == [
        (0, 3, 5, "あ    い"),
        (5, 5, 7, ""),
        (7, 8, 9, "う"),
        (9, 9, 9, ""),
    ]
    assert [line.cell_count for line in lines] == [6, 0, 1, 0]


def test_measurement_wraps_greedily_and_rejects_overwide_clusters() -> None:
    lines = measure_text("あ" * 10, 96)
    assert "".join(line.display_text for line in lines) == "あ" * 10
    assert all(line.cell_count <= (96 - 24) // 24 for line in lines)
    combining = "あ" + "\u0301" * 18
    with pytest.raises(_TextUnfit):
        measure_text(combining, 96)


def test_measurement_wraps_a_tab_at_the_boundary() -> None:
    lines = measure_text("abcdefg\thi", 216)
    assert [(line.display_text, line.cell_count) for line in lines] == [
        ("abcdefg", 7),
        ("    hi", 6),
    ]


def test_excessive_text_stack_reports_height_capacity() -> None:
    page = _page(1, preset="compact", texts={0: ("x\n" * 35,)})
    result = layout_page(page)
    assert result.layout is None
    assert any(
        item.code == "text_unfit"
        and item.capacity_unit == "height_px"
        and item.required is not None
        and item.available is not None
        and item.required > item.available
        for item in result.findings
    )


def test_compact_fit_failure_uses_safe_fallback() -> None:
    combining = "あ" + "\u0301" * 18
    page = _page(3, preset="compact", texts={1: (combining,)})
    result = layout_page(page)
    assert result.ok and result.layout is not None
    assert result.layout.template_id == "p3-safe"
    assert [item.code for item in result.findings] == ["fallback_template_used"]


def test_all_candidates_reject_overwide_text() -> None:
    overwide = "あ" + "\u0301" * 39
    page = _page(5, preset="compact", texts={1: (overwide,)})
    result = layout_page(page)
    assert result.layout is None
    assert result.findings[0].code == "page_overfull"
    assert {item.code for item in result.findings} >= {"page_overfull", "text_unfit"}
    assert any(item.capacity_unit == "cells" for item in result.findings)


def test_over_count_is_diagnosed_without_splitting() -> None:
    page = _page(9)
    result = layout_page(page)
    assert result.layout is None
    assert [item.code for item in result.findings] == ["page_overfull"]
    assert result.findings[0].required == 9
    assert result.findings[0].available == 8


def test_blank_lines_keep_vertical_reservation() -> None:
    page = _page(2, texts={0: ("a\r\n\r\nb",)})
    result = layout_page(page)
    assert result.ok and result.layout is not None
    reservation = result.layout.panels[0].texts[0]
    assert len(reservation.lines) == 3
    assert reservation.box.height == 24 + 32 * 3
    assert reservation.lines[1].display_text == ""


def test_invalid_xml_character_is_blocking() -> None:
    page = _page(1, texts={0: ("bad\u0001",)})
    result = layout_page(page)
    assert result.layout is None
    assert "invalid_text_character" in {item.code for item in result.findings}


def test_lower_preference_stacks_text_below_art() -> None:
    page = _page(1, texts={0: ("lower",)}, preference="lower")
    result = layout_page(page)
    assert result.ok and result.layout is not None
    panel = result.layout.panels[0]
    assert panel.texts[0].box.y > panel.art.y


def test_structural_page_layout_model_rejects_bad_reading_order() -> None:
    page = _page(2)
    result = layout_page(page)
    assert result.layout is not None
    payload = result.layout.model_dump(mode="json")
    payload["reading_order"] = list(reversed(payload["reading_order"]))
    with pytest.raises(ValidationError):
        StructuralPageLayoutV1.model_validate(payload)


def test_line_model_rejects_reversed_source() -> None:
    with pytest.raises(ValidationError):
        LetteringLineV1(
            source_start=4,
            source_end=3,
            break_end=4,
            display_text="x",
            cell_count=1,
        )
