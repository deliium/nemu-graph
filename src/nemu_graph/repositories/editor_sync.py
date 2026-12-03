"""Pure preparation of artist-owned editor-map transitions for the local API."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid5

from nemu_graph.domain.assets import AssetManifest
from nemu_graph.domain.editor_map import (
    EditorMap,
    LayerBinding,
    PageEditorMapping,
    WorkingDocument,
    validate_editor_transition,
)
from nemu_graph.domain.project import Project
from nemu_graph.domain.revision_bundle import ProjectRevision
from nemu_graph.errors import InvalidDataError, NotFoundError
from nemu_graph.repositories.workspace import Workspace, owned_path

_SYNC_NAMESPACE = UUID("d8e1b0f4-2c2e-4e0c-9b1a-0e6b0b8b6f10")


def artist_sync_revision_id(command_id: UUID) -> UUID:
    """Return the deterministic artist revision for one command UUID."""

    return uuid5(_SYNC_NAMESPACE, f"artist-sync:{command_id}")


@dataclass(frozen=True, slots=True)
class PreparedSync:
    revision_id: UUID
    project: Project
    assets: AssetManifest
    editor_map: EditorMap
    page_id: UUID


def _require_regular_artist_file(workspace: Workspace, path: str) -> None:
    try:
        resolved = owned_path(workspace.root, path)
    except InvalidDataError:
        raise InvalidDataError("working document path is invalid") from None
    try:
        metadata = os.lstat(resolved)
    except FileNotFoundError:
        raise NotFoundError("working document was not found") from None
    except OSError:
        raise InvalidDataError("working document could not be inspected") from None
    if not stat.S_ISREG(metadata.st_mode):
        raise InvalidDataError("working document must be a regular file")
    if resolved.is_symlink():
        raise InvalidDataError("working document must not be a symlink")


def prepare_artist_sync(
    workspace: Workspace,
    revision: ProjectRevision,
    *,
    command_id: UUID,
    page_id: UUID,
    expected_previous_save_id: UUID | None,
    artist_save_id: UUID,
    path: str,
    layers: tuple[LayerBinding, ...],
) -> PreparedSync:
    """Build the next editor map and revision metadata without publishing it."""

    try:
        parsed_layers = tuple(
            LayerBinding.model_validate(item.model_dump(mode="python")) for item in layers
        )
    except (AttributeError, ValueError):
        raise InvalidDataError("working document bindings are invalid") from None
    _require_regular_artist_file(workspace, path)
    revision_id = artist_sync_revision_id(command_id)
    current_page = next(
        (item for item in revision.editor_map.pages if item.page_id == page_id), None
    )
    previous_save = (
        None
        if current_page is None or current_page.working is None
        else current_page.working.artist_revision_id
    )
    if previous_save != expected_previous_save_id:
        raise InvalidDataError("artist save does not match the current working document")
    if artist_save_id == previous_save:
        raise InvalidDataError("artist save identifier must advance")
    try:
        working = WorkingDocument(
            path=path,
            artist_revision_id=artist_save_id,
            layers=parsed_layers,
        )
    except ValueError:
        raise InvalidDataError("working document metadata is invalid") from None
    updated = PageEditorMapping(
        page_id=page_id,
        ora=None if current_page is None else current_page.ora,
        working=working,
    )
    pages = [item for item in revision.editor_map.pages if item.page_id != page_id]
    pages.append(updated)
    editor_map = EditorMap(
        schema_version=1,
        project_id=revision.project.id,
        revision_id=revision_id,
        pages=tuple(sorted(pages, key=lambda item: str(item.page_id))),
    )
    assets = revision.assets.model_copy(update={"revision_id": revision_id})
    try:
        validate_editor_transition(
            revision.project, assets, revision.editor_map, editor_map, "artist"
        )
    except ValueError:
        raise InvalidDataError("artist editor-map transition is not allowed") from None
    return PreparedSync(
        revision_id=revision_id,
        project=revision.project,
        assets=assets,
        editor_map=editor_map,
        page_id=page_id,
    )


def artist_working_path(workspace: Workspace, path: str) -> Path:
    return owned_path(workspace.root, path)


__all__ = [
    "PreparedSync",
    "artist_sync_revision_id",
    "artist_working_path",
    "prepare_artist_sync",
]
