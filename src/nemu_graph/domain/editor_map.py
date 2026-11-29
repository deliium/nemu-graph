"""Explicit ORA/Krita document associations and artist ownership transitions."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Literal
from uuid import UUID

from pydantic import field_validator, model_validator

from nemu_graph.domain.assets import AssetManifest, PageArtifact
from nemu_graph.domain.project import Project
from nemu_graph.domain.values import (
    DomainModel,
    RevisionOrigin,
    VersionRef,
    WorkspacePath,
)

LayerTarget = Literal["layer", "group"]
LayerOwner = Literal["generated", "artist"]


class LayerBinding(DomainModel):
    panel_id: UUID
    tag_id: UUID
    target_kind: LayerTarget
    owner: LayerOwner
    parent_tag_id: UUID | None = None


class OraLink(DomainModel):
    page_artifact: VersionRef
    layers: tuple[LayerBinding, ...] = ()


class WorkingDocument(DomainModel):
    path: WorkspacePath
    artist_revision_id: UUID
    layers: tuple[LayerBinding, ...] = ()

    @field_validator("path")
    @classmethod
    def _path_is_krita_document(cls, value: str) -> str:
        pure = PurePosixPath(value)
        if pure.suffix != ".kra" or len(pure.parts) < 2 or pure.parts[0] != "krita":
            raise ValueError("path: working_document")
        return value


class PageEditorMapping(DomainModel):
    page_id: UUID
    ora: OraLink | None = None
    working: WorkingDocument | None = None

    @model_validator(mode="after")
    def _has_a_document(self) -> PageEditorMapping:
        if self.ora is None and self.working is None:
            raise ValueError("page: no_document")
        if self.ora is not None:
            _validate_layers(self.ora.layers, ora=True)
        if self.working is not None:
            _validate_layers(self.working.layers, ora=False)
        return self


class EditorMap(DomainModel):
    schema_version: Literal[1]
    project_id: UUID
    revision_id: UUID
    pages: tuple[PageEditorMapping, ...] = ()

    @field_validator("schema_version", mode="before")
    @classmethod
    def _version_is_exact_integer(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("schema_version: unsupported")
        return value

    @model_validator(mode="after")
    def _pages_are_unique(self) -> EditorMap:
        ids = [page.page_id for page in self.pages]
        if len(set(ids)) != len(ids):
            raise ValueError("pages: duplicate_page")
        return self


def _validate_layers(layers: tuple[LayerBinding, ...], *, ora: bool) -> None:
    by_tag: dict[UUID, LayerBinding] = {}
    for binding in layers:
        if binding.tag_id in by_tag:
            raise ValueError("layers: duplicate_tag")
        if ora and binding.owner != "generated":
            raise ValueError("layers: ora_artist")
        by_tag[binding.tag_id] = binding

    for binding in layers:
        if binding.parent_tag_id is None:
            continue
        parent = by_tag.get(binding.parent_tag_id)
        if parent is None:
            raise ValueError("layers: parent_missing")
        if parent.target_kind != "group":
            raise ValueError("layers: parent_not_group")
        if parent.panel_id != binding.panel_id:
            raise ValueError("layers: parent_panel")
        if parent.owner != binding.owner:
            raise ValueError("layers: mixed_ownership")

    for binding in layers:
        seen: set[UUID] = set()
        current: LayerBinding | None = binding
        while current is not None and current.parent_tag_id is not None:
            if current.tag_id in seen:
                raise ValueError("layers: cycle")
            seen.add(current.tag_id)
            current = by_tag.get(current.parent_tag_id)
            if current is None:
                raise ValueError("layers: parent_missing")


def _page_artifact_index(assets: AssetManifest) -> dict[tuple[UUID, int], PageArtifact]:
    return {(page.id, page.version): page for page in assets.pages}


def validate_editor_map(project: Project, assets: AssetManifest, mapping: EditorMap) -> None:
    """Resolve page, panel, ORA, and working-file associations."""

    if mapping.project_id != project.id:
        raise ValueError("editor map project id does not match")
    if assets.project_id != project.id:
        raise ValueError("asset manifest project id does not match")

    page_artifacts = _page_artifact_index(assets)
    panels_by_page: dict[UUID, set[UUID]] = {
        page.id: {panel.id for panel in page.panels}
        for chapter in project.chapters
        for page in chapter.pages
    }
    project_pages = set(panels_by_page)

    used_ora: set[tuple[UUID, int]] = set()
    used_working: set[str] = set()

    for page_mapping in mapping.pages:
        if page_mapping.page_id not in project_pages:
            raise ValueError("editor page: unresolved")
        panel_ids = panels_by_page[page_mapping.page_id]

        if page_mapping.ora is not None:
            for binding in page_mapping.ora.layers:
                if binding.panel_id not in panel_ids:
                    raise ValueError("ora binding: wrong_page")
        if page_mapping.working is not None:
            for binding in page_mapping.working.layers:
                if binding.panel_id not in panel_ids:
                    raise ValueError("working binding: wrong_page")

        if page_mapping.ora is not None:
            key = (
                page_mapping.ora.page_artifact.id,
                page_mapping.ora.page_artifact.version,
            )
            page_artifact = page_artifacts.get(key)
            if page_artifact is None:
                raise ValueError("ora.page_artifact: unresolved")
            if page_artifact.page_id != page_mapping.page_id:
                raise ValueError("ora.page_artifact: wrong_page")
            artifact = page_artifact.artifact
            pure = PurePosixPath(artifact.path)
            if artifact.kind != "layered":
                raise ValueError("ora.page_artifact: kind")
            if pure.parent.as_posix() != "pages/layered" or pure.suffix != ".ora":
                raise ValueError("ora.page_artifact: path")
            if key in used_ora:
                raise ValueError("ora.page_artifact: shared")
            used_ora.add(key)

        if page_mapping.working is not None:
            working = page_mapping.working
            pure = PurePosixPath(working.path)
            if pure.suffix != ".kra" or len(pure.parts) < 2 or pure.parts[0] != "krita":
                raise ValueError("working.path: invalid")
            folded = working.path.casefold()
            if folded in used_working:
                raise ValueError("working.path: duplicate")
            used_working.add(folded)


def validate_editor_transition(
    project: Project,
    assets: AssetManifest,
    before: EditorMap | None,
    after: EditorMap,
    origin: RevisionOrigin,
) -> None:
    """Fail closed when a transition would weaken manual artwork ownership."""

    validate_editor_map(project, assets, after)
    if before is None:
        if origin == "generated" and any(page.working is not None for page in after.pages):
            raise ValueError("generated: working_introduced")
        return

    before_pages = {page.page_id: page for page in before.pages}
    after_pages = {page.page_id: page for page in after.pages}

    for page_id, previous in before_pages.items():
        current = after_pages.get(page_id)
        if current is None:
            raise ValueError("editor page: dropped")
        if origin == "generated":
            if current.working != previous.working:
                raise ValueError("generated: working_changed")
        else:
            _validate_artist_working(previous, current)

    if origin == "generated":
        for page_id, current in after_pages.items():
            if page_id not in before_pages and current.working is not None:
                raise ValueError("generated: working_introduced")


def _validate_artist_working(
    previous: PageEditorMapping,
    current: PageEditorMapping,
) -> None:
    before = previous.working
    if before is None:
        return
    after = current.working
    if after is None:
        raise ValueError("working: detached")

    changed = before.path != after.path or before.layers != after.layers
    if changed and before.artist_revision_id == after.artist_revision_id:
        raise ValueError("working: stale_artist_revision")

    after_by_tag = {binding.tag_id: binding for binding in after.layers}
    for binding in before.layers:
        if binding.owner != "artist":
            continue
        retained = after_by_tag.get(binding.tag_id)
        if retained is None:
            raise ValueError("working: protected_binding_missing")
        if (
            retained.panel_id != binding.panel_id
            or retained.owner != "artist"
            or retained.target_kind != binding.target_kind
            or retained.parent_tag_id != binding.parent_tag_id
        ):
            raise ValueError("working: protected_binding_changed")
