"""Load and verify operator-pinned editor bindings against canonical data."""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from uuid import UUID

from nemu_graph.domain.editor_bindings import (
    ChapterBindingV1,
    EditorBindingsV1,
    PageBindingV1,
    bindings_digest,
    canonical_bindings_bytes,
)
from nemu_graph.domain.revision_bundle import ProjectRevision
from nemu_graph.domain.structural_nemu import StructuralPageLayoutV1
from nemu_graph.errors import InvalidDataError, NotFoundError, StorageError
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.page_exports import PageExportRepository
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workspace import Workspace, owned_path

_LOGGER = logging.getLogger("nemu_graph.repositories.editor_bindings")

MAX_BINDINGS_BYTES = 1024 * 1024
MAX_ANCESTRY_HOPS = 64


@dataclass(frozen=True, slots=True)
class BoundPage:
    chapter: ChapterBindingV1
    page: PageBindingV1
    layout: StructuralPageLayoutV1
    initial_export_id: str | None


class EditorBindingsRepository:
    """Read-only, session-frozen binding index."""

    def __init__(
        self,
        workspace: Workspace,
        store: SQLiteProjectStore,
        bindings: EditorBindingsV1,
        revision: ProjectRevision,
    ) -> None:
        self._workspace = workspace
        self._store = store
        self._bindings = bindings
        self._revision = revision
        self.digest = bindings_digest(bindings)
        self._chapters = {chapter.id: chapter for chapter in revision.project.chapters}
        self._pages: dict[UUID, BoundPage] = {}
        self._index()

    @classmethod
    def load(
        cls,
        workspace: Workspace,
        *,
        bindings_path: str,
        store: SQLiteProjectStore | None = None,
    ) -> EditorBindingsRepository | None:
        if not bindings_path:
            return None
        try:
            path = owned_path(workspace.root, bindings_path)
        except InvalidDataError:
            raise InvalidDataError("editor bindings path is invalid") from None
        if not path.is_file():
            raise NotFoundError("editor bindings were not found")
        try:
            size = path.stat().st_size
        except OSError:
            raise StorageError("editor bindings could not be inspected") from None
        if not 0 < size <= MAX_BINDINGS_BYTES:
            raise InvalidDataError("editor bindings size is invalid")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            raise InvalidDataError("editor bindings are not valid JSON") from None
        if not isinstance(payload, dict):
            raise InvalidDataError("editor bindings are not a JSON object")
        try:
            bindings = EditorBindingsV1.model_validate(payload)
        except ValueError:
            raise InvalidDataError("editor bindings are invalid") from None
        project_store = store or SQLiteProjectStore.open_existing(
            workspace, FilesystemArtifactStore(workspace)
        )
        revision = project_store.load_project_revision(bindings.creative_revision_id)
        if revision.project.id != bindings.project_id:
            raise InvalidDataError("editor bindings project does not match")
        repository = cls(workspace, project_store, bindings, revision)
        _LOGGER.info(
            "editor bindings loaded",
            extra={
                "event": "editor_bindings_loaded",
                "project_id": str(bindings.project_id),
                "revision_id": str(bindings.creative_revision_id),
            },
        )
        return repository

    @property
    def bindings(self) -> EditorBindingsV1:
        return self._bindings

    @property
    def revision(self) -> ProjectRevision:
        return self._revision

    def page(self, page_id: UUID) -> BoundPage | None:
        return self._pages.get(page_id)

    def page_for_structural(self, structural_page_id: UUID) -> BoundPage | None:
        return next(
            (
                page
                for page in self._pages.values()
                if page.page.structural_page_id == structural_page_id
            ),
            None,
        )

    def chapter(self, chapter_id: UUID) -> ChapterBindingV1 | None:
        return next(
            (chapter for chapter in self._bindings.chapters if chapter.chapter_id == chapter_id),
            None,
        )

    def require_page(self, page_id: UUID) -> BoundPage:
        page = self._pages.get(page_id)
        if page is None:
            raise NotFoundError("page is not bound for managed editing")
        return page

    def _index(self) -> None:
        structural = StructuralExportRepository(self._workspace)
        exports = PageExportRepository(self._workspace)
        for chapter_binding in self._bindings.chapters:
            chapter = self._chapters.get(chapter_binding.chapter_id)
            if chapter is None:
                raise InvalidDataError("editor bindings chapter is not in the revision")
            manifest = structural.read_manifest(chapter_binding.structural_manifest_id)
            if (
                manifest.project_id != self._bindings.project_id
                or manifest.chapter_id != chapter_binding.chapter_id
            ):
                raise InvalidDataError("editor bindings structural chapter is inconsistent")
            if not self._is_ancestor_or_same(
                manifest.base_revision_id, self._bindings.creative_revision_id
            ):
                raise InvalidDataError("editor bindings base revision is not an ancestor")
            structural_pages = {page.page_id: page for page in manifest.pages}
            creative_pages = {page.id: page for page in chapter.pages}
            for page_binding in chapter_binding.pages:
                if page_binding.creative_page_id not in creative_pages:
                    raise InvalidDataError("editor bindings page is not in the revision")
                reference = structural_pages.get(page_binding.structural_page_id)
                if reference is None:
                    raise InvalidDataError("editor bindings structural page is not in the manifest")
                layout = structural.read_page_layout(
                    chapter_binding.structural_manifest_id, reference.page_number
                )
                self._verify_page(
                    page_binding, creative_pages[page_binding.creative_page_id], layout
                )
                export_id = page_binding.initial_export_id
                if export_id is not None:
                    self._verify_export(
                        exports,
                        export_id,
                        page_binding,
                        reference.layout_sha256,
                        chapter_binding.structural_manifest_id,
                    )
                if page_binding.creative_page_id in self._pages:
                    raise InvalidDataError("editor bindings page is bound twice")
                self._pages[page_binding.creative_page_id] = BoundPage(
                    chapter=chapter_binding,
                    page=page_binding,
                    layout=layout,
                    initial_export_id=export_id,
                )

    def _verify_page(
        self,
        binding: PageBindingV1,
        creative_page: object,
        layout: StructuralPageLayoutV1,
    ) -> None:
        panels = getattr(creative_page, "panels", ())
        creative_ids = {panel.id for panel in panels}
        if binding.structural_page_id != layout.page_id:
            raise InvalidDataError("editor bindings structural page id does not match the layout")
        structural_ids = {panel.panel_id for panel in layout.panels}
        bound_creative = {panel.creative_panel_id for panel in binding.panels}
        bound_structural = {panel.structural_panel_id for panel in binding.panels}
        if bound_creative != creative_ids or bound_structural != structural_ids:
            raise InvalidDataError("editor bindings panel pairing is not exhaustive")
        if len(binding.panels) != len(creative_ids):
            raise InvalidDataError("editor bindings panel pairing is ambiguous")

    def _verify_export(
        self,
        exports: PageExportRepository,
        export_id: str,
        binding: PageBindingV1,
        layout_sha256: str,
        structural_manifest_id: str,
    ) -> None:
        try:
            manifest, _ = exports.read_verified(export_id)
        except StorageError:
            raise InvalidDataError("editor bindings initial export is not verified") from None
        if manifest.structural_manifest_id != structural_manifest_id:
            raise InvalidDataError("editor bindings initial export has the wrong manifest")
        page = next(
            (item for item in manifest.pages if item.page_id == binding.structural_page_id),
            None,
        )
        if page is None or page.layout_sha256 != layout_sha256:
            raise InvalidDataError("editor bindings initial export has the wrong page")

    def _is_ancestor_or_same(self, ancestor: UUID, descendant: UUID) -> bool:
        current: UUID | None = descendant
        seen: set[UUID] = set()
        for _ in range(MAX_ANCESTRY_HOPS):
            if current == ancestor:
                return True
            if current is None or current in seen:
                return False
            seen.add(current)
            try:
                revision = self._store.load_project_revision(current)
            except (NotFoundError, StorageError):
                return False
            current = revision.manifest.parent_revision_id
        return False


def bindings_sha256(bindings: EditorBindingsV1) -> str:
    return hashlib.sha256(canonical_bindings_bytes(bindings)).hexdigest()


__all__ = ["BoundPage", "EditorBindingsRepository", "bindings_sha256"]
