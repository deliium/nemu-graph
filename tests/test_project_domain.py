"""Strict v2 creative entity and explicit Japanese reading-order tests."""

from __future__ import annotations

from uuid import UUID

import pytest
from pydantic import ValidationError

from nemu_graph.domain.project import (
    SFX,
    CameraDirection,
    Canvas,
    Chapter,
    CharacterPlacement,
    Dialogue,
    LayoutGeometry,
    NarrativeBeat,
    Page,
    Panel,
    Project,
    ReadingOrder,
    Scene,
    SpatialState,
)
from nemu_graph.domain.values import SourceProvenance

PROJECT_ID = UUID("11111111-1111-4111-8111-111111111111")
CHAPTER_ID = UUID("10000000-0000-4000-8000-000000000001")
SCENE_ID = UUID("20000000-0000-4000-8000-000000000001")
BEAT_ID = UUID("30000000-0000-4000-8000-000000000001")
PAGE_ID = UUID("40000000-0000-4000-8000-000000000001")
PANEL_LEFT = UUID("50000000-0000-4000-8000-000000000001")
PANEL_RIGHT = UUID("50000000-0000-4000-8000-000000000002")
DIALOGUE_ID = UUID("60000000-0000-4000-8000-000000000001")
SFX_ID = UUID("70000000-0000-4000-8000-000000000001")
CHARACTER_ID = UUID("80000000-0000-4000-8000-000000000001")


def _source() -> SourceProvenance:
    return SourceProvenance(kind="authored")


def _panel(
    panel_id: UUID = PANEL_LEFT,
    *,
    beat_id: UUID | None = None,
    geometry: LayoutGeometry | None = None,
    dialogue: tuple[Dialogue, ...] = (),
    sfx: tuple[SFX, ...] = (),
    intent: str = "Panel intent",
) -> Panel:
    return Panel(
        id=panel_id,
        source=_source(),
        intent=intent,
        beat_id=beat_id,
        camera=CameraDirection(framing="medium"),
        geometry=geometry,
        dialogue=dialogue,
        sfx=sfx,
    )


def _page(
    *panel_ids: UUID,
    order: tuple[UUID, ...] | None = None,
    canvas: Canvas | None = None,
    panels: tuple[Panel, ...] | None = None,
) -> Page:
    page_panels = (
        panels if panels is not None else tuple(_panel(panel_id) for panel_id in panel_ids)
    )
    ids = tuple(panel.id for panel in page_panels)
    return Page(
        id=PAGE_ID,
        source=_source(),
        panels=page_panels,
        reading_order=ReadingOrder(direction="rtl", panel_ids=order if order is not None else ids),
        canvas=canvas,
    )


def _chapter(
    *,
    chapter_id: UUID = CHAPTER_ID,
    pages: tuple[Page, ...] = (),
    scenes: tuple[Scene, ...] = (),
) -> Chapter:
    return Chapter(
        id=chapter_id,
        source=_source(),
        title="Chapter",
        scenes=scenes,
        pages=pages,
    )


def _project(*chapters: Chapter, title: str = "Project") -> Project:
    return Project(
        schema_version=2,
        id=PROJECT_ID,
        source=_source(),
        title=title,
        chapters=chapters,
    )


def test_empty_draft_is_valid() -> None:
    project = _project()

    assert project.chapters == ()
    assert _page().panels_in_reading_order() == ()


def test_titles_may_repeat_and_ids_are_authoritative() -> None:
    first = _panel(PANEL_LEFT, intent="Same title")
    second = _panel(PANEL_RIGHT, intent="Same title")

    page = _page(panels=(first, second))
    project = _project(_chapter(pages=(page,)))

    assert project.chapters[0].pages[0].panels[0].id == PANEL_LEFT
    assert project.chapters[0].pages[0].panels[1].id == PANEL_RIGHT


def test_rename_and_reorder_preserve_identity() -> None:
    panels = (_panel(PANEL_LEFT), _panel(PANEL_RIGHT))
    page = _page(panels=panels)
    first = _project(_chapter(pages=(page,)))

    renamed = panels[1].model_copy(update={"intent": "Renamed"})
    reordered = _page(panels=(renamed, panels[0]), order=(panels[0].id, renamed.id))
    second = _project(_chapter(pages=(reordered,)), title="Renamed project")

    assert first.chapters[0].pages[0].panels[1].id == PANEL_RIGHT
    assert second.chapters[0].pages[0].panels[0].id == PANEL_RIGHT
    assert [panel.id for panel in second.chapters[0].pages[0].panels_in_reading_order()] == [
        PANEL_LEFT,
        PANEL_RIGHT,
    ]


def test_duplicate_ids_per_entity_kind_are_rejected() -> None:
    with pytest.raises(ValidationError):
        _project(_chapter(), _chapter(chapter_id=CHAPTER_ID))

    duplicate_panels = (_panel(PANEL_LEFT), _panel(PANEL_LEFT, intent="duplicate"))
    with pytest.raises(ValidationError):
        _page(panels=duplicate_panels)

    with pytest.raises(ValidationError):
        _project(_chapter(pages=(_page(PANEL_LEFT),)), _chapter(pages=(_page(PANEL_LEFT),)))


def test_beat_reference_is_chapter_scoped() -> None:
    beat = NarrativeBeat(id=BEAT_ID, source=_source(), intent="Beat")
    scene = Scene(id=SCENE_ID, source=_source(), intent="Scene", beats=(beat,))
    page = _page(panels=(_panel(PANEL_LEFT, beat_id=BEAT_ID),))

    assert _project(_chapter(pages=(page,), scenes=(scene,)))

    with pytest.raises(ValidationError):
        _project(_chapter(pages=(_page(panels=(_panel(PANEL_LEFT, beat_id=BEAT_ID),)),)))

    with pytest.raises(ValidationError):
        _project(
            _chapter(scenes=(scene,)),
            _chapter(
                chapter_id=UUID("10000000-0000-4000-8000-000000000002"),
                pages=(_page(panels=(_panel(PANEL_LEFT, beat_id=BEAT_ID),)),),
            ),
        )


def test_duplicate_spatial_placements_are_rejected() -> None:
    placement = CharacterPlacement(character_id=CHARACTER_ID, position="left")
    with pytest.raises(ValidationError):
        SpatialState(placements=(placement, placement))


def test_narrative_and_camera_values_forbid_generation_and_editor_fields() -> None:
    with pytest.raises(ValidationError):
        Panel(
            id=PANEL_LEFT,
            source=_source(),
            intent="Panel",
            prompt="forbidden",
        )

    with pytest.raises(ValidationError):
        Page(
            id=PAGE_ID,
            source=_source(),
            reading_order=ReadingOrder(direction="rtl", panel_ids=()),
            raster="forbidden",
        )

    with pytest.raises(ValidationError):
        CameraDirection.model_validate({"framing": "close", "prompt": "forbidden"})

    with pytest.raises(ValidationError):
        Project.model_validate(
            {"schema_version": 2, "id": PROJECT_ID, "title": "P", "revision_id": "x"}
        )


def test_dialogue_is_verbatim_but_sfx_requires_text() -> None:
    dialogue = Dialogue(id=DIALOGUE_ID, source=_source(), text="")
    assert dialogue.text == ""
    assert Dialogue(id=DIALOGUE_ID, source=_source(), text="line", kind="speech")

    with pytest.raises(ValidationError):
        Dialogue(
            id=DIALOGUE_ID,
            source=_source(),
            text="narration",
            kind="narration",
            speaker_id=CHARACTER_ID,
        )
    with pytest.raises(ValidationError):
        SFX(id=SFX_ID, source=_source(), text="  ")


def test_rtl_reading_order_is_independent_of_array_and_z_order() -> None:
    left = _panel(
        PANEL_LEFT,
        geometry=LayoutGeometry(x_px=0, y_px=0, width_px=100, height_px=100, z_index=9),
    )
    right = _panel(
        PANEL_RIGHT,
        geometry=LayoutGeometry(x_px=100, y_px=0, width_px=100, height_px=100, z_index=1),
    )
    page = _page(
        panels=(left, right),
        order=(PANEL_RIGHT, PANEL_LEFT),
        canvas=Canvas(width_px=200, height_px=100),
    )

    assert [panel.id for panel in page.panels_in_reading_order()] == [PANEL_RIGHT, PANEL_LEFT]
    assert [panel.id for panel in page.panels] == [PANEL_LEFT, PANEL_RIGHT]


def test_author_may_override_visual_order_deliberately() -> None:
    page = _page(
        panels=(_panel(PANEL_LEFT), _panel(PANEL_RIGHT)),
        order=(PANEL_LEFT, PANEL_RIGHT),
    )

    assert [panel.id for panel in page.panels_in_reading_order()] == [PANEL_LEFT, PANEL_RIGHT]


def test_partial_placement_requires_a_canvas_and_stays_in_bounds() -> None:
    placed = _panel(
        PANEL_LEFT,
        geometry=LayoutGeometry(x_px=10, y_px=20, width_px=50, height_px=50, z_index=0),
    )
    second = _panel(PANEL_RIGHT)

    assert _page(panels=(placed, second), canvas=Canvas(width_px=100, height_px=100))

    with pytest.raises(ValidationError):
        _page(panels=(placed, second))

    out_of_bounds = _panel(
        PANEL_LEFT,
        geometry=LayoutGeometry(x_px=80, y_px=0, width_px=30, height_px=10, z_index=0),
    )
    with pytest.raises(ValidationError):
        _page(panels=(out_of_bounds,), canvas=Canvas(width_px=100, height_px=100))

    duplicate_z = (
        _panel(
            PANEL_LEFT,
            geometry=LayoutGeometry(x_px=0, y_px=0, width_px=10, height_px=10, z_index=3),
        ),
        _panel(
            PANEL_RIGHT,
            geometry=LayoutGeometry(x_px=10, y_px=0, width_px=10, height_px=10, z_index=3),
        ),
    )
    with pytest.raises(ValidationError):
        _page(panels=duplicate_z, canvas=Canvas(width_px=100, height_px=100))


def test_literal_geometry_types_are_strict() -> None:
    for bad_value in ["1", 1.5, True]:
        with pytest.raises(ValidationError):
            LayoutGeometry(x_px=bad_value, y_px=0, width_px=1, height_px=1, z_index=0)

    for bad_value in [0, -1]:
        with pytest.raises(ValidationError):
            LayoutGeometry(x_px=0, y_px=0, width_px=bad_value, height_px=1, z_index=0)

    for bad_version in [True, 1.0, 1, "2", None]:
        with pytest.raises(ValidationError):
            Project.model_validate(
                {"schema_version": bad_version, "id": PROJECT_ID, "title": "P", "source": {}}
            )


def test_reading_order_must_be_an_exact_permutation() -> None:
    foreign = UUID("50000000-0000-4000-8000-000000000099")

    with pytest.raises(ValidationError):
        _page(PANEL_LEFT, order=(PANEL_LEFT, PANEL_LEFT))
    with pytest.raises(ValidationError):
        _page(PANEL_LEFT, PANEL_RIGHT, order=(PANEL_LEFT,))
    with pytest.raises(ValidationError):
        _page(PANEL_LEFT, order=(foreign,))
    with pytest.raises(ValidationError):
        ReadingOrder(direction="ltr", panel_ids=())


def test_every_creative_entity_requires_provenance() -> None:
    with pytest.raises(ValidationError):
        Panel(id=PANEL_LEFT, intent="No provenance")
