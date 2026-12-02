"""Operator-authored structural-to-creative bindings for the local editor API.

The document is deliberately separate from ``editor-map.json`` and
``storyboard.json``. It never grants authority to approve or replace artwork;
it only records which structural page/panel corresponds to which creative
page/panel for one exact creative revision.
"""

from __future__ import annotations

import hashlib
from typing import Literal
from uuid import UUID

from pydantic import field_validator, model_validator

from nemu_graph.domain.values import (
    DomainModel,
    NonBlankText,
    NonNegativeInt,
    PositiveInt,
    Sha256,
)


class PanelBindingV1(DomainModel):
    creative_panel_id: UUID
    structural_panel_id: UUID


class PageBindingV1(DomainModel):
    creative_page_id: UUID
    structural_page_id: UUID
    initial_export_id: Sha256 | None = None
    panels: tuple[PanelBindingV1, ...] = ()

    @model_validator(mode="after")
    def _panels_are_unique(self) -> PageBindingV1:
        creative = [panel.creative_panel_id for panel in self.panels]
        structural = [panel.structural_panel_id for panel in self.panels]
        if len(set(creative)) != len(creative) or len(set(structural)) != len(structural):
            raise ValueError("panels: duplicate")
        return self


class ChapterBindingV1(DomainModel):
    chapter_id: UUID
    structural_manifest_id: Sha256
    pages: tuple[PageBindingV1, ...] = ()

    @model_validator(mode="after")
    def _pages_are_unique(self) -> ChapterBindingV1:
        creative = [page.creative_page_id for page in self.pages]
        structural = [page.structural_page_id for page in self.pages]
        if len(set(creative)) != len(creative) or len(set(structural)) != len(structural):
            raise ValueError("pages: duplicate")
        return self


class RenderPresetV1(DomainModel):
    id: NonBlankText
    recipe_id: NonBlankText
    model: NonBlankText
    model_version: NonBlankText
    width: PositiveInt
    height: PositiveInt
    seed: NonNegativeInt = 0


class ExportPresetV1(DomainModel):
    id: NonBlankText
    inputs_path: NonBlankText


class ConceptPresetV1(DomainModel):
    id: NonBlankText
    concept_input_path: NonBlankText
    story_plan_id: Sha256
    planner: Literal["structured", "fixture"]
    fixture_replies_path: NonBlankText | None = None
    retry_budget: NonNegativeInt = 1

    @model_validator(mode="after")
    def _fixture_replies_match_planner(self) -> ConceptPresetV1:
        if self.planner == "fixture" and self.fixture_replies_path is None:
            raise ValueError("fixture_replies_path: fixture_required")
        if self.planner == "structured" and self.fixture_replies_path is not None:
            raise ValueError("fixture_replies_path: structured_forbidden")
        return self


class EditorBindingsV1(DomainModel):
    schema_version: Literal[1] = 1
    project_id: UUID
    creative_revision_id: UUID
    chapters: tuple[ChapterBindingV1, ...] = ()
    render_preset: RenderPresetV1 | None = None
    export_preset: ExportPresetV1 | None = None
    concept_preset: ConceptPresetV1 | None = None

    @field_validator("schema_version", mode="before")
    @classmethod
    def _version_is_exact_integer(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("schema_version: unsupported")
        return value

    @model_validator(mode="after")
    def _chapters_are_unique(self) -> EditorBindingsV1:
        chapter_ids = [chapter.chapter_id for chapter in self.chapters]
        manifest_ids = [chapter.structural_manifest_id for chapter in self.chapters]
        if len(set(chapter_ids)) != len(chapter_ids):
            raise ValueError("chapters: duplicate")
        if len(set(manifest_ids)) != len(manifest_ids):
            raise ValueError("chapters: duplicate_manifest")
        return self


def canonical_bindings_bytes(bindings: EditorBindingsV1) -> bytes:
    import json

    text = json.dumps(
        bindings.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return (text + "\n").encode("utf-8")


def bindings_digest(bindings: EditorBindingsV1) -> str:
    return hashlib.sha256(canonical_bindings_bytes(bindings)).hexdigest()


__all__ = [
    "ChapterBindingV1",
    "ConceptPresetV1",
    "EditorBindingsV1",
    "ExportPresetV1",
    "PageBindingV1",
    "PanelBindingV1",
    "RenderPresetV1",
    "bindings_digest",
    "canonical_bindings_bytes",
]
