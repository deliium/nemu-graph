"""Versioned v2 narrative, camera, and layout schema (IO-free)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import field_validator, model_validator

from nemu_graph.domain.values import (
    CreativeProvenance,
    DomainModel,
    NonBlankText,
    NonNegativeInt,
    PositiveInt,
)

DialogueKind = Literal["speech", "narration", "unspecified"]
CameraFraming = Literal[
    "establishing",
    "wide",
    "medium",
    "close",
    "detail",
    "unspecified",
]


class Canvas(DomainModel):
    """Positive integer page canvas dimensions."""

    width_px: PositiveInt
    height_px: PositiveInt


class LayoutGeometry(DomainModel):
    """Top-left integer placement and back-to-front layer order."""

    x_px: NonNegativeInt
    y_px: NonNegativeInt
    width_px: PositiveInt
    height_px: PositiveInt
    z_index: NonNegativeInt


class ReadingOrder(DomainModel):
    """Explicit panel sequence; coordinates are never flipped for RTL."""

    direction: Literal["rtl"]
    panel_ids: tuple[UUID, ...]


class CameraDirection(DomainModel):
    """Descriptive camera intent, separate from prompts and geometry."""

    framing: CameraFraming
    angle: NonBlankText | None = None
    movement: NonBlankText | None = None


class SFX(DomainModel):
    """One sound-effect line with stable identity."""

    id: UUID
    source: CreativeProvenance
    text: NonBlankText
    meaning: NonBlankText | None = None


class Dialogue(DomainModel):
    """One verbatim dialogue or narration line."""

    id: UUID
    source: CreativeProvenance
    text: str
    kind: DialogueKind = "unspecified"
    speaker_id: UUID | None = None

    @model_validator(mode="after")
    def _speaker_matches_kind(self) -> Dialogue:
        if self.kind == "narration" and self.speaker_id is not None:
            raise ValueError("speaker_id: narration")
        return self


class CharacterPlacement(DomainModel):
    """A character's descriptive position in scene space, not page pixels."""

    character_id: UUID
    appearance_variant_id: UUID | None = None
    position: NonBlankText
    facing: NonBlankText | None = None


class SpatialState(DomainModel):
    """Scene-space staging shared by a narrative beat."""

    location_id: UUID | None = None
    placements: tuple[CharacterPlacement, ...] = ()

    @model_validator(mode="after")
    def _placements_are_unique(self) -> SpatialState:
        character_ids: set[UUID] = set()
        for placement in self.placements:
            if placement.character_id in character_ids:
                raise ValueError("placements: duplicate_character")
            character_ids.add(placement.character_id)
        return self


class NarrativeBeat(DomainModel):
    """One narrative unit that panels may illustrate."""

    id: UUID
    source: CreativeProvenance
    intent: NonBlankText
    spatial_state: SpatialState | None = None


class Panel(DomainModel):
    """Narrative intent, camera direction, layout, and words for one panel."""

    id: UUID
    source: CreativeProvenance
    intent: NonBlankText
    beat_id: UUID | None = None
    camera: CameraDirection | None = None
    geometry: LayoutGeometry | None = None
    dialogue: tuple[Dialogue, ...] = ()
    sfx: tuple[SFX, ...] = ()


class Page(DomainModel):
    """One page whose panel sequence is explicit and independent of layout."""

    id: UUID
    source: CreativeProvenance
    panels: tuple[Panel, ...] = ()
    reading_order: ReadingOrder
    canvas: Canvas | None = None

    @model_validator(mode="after")
    def _layout_is_consistent(self) -> Page:
        panel_ids = [panel.id for panel in self.panels]
        if len(set(panel_ids)) != len(panel_ids):
            raise ValueError("panels: duplicate_id")

        ordered = list(self.reading_order.panel_ids)
        if len(ordered) != len(panel_ids) or set(ordered) != set(panel_ids):
            raise ValueError("reading_order: not_permutation")

        placed = [panel for panel in self.panels if panel.geometry is not None]
        if placed and self.canvas is None:
            raise ValueError("canvas: required_for_geometry")
        if self.canvas is None:
            return self

        z_indexes: set[int] = set()
        for panel in placed:
            geometry = panel.geometry
            assert geometry is not None
            if geometry.x_px + geometry.width_px > self.canvas.width_px:
                raise ValueError("geometry: x_bounds")
            if geometry.y_px + geometry.height_px > self.canvas.height_px:
                raise ValueError("geometry: y_bounds")
            if geometry.z_index in z_indexes:
                raise ValueError("geometry: duplicate_z_index")
            z_indexes.add(geometry.z_index)
        return self

    def panels_in_reading_order(self) -> tuple[Panel, ...]:
        """Return panels following the explicit reading order."""

        by_id = {panel.id: panel for panel in self.panels}
        return tuple(by_id[panel_id] for panel_id in self.reading_order.panel_ids)


class Scene(DomainModel):
    """A scene grouping narrative beats and an optional location reference."""

    id: UUID
    source: CreativeProvenance
    intent: NonBlankText
    beats: tuple[NarrativeBeat, ...] = ()
    location_id: UUID | None = None


class Chapter(DomainModel):
    """A chapter owning its scenes, beats, pages, and panels."""

    id: UUID
    source: CreativeProvenance
    title: NonBlankText
    scenes: tuple[Scene, ...] = ()
    pages: tuple[Page, ...] = ()

    @model_validator(mode="after")
    def _beat_references_resolve(self) -> Chapter:
        beat_ids = {beat.id for scene in self.scenes for beat in scene.beats}
        for page in self.pages:
            for panel in page.panels:
                if panel.beat_id is not None and panel.beat_id not in beat_ids:
                    raise ValueError("panel.beat_id: unresolved")
        return self


class Project(DomainModel):
    """Canonical v2 narrative and layout document for one project revision."""

    schema_version: Literal[2]
    id: UUID
    source: CreativeProvenance
    title: NonBlankText
    locale: Literal["ja-JP"] = "ja-JP"
    chapters: tuple[Chapter, ...] = ()

    @field_validator("schema_version", mode="before")
    @classmethod
    def _version_is_exact_integer(cls, value: object) -> object:
        if type(value) is not int or value != 2:
            raise ValueError("schema_version: unsupported")
        return value

    @model_validator(mode="after")
    def _identities_are_unique(self) -> Project:
        chapter_ids: set[UUID] = set()
        scene_ids: set[UUID] = set()
        beat_ids: set[UUID] = set()
        page_ids: set[UUID] = set()
        panel_ids: set[UUID] = set()
        dialogue_ids: set[UUID] = set()
        sfx_ids: set[UUID] = set()

        for chapter in self.chapters:
            _add_unique(chapter_ids, chapter.id, "chapters")
            for scene in chapter.scenes:
                _add_unique(scene_ids, scene.id, "scenes")
                for beat in scene.beats:
                    _add_unique(beat_ids, beat.id, "beats")
            for page in chapter.pages:
                _add_unique(page_ids, page.id, "pages")
                for panel in page.panels:
                    _add_unique(panel_ids, panel.id, "panels")
                    for dialogue in panel.dialogue:
                        _add_unique(dialogue_ids, dialogue.id, "dialogue")
                    for sfx in panel.sfx:
                        _add_unique(sfx_ids, sfx.id, "sfx")
        return self


def _add_unique(seen: set[UUID], value: UUID, kind: str) -> None:
    if value in seen:
        raise ValueError(f"{kind}: duplicate_id")
    seen.add(value)


__all__ = [
    "CameraDirection",
    "Canvas",
    "Chapter",
    "CharacterPlacement",
    "Dialogue",
    "DialogueKind",
    "LayoutGeometry",
    "NarrativeBeat",
    "Page",
    "Panel",
    "Project",
    "ReadingOrder",
    "SFX",
    "Scene",
    "SpatialState",
]
