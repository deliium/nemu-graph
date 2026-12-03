"""Pure structural-to-creative projection for the v1-14 editor handoff."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID, uuid5

from nemu_graph.domain.editor_bindings import (
    ChapterBindingV1,
    PageBindingV1,
    PanelBindingV1,
)
from nemu_graph.domain.panel_direction import PageDirectionV1, PanelDirectionV1
from nemu_graph.domain.project import (
    SFX,
    CameraDirection,
    Canvas,
    Chapter,
    Dialogue,
    LayoutGeometry,
    NarrativeBeat,
    Page,
    Panel,
    ReadingOrder,
    Scene,
)
from nemu_graph.domain.story_plan import StoryPlan
from nemu_graph.domain.structural_nemu import StructuralPageLayoutV1
from nemu_graph.domain.values import SourceProvenance

_FRAMING = {
    "establishing": "establishing",
    "wide": "wide",
    "medium": "medium",
    "close": "close",
    "extreme_close": "close",
    "detail": "detail",
}


@dataclass(frozen=True, slots=True)
class ProjectionResult:
    chapter: Chapter
    binding: ChapterBindingV1


def _id(chapter_id: UUID, story_plan_id: str, kind: str, source_id: str) -> UUID:
    return uuid5(
        chapter_id,
        f"nemu:projection:v1:{story_plan_id}:{kind}:{source_id}",
    )


def _scene_label(index: int, label: str | None) -> str:
    return label if label else f"Scene {index}"


def _beat_intent(index: int) -> str:
    return f"Beat {index}"


def _camera(panel: PanelDirectionV1) -> CameraDirection:
    return CameraDirection(
        framing=_FRAMING.get(panel.shot_scale, "unspecified"),  # type: ignore[arg-type]
        angle=panel.camera_angle,
        movement=None,
    )


def project_chapter(
    *,
    chapter_id: UUID,
    chapter_title: str,
    structural_manifest_id: str,
    story_plan_id: str,
    plan: StoryPlan,
    layouts: Sequence[StructuralPageLayoutV1],
    direction_pages: Mapping[int, PageDirectionV1],
    canvas_width: int,
    canvas_height: int,
    export_id: str,
    export_page_ids: set[UUID],
) -> ProjectionResult:
    """Build the empty chapter projection and its identity bindings."""

    beat_ids = {
        beat.beat_id: _id(chapter_id, story_plan_id, "beat", beat.beat_id) for beat in plan.beats
    }
    scenes: list[Scene] = []
    for index, scene in enumerate(plan.scenes, start=1):
        scene_beats = [
            NarrativeBeat(
                id=beat_ids[beat.beat_id],
                source=SourceProvenance(kind="authored"),
                intent=_beat_intent(beat_index),
            )
            for beat_index, beat in enumerate(plan.beats, start=1)
            if scene.event_start <= beat.event_ids[0] <= scene.event_end
        ]
        scenes.append(
            Scene(
                id=_id(chapter_id, story_plan_id, "scene", scene.scene_id),
                source=SourceProvenance(kind="authored"),
                intent=_scene_label(index, scene.label),
                beats=tuple(scene_beats),
            )
        )

    pages: list[Page] = []
    binding_pages: list[PageBindingV1] = []
    for layout in sorted(layouts, key=lambda item: item.page_number):
        direction = direction_pages.get(layout.page_number)
        if direction is None:
            raise ValueError("projection direction page is missing")
        direction_by_id = {panel.id: panel for panel in direction.panels}
        segments = {segment.alias: segment for segment in direction.segments}
        layout_by_id = {panel.panel_id: panel for panel in layout.panels}
        panels: list[Panel] = []
        for ordinal, panel_id in enumerate(layout.reading_order, start=1):
            layout_panel = layout_by_id[panel_id]
            directed = direction_by_id.get(panel_id)
            if directed is None:
                raise ValueError("projection direction panel is missing")
            beat_id = None
            if directed.segment is not None and directed.segment in segments:
                source_beat = segments[directed.segment].beat_id
                beat_id = beat_ids.get(source_beat)
            if beat_id is None:
                source_beat = directed.beat_ids[0]
                beat_id = beat_ids.get(source_beat)
            dialogue = tuple(
                Dialogue(
                    id=text.text_id,
                    source=SourceProvenance(kind="authored"),
                    text=text.text,
                    kind=("speech" if text.kind == "dialogue" else "narration"),
                )
                for text in layout_panel.texts
                if text.kind in {"dialogue", "caption"}
            )
            sfx = tuple(
                SFX(
                    id=text.text_id,
                    source=SourceProvenance(kind="authored"),
                    text=text.text,
                )
                for text in layout_panel.texts
                if text.kind == "sfx"
            )
            panels.append(
                Panel(
                    id=panel_id,
                    source=SourceProvenance(kind="authored"),
                    intent=directed.action_focus,
                    beat_id=beat_id,
                    camera=_camera(directed),
                    geometry=LayoutGeometry(
                        x_px=layout_panel.rect.x,
                        y_px=layout_panel.rect.y,
                        width_px=layout_panel.rect.width,
                        height_px=layout_panel.rect.height,
                        z_index=ordinal - 1,
                    ),
                    dialogue=dialogue,
                    sfx=sfx,
                )
            )
        pages.append(
            Page(
                id=layout.page_id,
                source=SourceProvenance(kind="authored"),
                panels=tuple(panels),
                reading_order=ReadingOrder(
                    direction="rtl",
                    panel_ids=layout.reading_order,
                ),
                canvas=Canvas(width_px=canvas_width, height_px=canvas_height),
            )
        )
        binding_pages.append(
            PageBindingV1(
                creative_page_id=layout.page_id,
                structural_page_id=layout.page_id,
                initial_export_id=export_id if layout.page_id in export_page_ids else None,
                panels=tuple(
                    PanelBindingV1(
                        creative_panel_id=panel_id,
                        structural_panel_id=panel_id,
                    )
                    for panel_id in layout.reading_order
                ),
            )
        )

    chapter = Chapter(
        id=chapter_id,
        source=SourceProvenance(kind="authored"),
        title=chapter_title,
        scenes=tuple(scenes),
        pages=tuple(pages),
    )
    return ProjectionResult(
        chapter=chapter,
        binding=ChapterBindingV1(
            chapter_id=chapter_id,
            structural_manifest_id=structural_manifest_id,
            pages=tuple(binding_pages),
        ),
    )


__all__ = ["ProjectionResult", "project_chapter"]
