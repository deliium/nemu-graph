"""v1-14 editor projection and binding publication."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid5

from nemu_graph.domain.editor_bindings import (
    ConceptPresetV1,
    EditorBindingsV1,
    ExportPresetV1,
    RenderPresetV1,
    canonical_bindings_bytes,
)
from nemu_graph.domain.project import Chapter, Project
from nemu_graph.domain.project_codec import decode_json_object
from nemu_graph.errors import (
    InvalidDataError,
    NotFoundError,
    StorageError,
    WorkflowConflictError,
)
from nemu_graph.repositories.editor_bindings import EditorBindingsRepository
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.mvp_inputs import publish_owned_exclusive, read_owned_json
from nemu_graph.repositories.page_exports import PageExportRepository
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.services.editor_projection import project_chapter

_LOGGER = logging.getLogger("nemu_graph.transport.mvp_editor")

_PROJECTION_NAMESPACE = "nemu:editor:v1:"
_MAX_ANCESTRY_HOPS = 64


@dataclass(frozen=True, slots=True)
class EditorPrepareOptions:
    expected_head: UUID
    structural_manifest_id: str
    export_id: str
    bindings_out: str
    presets_path: str | None = None


@dataclass(frozen=True, slots=True)
class EditorPrepareResult:
    creative_revision_id: UUID
    bindings_path: str
    structural_manifest_id: str
    export_id: str

    def to_dict(self) -> dict[str, str]:
        return {
            "creative_revision_id": str(self.creative_revision_id),
            "bindings_path": self.bindings_path,
            "structural_manifest_id": self.structural_manifest_id,
            "export_id": self.export_id,
        }


def _ancestor_or_same(store: SQLiteProjectStore, ancestor: UUID, descendant: UUID) -> bool:
    current: UUID | None = descendant
    seen: set[UUID] = set()
    for _ in range(_MAX_ANCESTRY_HOPS):
        if current == ancestor:
            return True
        if current is None or current in seen:
            return False
        seen.add(current)
        try:
            revision = store.load_project_revision(current)
        except (NotFoundError, StorageError):
            return False
        current = revision.manifest.parent_revision_id
    return False


def _read_presets(
    workspace: Workspace, path: str | None
) -> tuple[RenderPresetV1 | None, ExportPresetV1 | None, ConceptPresetV1 | None]:
    if path is None:
        return None, None, None
    _, raw = read_owned_json(workspace, path)
    try:
        payload = decode_json_object(raw)
    except ValueError:
        raise InvalidDataError("editor presets are invalid") from None
    if not isinstance(payload, dict):
        raise InvalidDataError("editor presets are invalid")
    allowed = {"render_preset", "export_preset", "concept_preset"}
    if set(payload) - allowed:
        raise InvalidDataError("editor presets contain unknown fields")
    try:
        render = (
            None
            if payload.get("render_preset") is None
            else RenderPresetV1.model_validate(payload["render_preset"])
        )
        export = (
            None
            if payload.get("export_preset") is None
            else ExportPresetV1.model_validate(payload["export_preset"])
        )
        concept = (
            None
            if payload.get("concept_preset") is None
            else ConceptPresetV1.model_validate(payload["concept_preset"])
        )
    except (TypeError, ValueError):
        raise InvalidDataError("editor presets are invalid") from None
    return render, export, concept


def _publish_bindings(workspace: Workspace, relative: str, data: bytes) -> None:
    publish_owned_exclusive(workspace, relative, data)


def prepare_editor(
    project_root: Path,
    options: EditorPrepareOptions,
) -> EditorPrepareResult:
    """Project a newly planned chapter and publish exact identity bindings."""

    workspace = Workspace(project_root)
    descriptor = workspace.descriptor()
    artifacts = FilesystemArtifactStore(workspace)
    store = SQLiteProjectStore.open(workspace, artifacts)
    structural_store = StructuralExportRepository(workspace)
    manifest = structural_store.read_manifest(options.structural_manifest_id)
    if manifest.project_id != descriptor.project_id:
        raise InvalidDataError("structural manifest belongs to another project")

    exports = PageExportRepository(workspace)
    export_manifest, _export_bytes = exports.read_verified(options.export_id)
    export_pages = {page.page_id for page in export_manifest.pages}
    if export_manifest.structural_manifest_id != options.structural_manifest_id:
        raise InvalidDataError("initial export does not inherit the structural manifest")
    if export_pages != {page.page_id for page in manifest.pages}:
        raise InvalidDataError("initial export does not cover every structural page")

    parent = store.load_project_revision(options.expected_head)
    if parent.project.id != descriptor.project_id:
        raise InvalidDataError("expected head belongs to another project")
    if not _ancestor_or_same(store, manifest.base_revision_id, options.expected_head):
        raise InvalidDataError("structural base is not an ancestor of the expected head")
    chapter = next(
        (item for item in parent.project.chapters if item.id == manifest.chapter_id),
        None,
    )
    if chapter is None:
        raise InvalidDataError("structural chapter is not in the expected head")

    from nemu_graph.transport.workflow_runtime import read_direction, read_story_plan

    story = read_story_plan(workspace.root, plan_id=manifest.story_plan_id)
    direction_manifest = read_direction(workspace.root, direction_id=manifest.direction_id).manifest
    visual_revision_id = direction_manifest.visual_revision_id
    if visual_revision_id != options.expected_head:
        if not _ancestor_or_same(store, visual_revision_id, options.expected_head):
            raise InvalidDataError("editor projection visual revision is not an approved ancestor")
        visual_revision = store.load_project_revision(visual_revision_id)
        visual_chapter = next(
            (item for item in visual_revision.project.chapters if item.id == chapter.id),
            None,
        )
        if visual_chapter is None or visual_chapter != chapter:
            raise WorkflowConflictError(
                "editor projection visual revision describes another creative chapter"
            )
    layouts = tuple(
        structural_store.read_page_layout(options.structural_manifest_id, page.page_number)
        for page in manifest.pages
    )
    direction_pages = {
        page.page_number: read_direction(
            workspace.root,
            direction_id=manifest.direction_id,
            page=page.page_number,
        ).page
        for page in manifest.pages
    }
    for page_number, page in direction_pages.items():
        if page is None:
            raise StorageError("direction page is missing")
        del page_number, page

    projection = project_chapter(
        chapter_id=manifest.chapter_id,
        chapter_title=chapter.title,
        structural_manifest_id=options.structural_manifest_id,
        story_plan_id=manifest.story_plan_id,
        plan=story.plan,
        layouts=layouts,
        direction_pages=direction_pages,  # type: ignore[arg-type]
        canvas_width=manifest.geometry.trim.width,
        canvas_height=manifest.geometry.trim.height,
        export_id=options.export_id,
        export_page_ids=export_pages,
    )
    child_id = uuid5(options.expected_head, _PROJECTION_NAMESPACE + options.structural_manifest_id)

    existing_child = None
    try:
        existing_child = store.load_project_revision(child_id)
    except NotFoundError:
        existing_child = None
    if chapter.pages or chapter.scenes:
        if existing_child is None or existing_child.project != _replace_chapter(
            parent.project, projection.chapter
        ):
            raise WorkflowConflictError(
                "chapter already has authored content and cannot be reprojected"
            )
    else:
        projected_project = _replace_chapter(parent.project, projection.chapter)
        child_assets = parent.assets.model_copy(update={"revision_id": child_id})
        child_editor = parent.editor_map.model_copy(update={"revision_id": child_id})
        if existing_child is None:
            store.project_revision_transaction(options.expected_head, artifacts).commit(
                child_id,
                projected_project,
                child_assets,
                child_editor,
                origin="generated",
            )
        elif existing_child.project != projected_project:
            raise WorkflowConflictError("existing editor projection has other bytes")

    child = store.load_project_revision(child_id)
    render, export, concept = _read_presets(workspace, options.presets_path)
    bindings = EditorBindingsV1(
        project_id=descriptor.project_id,
        creative_revision_id=child_id,
        chapters=(projection.binding,),
        render_preset=render,
        export_preset=export,
        concept_preset=concept,
    )
    EditorBindingsRepository(workspace, store, bindings, child)
    data = canonical_bindings_bytes(bindings)
    _publish_bindings(workspace, options.bindings_out, data)
    _LOGGER.info(
        "editor bindings ready",
        extra={
            "event": "editor_bindings_ready",
            "command": "editor-prepare",
            "project_id": str(descriptor.project_id),
            "revision_id": str(child_id),
        },
    )
    return EditorPrepareResult(
        creative_revision_id=child_id,
        bindings_path=options.bindings_out,
        structural_manifest_id=options.structural_manifest_id,
        export_id=options.export_id,
    )


def _replace_chapter(project: Project, chapter: Chapter) -> Project:
    chapters = tuple(chapter if item.id == chapter.id else item for item in project.chapters)
    return project.model_copy(update={"chapters": chapters})


__all__ = [
    "EditorPrepareOptions",
    "EditorPrepareResult",
    "prepare_editor",
]
