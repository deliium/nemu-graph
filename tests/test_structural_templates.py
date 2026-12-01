"""Deterministic RTL template geometry and selection coverage."""

from __future__ import annotations

import hashlib
from uuid import UUID, uuid4

import pytest

from nemu_graph.domain.structural_nemu import (
    ProjectedPanelV1,
    ProjectedTextV1,
    RectPx,
    StructuralPageInputV1,
    preset_geometry,
    structural_page_id,
    structural_text_id,
)
from nemu_graph.layout.templates import candidate_for_id, ranked_candidates

CHAPTER_ID = UUID("10000000-0000-4000-8000-000000000001")
PROJECT_ID = UUID("11111111-1111-4111-8111-111111111111")


def _page(
    count: int,
    *,
    preset: str = "manga",
    emphasis: tuple[str, ...] | None = None,
    shots: tuple[str, ...] | None = None,
    texts: dict[int, str] | None = None,
) -> StructuralPageInputV1:
    page_id = structural_page_id(CHAPTER_ID, 1)
    panels = []
    for index in range(count):
        panel_id = uuid4()
        text_items = []
        if texts and index in texts:
            payload = texts[index]
            text_items.append(
                ProjectedTextV1(
                    text_id=structural_text_id(page_id, index + 1),
                    event_id=index + 1,
                    kind="dialogue",
                    text=payload,
                    sha256=hashlib.sha256(payload.encode("utf-8")).hexdigest(),
                    region_ordinal=2,
                    preference="upper",
                )
            )
        panels.append(
            ProjectedPanelV1(
                panel_id=panel_id,
                beat_ids=(f"beat-{index}",),
                role="story",
                shot_scale=(shots[index] if shots else "medium"),  # type: ignore[arg-type]
                camera_angle="eye_level",
                emphasis=(emphasis[index] if emphasis else "normal"),  # type: ignore[arg-type]
                location_present=True,
                texts=tuple(text_items),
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


def test_p4_a_manga_exact_rtl_rectangles() -> None:
    candidate = candidate_for_id(_page(4), "p4-a")
    assert [(r.x, r.y, r.width, r.height) for r in candidate.slots] == [
        (616, 96, 488, 788),
        (96, 96, 488, 788),
        (616, 916, 488, 788),
        (96, 916, 488, 788),
    ]


def test_one_two_and_five_panel_reference_rectangles() -> None:
    assert [(r.x, r.y, r.width, r.height) for r in candidate_for_id(_page(1), "p1-a").slots] == [
        (96, 96, 1008, 1608)
    ]
    assert [(r.x, r.y, r.width, r.height) for r in candidate_for_id(_page(2), "p2-a").slots] == [
        (616, 96, 488, 1608),
        (96, 96, 488, 1608),
    ]
    assert [(r.x, r.y, r.width, r.height) for r in candidate_for_id(_page(5), "p5-a").slots] == [
        (96, 96, 1008, 772),
        (616, 900, 488, 386),
        (96, 900, 488, 386),
        (616, 1318, 488, 386),
        (96, 1318, 488, 386),
    ]


@pytest.mark.parametrize("preset", ["manga", "compact"])
def test_catalog_enumerates_one_to_eight_with_rtl_and_gutters(preset: str) -> None:
    for count in range(1, 9):
        page = _page(count, preset=preset)
        candidates = ranked_candidates(page)
        assert candidates
        geometry = preset_geometry(preset)  # type: ignore[arg-type]
        seen_geometry: set[tuple[RectPx, ...]] = set()
        for candidate in candidates:
            assert len(candidate.slots) == count
            assert candidate.slots not in seen_geometry
            seen_geometry.add(candidate.slots)
            for slot in candidate.slots:
                assert geometry.safe.contains(slot)
                assert slot.width >= 216 and slot.height >= 192
            assert candidate.template_id != f"p{count}-safe" or candidate.safe
        normal = [item for item in candidates if not item.safe]
        assert [item.score for item in normal] == sorted(
            (item.score for item in normal), reverse=True
        )


def test_row_packing_fills_exact_available_height_and_width() -> None:
    page = _page(4)
    geometry = preset_geometry("manga")
    candidate = candidate_for_id(page, "p4-a")
    top = candidate.slots[0]
    bottom = candidate.slots[2]
    assert top.y == geometry.safe.y
    assert bottom.y + bottom.height == geometry.safe.bottom
    assert candidate.slots[0].x + candidate.slots[0].width == geometry.safe.right
    assert candidate.slots[1].x == geometry.safe.x
    assert candidate.slots[0].x - (candidate.slots[1].x + candidate.slots[1].width) == (
        geometry.gutter_px
    )


def test_score_rewards_emphasis_and_text_demand() -> None:
    normal = ranked_candidates(_page(2))[0].score
    left_heavy = ranked_candidates(_page(2, emphasis=("high", "low")))[0].score
    right_heavy = ranked_candidates(_page(2, emphasis=("low", "high")))[0].score
    assert left_heavy > right_heavy > normal
    text_heavy = ranked_candidates(_page(2, texts={1: "あ" * 60}))[0].score
    assert text_heavy > normal


def test_wide_and_close_shot_fit_changes_ranking() -> None:
    wide = ranked_candidates(_page(2, shots=("wide", "wide")))
    close = ranked_candidates(_page(2, shots=("close", "close")))
    assert wide[0].template_id == "p2-b"
    assert close[0].template_id in {"p2-a", "p2-b"}
    assert wide[0].score != close[0].score


def test_unknown_counts_are_semantic_failures() -> None:
    with pytest.raises(ValueError):
        ranked_candidates(_page(0))
    with pytest.raises(ValueError):
        ranked_candidates(_page(9))


def test_safe_candidate_is_distinct_or_collapsed() -> None:
    for count in (1, 2, 4, 6, 8):
        candidates = ranked_candidates(_page(count))
        safe = [item for item in candidates if item.safe]
        if count in (1, 6):
            assert safe == []
        else:
            assert len(safe) == 1
