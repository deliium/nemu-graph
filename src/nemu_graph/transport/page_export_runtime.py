"""Verified, offline assembly of one structural page export request.

The module reads only immutable published artifacts. It never dispatches a
renderer, writes a creative revision, or touches an author-owned ``.kra``.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

from nemu_graph.composition.page_raster import compose_page
from nemu_graph.domain.page_composition import (
    PAGE_EXPORT_PAGE_BUDGET,
    PageApprovedReferenceV1,
    PageCompositionAssets,
    PageCompositionInputV1,
    PageDraftMediaV1,
    PageExportDraftSelectionRequestV1,
    PageExportDraftV1,
    PageExportFontRecordV1,
    PageExportManifestV1,
    PageExportMemberV1,
    PageExportOverlayRequestV1,
    PageExportOverlayV1,
    PageExportPageRequestV1,
    PageExportPageV1,
    PageExportRequestV1,
    PageExportResultV1,
    PageExportToolchainV1,
    PageLayerMapV1,
    PageOverlayMediaV1,
    PageTextItemV1,
    PageTextSourceV1,
    bounded_findings,
    finding,
)
from nemu_graph.domain.panel_direction import PageDirectionV1
from nemu_graph.domain.project_codec import encode_json
from nemu_graph.domain.render_drafts import ArtFrameV1, PanelRenderTargetV1, RenderJobV1, target_key
from nemu_graph.domain.revision_bundle import ProjectRevision
from nemu_graph.domain.structural_nemu import (
    StructuralChapterInputV1,
    StructuralManifestV1,
    StructuralPageInputV1,
    StructuralPageLayoutV1,
    page_input_fingerprint,
)
from nemu_graph.errors import (
    InvalidDataError,
    NotFoundError,
    PageCompositionError,
    PageExportError,
    PageExportLimitError,
    StorageError,
)
from nemu_graph.export.openraster import encode_openraster
from nemu_graph.export.page_previews import encode_page_previews
from nemu_graph.layout.structural_input import project_structural_inputs
from nemu_graph.layout.structural_layout import validate_layout
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.page_export_inputs import PageExportInputRepository
from nemu_graph.repositories.page_exports import PageExportRepository
from nemu_graph.repositories.render_artifacts import FilesystemRenderArtifactStore, png_dimensions
from nemu_graph.repositories.render_jobs import SQLiteRenderJobStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.transport.render_runtime import (
    _verified_render_references,
    approved_reference_provenance,
)

_LOGGER = logging.getLogger("nemu_graph.transport.page_export_runtime")


def _fail(
    code: str,
    message: str,
    finding_code: str,
    *,
    page_number: int | None = None,
    panel_id: UUID | None = None,
    text_id: UUID | None = None,
    overlay_id: UUID | None = None,
    role: str | None = None,
) -> PageExportError:
    kept, omitted = bounded_findings(
        [
            finding(
                finding_code,
                message,
                page_number=page_number,
                panel_id=panel_id,
                text_id=text_id,
                overlay_id=overlay_id,
                role=role,
            )
        ]
    )
    return PageExportError(
        code,
        message,
        findings=tuple(item.model_dump(mode="json") for item in kept),
        omitted_count=omitted,
    )


@dataclass(slots=True)
class PageExportInputs:
    """One parsed request over a verified chapter, resolved page at a time."""

    root: Path
    request: PageExportRequestV1
    chapter: StructuralChapterInputV1
    manifest: StructuralManifestV1
    structural_manifest_id: str
    revision: ProjectRevision
    structural: StructuralExportRepository
    published: Any
    layouts: dict[int, StructuralPageLayoutV1]
    font_bytes: bytes | None = None
    _input_repository: PageExportInputRepository = field(init=False)

    def __post_init__(self) -> None:
        self._input_repository = PageExportInputRepository(Workspace(self.root))

    @property
    def page_numbers(self) -> tuple[int, ...]:
        return tuple(page.page_number for page in self.chapter.pages)

    def page_request(self, page_number: int) -> PageExportPageRequestV1 | None:
        page_id = self.chapter.pages[page_number - 1].page_id
        return next((row for row in self.request.pages if row.page_id == page_id), None)

    def load_page(
        self,
        page_number: int,
        *,
        selected_page_numbers: tuple[int, ...] | None = None,
    ) -> tuple[PageCompositionInputV1, PageCompositionAssets]:
        """Resolve optional inputs for exactly one selected page."""

        del selected_page_numbers
        if page_number < 1 or page_number > len(self.chapter.pages):
            raise NotFoundError("page export page not found")
        projected = self.chapter.pages[page_number - 1]
        reference = self.manifest.pages[page_number - 1]
        if projected.page_id != reference.page_id:
            raise StorageError("page export page identity is inconsistent")
        if page_input_fingerprint(projected) != reference.input_sha256:
            raise StorageError("page export input fingerprint is inconsistent")
        layout = self.layouts[page_number]
        if validate_layout(projected, layout):
            raise StorageError("page export layout is inconsistent")
        page = self.published.page(page_number)
        if (
            page.project_id != self.manifest.project_id
            or page.chapter_id != self.manifest.chapter_id
        ):
            raise StorageError("page export direction page is inconsistent")

        text = _text_source(
            page=page,
            projected=projected,
            layout=layout,
            manifest_id=self.structural_manifest_id,
            layout_sha256=reference.layout_sha256,
            base_revision_id=self.manifest.base_revision_id,
            visual_revision_id=page.visual_revision_id,
            story_plan_id=self.manifest.story_plan_id,
        )
        references: list[PageApprovedReferenceV1] = []
        for panel_id in layout.reading_order:
            try:
                references.extend(approved_reference_provenance(page, panel_id, self.revision))
            except StorageError:
                raise _fail(
                    "storage_error",
                    "page export approved references are inconsistent",
                    "reference_mismatch",
                    page_number=page_number,
                    panel_id=panel_id,
                ) from None

        page_request = self.page_request(page_number)
        remaining = PAGE_EXPORT_PAGE_BUDGET
        drafts: list[PageDraftMediaV1] = []
        draft_png: list[tuple[UUID, bytes]] = []
        if page_request is not None:
            drafts, draft_png, remaining = self._resolve_drafts(
                page=page,
                layout=layout,
                rows=page_request.drafts,
                remaining=remaining,
            )
            overlays, overlay_png, remaining = self._resolve_overlays(
                page_number=page_number,
                layout=layout,
                rows=page_request.overlays,
                remaining=remaining,
            )
        else:
            overlays, overlay_png = [], []

        font_bytes = self._font_bytes(layout)
        composition = PageCompositionInputV1(
            page_id=projected.page_id,
            page_number=page_number,
            page_count=len(self.chapter.pages),
            preset=self.manifest.preset,
            geometry=self.manifest.geometry,
            base_revision_id=self.manifest.base_revision_id,
            visual_revision_id=page.visual_revision_id,
            structural_manifest_id=self.structural_manifest_id,
            layout_sha256=reference.layout_sha256,
            story_plan_id=self.manifest.story_plan_id,
            direction_id=self.manifest.direction_id,
            layout=layout,
            text=text,
            references=tuple(references),
            drafts=tuple(drafts),
            overlays=tuple(overlays),
            font_sha256=None if self.request.font is None else self.request.font.sha256,
            font_index=None if self.request.font is None else self.request.font.index,
        )
        assets = PageCompositionAssets(
            font_bytes=font_bytes,
            draft_png=tuple(draft_png),
            overlay_png=tuple(overlay_png),
        )
        _LOGGER.debug(
            "page export input verified",
            extra={
                "event": "page_export_input_verified",
                "command": "page-export",
                "entity_id": str(projected.page_id),
                "revision_id": str(self.manifest.base_revision_id),
                "disposition": "verified",
            },
        )
        _LOGGER.debug(
            "page export assets verified",
            extra={
                "event": "page_export_assets_verified",
                "command": "page-export",
                "entity_id": str(projected.page_id),
                "disposition": "verified",
            },
        )
        return composition, assets

    def _font_bytes(self, layout: StructuralPageLayoutV1) -> bytes | None:
        if not any(panel.texts for panel in layout.panels):
            return None
        if self.request.font is None:
            return None
        if self.font_bytes is None:
            try:
                self.font_bytes = self._input_repository.read_font(
                    self.request.font, max_bytes=PAGE_EXPORT_PAGE_BUDGET
                )
            except PageExportLimitError:
                raise _fail(
                    "invalid_data",
                    "page export font exceeds its bound",
                    "layer_limit",
                    role="balloons_and_captions",
                ) from None
            except (InvalidDataError, StorageError):
                raise _fail(
                    "invalid_data",
                    "page export font is invalid",
                    "font_invalid",
                    role="balloons_and_captions",
                ) from None
        return self.font_bytes

    def _resolve_drafts(
        self,
        *,
        page: PageDirectionV1,
        layout: StructuralPageLayoutV1,
        rows: tuple[PageExportDraftSelectionRequestV1, ...],
        remaining: int,
    ) -> tuple[list[PageDraftMediaV1], list[tuple[UUID, bytes]], int]:
        by_panel = {row.panel_id: row.draft_id for row in rows}
        store = SQLiteRenderJobStore(Workspace(self.root))
        artifacts = FilesystemRenderArtifactStore(Workspace(self.root))
        resolved: list[PageDraftMediaV1] = []
        pngs: list[tuple[UUID, bytes]] = []
        expected_key = None
        panel_by_id = {panel.panel_id: panel for panel in layout.panels}
        for panel_id in layout.reading_order:
            draft_id = by_panel.get(panel_id)
            if draft_id is None:
                continue
            panel = panel_by_id[panel_id]
            if panel_id not in {item.id for item in page.panels}:
                raise _fail(
                    "invalid_data",
                    "page export draft panel is not on the page",
                    "invalid_panel",
                    page_number=page.page_number,
                    panel_id=panel_id,
                )
            job = store.get(draft_id)
            if job is None:
                raise _fail(
                    "not_found",
                    "page export draft was not found",
                    "draft_not_published",
                    page_number=page.page_number,
                    panel_id=panel_id,
                )
            target = PanelRenderTargetV1(
                direction_id=self.manifest.direction_id,
                structural_manifest_id=self.structural_manifest_id,
                page_number=page.page_number,
                panel_id=panel_id,
            )
            try:
                expected_key = target_key(target)
                self._require_draft_match(
                    job=job,
                    page=page,
                    layout=layout,
                    panel_id=panel_id,
                )
                manifest, media = artifacts.read_published_bundle(job, max_media_bytes=remaining)
            except PageExportLimitError:
                raise _fail(
                    "invalid_data",
                    "page export draft exceeds the page budget",
                    "layer_limit",
                    page_number=page.page_number,
                    panel_id=panel_id,
                ) from None
            except NotFoundError:
                raise _fail(
                    "not_found",
                    "page export draft was not found",
                    "draft_not_published",
                    page_number=page.page_number,
                    panel_id=panel_id,
                ) from None
            except StorageError:
                raise _fail(
                    "storage_error",
                    "page export draft media is invalid",
                    "draft_mismatch",
                    page_number=page.page_number,
                    panel_id=panel_id,
                ) from None
            remaining -= len(media)
            frame = panel.art
            if manifest.panel_art_frame != ArtFrameV1(
                x=frame.x, y=frame.y, width=frame.width, height=frame.height
            ):
                raise _fail(
                    "storage_error",
                    "page export draft frame is inconsistent",
                    "draft_mismatch",
                    page_number=page.page_number,
                    panel_id=panel_id,
                )
            if job.target_key != expected_key:
                raise _fail(
                    "storage_error",
                    "page export draft target is inconsistent",
                    "draft_mismatch",
                    page_number=page.page_number,
                    panel_id=panel_id,
                )
            resolved.append(
                PageDraftMediaV1(
                    panel_id=panel_id,
                    draft_id=draft_id,
                    manifest_id=manifest.media_id if job.manifest_id is None else job.manifest_id,
                    media_id=manifest.media_id,
                    width=manifest.width,
                    height=manifest.height,
                    frame=manifest.panel_art_frame,
                )
            )
            pngs.append((panel_id, media))
        return resolved, pngs, remaining

    def _require_draft_match(
        self,
        *,
        job: RenderJobV1,
        page: PageDirectionV1,
        layout: StructuralPageLayoutV1,
        panel_id: UUID,
    ) -> None:
        frame = next(item for item in layout.panels if item.panel_id == panel_id).art
        if job.state != "published":
            raise NotFoundError("page export draft is not published")
        if job.project_id != page.project_id:
            raise StorageError("draft project is inconsistent")
        if job.target_kind != "panel":
            raise StorageError("draft target kind is inconsistent")
        expected = PanelRenderTargetV1(
            direction_id=self.manifest.direction_id,
            structural_manifest_id=self.structural_manifest_id,
            page_number=page.page_number,
            panel_id=panel_id,
        )
        if job.target_key != target_key(expected):
            raise StorageError("draft target is inconsistent")
        provenance = job.provenance
        direction_page = self.published.manifest.pages[page.page_number - 1]
        if (
            provenance.project_id != page.project_id
            or provenance.chapter_id != page.chapter_id
            or provenance.visual_revision_id != page.visual_revision_id
            or provenance.direction_id != self.manifest.direction_id
            or provenance.structural_manifest_id != self.structural_manifest_id
            or provenance.page_sha256 != direction_page.page_sha256
            or provenance.seed_sha256 != direction_page.seed_sha256
            or provenance.layout_sha256 != self.manifest.pages[page.page_number - 1].layout_sha256
            or provenance.panel_art_frame
            != ArtFrameV1(x=frame.x, y=frame.y, width=frame.width, height=frame.height)
        ):
            raise StorageError("draft provenance is inconsistent")
        expected_references = _verified_render_references(
            page, panel_id, self.revision, Workspace(self.root)
        )
        if job.references != expected_references:
            raise StorageError("draft references are inconsistent")

    def _resolve_overlays(
        self,
        *,
        page_number: int,
        layout: StructuralPageLayoutV1,
        rows: tuple[PageExportOverlayRequestV1, ...],
        remaining: int,
    ) -> tuple[list[PageOverlayMediaV1], list[tuple[UUID, bytes]], int]:
        resolved: list[PageOverlayMediaV1] = []
        pngs: list[tuple[UUID, bytes]] = []
        panels = {panel.panel_id: panel for panel in layout.panels}
        for row in rows:
            if row.panel_id is not None and row.panel_id not in panels:
                raise _fail(
                    "invalid_data",
                    "page export overlay panel is not on the page",
                    "invalid_panel",
                    page_number=page_number,
                    panel_id=row.panel_id,
                    overlay_id=row.overlay_id,
                )
            try:
                data = self._input_repository.read_overlay(row, max_bytes=remaining)
            except PageExportLimitError:
                raise _fail(
                    "invalid_data",
                    "page export overlay exceeds the page budget",
                    "layer_limit",
                    page_number=page_number,
                    overlay_id=row.overlay_id,
                ) from None
            except (InvalidDataError, StorageError):
                raise _fail(
                    "invalid_data",
                    "page export overlay is invalid",
                    "overlay_mismatch",
                    page_number=page_number,
                    overlay_id=row.overlay_id,
                ) from None
            remaining -= len(data)
            try:
                width, height = png_dimensions(data)
            except InvalidDataError:
                raise _fail(
                    "invalid_data",
                    "page export overlay is not a PNG",
                    "invalid_layer_png",
                    page_number=page_number,
                    overlay_id=row.overlay_id,
                ) from None
            if row.panel_id is None:
                expected = (layout.geometry.trim.width, layout.geometry.trim.height)
            else:
                rect = panels[row.panel_id].rect
                expected = (rect.width, rect.height)
            if (width, height) != expected:
                raise _fail(
                    "invalid_data",
                    "page export overlay dimensions are inconsistent",
                    "invalid_layer_dimensions",
                    page_number=page_number,
                    overlay_id=row.overlay_id,
                )
            resolved.append(
                PageOverlayMediaV1(
                    overlay_id=row.overlay_id,
                    panel_id=row.panel_id,
                    sha256=row.sha256,
                    width=width,
                    height=height,
                )
            )
            pngs.append((row.overlay_id, data))
        return resolved, pngs, remaining


def _text_source(
    *,
    page: PageDirectionV1,
    projected: StructuralPageInputV1,
    layout: StructuralPageLayoutV1,
    manifest_id: str,
    layout_sha256: str,
    base_revision_id: UUID,
    visual_revision_id: UUID,
    story_plan_id: str,
) -> PageTextSourceV1:
    items: list[PageTextItemV1] = []
    for panel in layout.panels:
        for text in panel.texts:
            items.append(
                PageTextItemV1(
                    panel_id=panel.panel_id,
                    text_id=text.text_id,
                    event_id=text.event_id,
                    kind=text.kind,
                    text=text.text,
                    sha256=text.sha256,
                    anchor=text.anchor,
                    lines=text.lines,
                )
            )
    if [item.panel_id for item in items if item.panel_id not in layout.reading_order]:
        raise StorageError("page export text panel is not on the page")
    del page, projected
    return PageTextSourceV1(
        page_id=layout.page_id,
        page_number=layout.page_number,
        structural_manifest_id=manifest_id,
        layout_sha256=layout_sha256,
        base_revision_id=base_revision_id,
        visual_revision_id=visual_revision_id,
        story_plan_id=story_plan_id,
        reading_order=layout.reading_order,
        items=tuple(items),
    )


def _load_revision(root: Path, revision_id: UUID) -> ProjectRevision:
    workspace = Workspace(root)
    store = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
    return store.load_project_revision(revision_id)


def load_page_composition_inputs(
    project_root: Path,
    *,
    structural_manifest_id: str,
    inputs_path: str | None = None,
    page_number: int | None = None,
    request: PageExportRequestV1 | None = None,
) -> PageExportInputs:
    """Verify one chapter and parse the request; resolve pages on demand."""

    if not (
        isinstance(structural_manifest_id, str)
        and len(structural_manifest_id) == 64
        and all(character in "0123456789abcdef" for character in structural_manifest_id)
    ):
        raise InvalidDataError("structural manifest identifier is invalid")
    if page_number is not None and (type(page_number) is not int or page_number < 1):
        raise InvalidDataError("page export selector is invalid")
    if request is None and inputs_path is None:
        raise InvalidDataError("page export request is required")
    workspace = Workspace(project_root)
    repository = WorkflowRuntimeRepository(workspace.root)
    structural = StructuralExportRepository(workspace)
    try:
        manifest = structural.read_manifest(structural_manifest_id)
    except NotFoundError:
        raise StorageError("structural manifest is missing") from None
    if request is None:
        assert inputs_path is not None
        try:
            request = PageExportInputRepository(workspace).read_request(inputs_path)
        except (InvalidDataError, StorageError) as error:
            raise _fail(
                "invalid_data" if not isinstance(error, StorageError) else "storage_error",
                error.message,
                "invalid_request",
            ) from None

    known_pages = {page.page_id for page in manifest.pages}
    for row in request.pages:
        if row.page_id not in known_pages:
            raise _fail(
                "invalid_data",
                "page export request names an unknown page",
                "invalid_page",
            )
    if page_number is not None and page_number > len(manifest.pages):
        raise NotFoundError("page export page not found")

    with repository.open_direction_read() as store:
        published = store.get_by_id(manifest.direction_id)
        direction_manifest = published.manifest
        seeds = tuple(
            store.get_seed(
                published.run_id,
                reference.page_number,
                expected_sha256=reference.seed_sha256,
            )
            for reference in direction_manifest.pages
        )
    if (
        direction_manifest.project_id != manifest.project_id
        or direction_manifest.chapter_id != manifest.chapter_id
        or direction_manifest.base_revision_id != manifest.base_revision_id
        or direction_manifest.story_plan_id != manifest.story_plan_id
        or len(direction_manifest.pages) != len(manifest.pages)
    ):
        raise StorageError("page export direction does not match the structural manifest")
    with repository.open_story_plan_read() as plans:
        plan = plans.get_by_id(direction_manifest.story_plan_id)
    try:
        chapter = project_structural_inputs(
            manifest=direction_manifest,
            pages=published.pages,
            seeds=seeds,
            plan=plan,
            preset=manifest.preset,
        )
    except ValueError:
        raise StorageError("page export chapter provenance is inconsistent") from None
    revision = _load_revision(workspace.root, direction_manifest.visual_revision_id)
    if (
        revision.project.id != manifest.project_id
        or revision.manifest.revision_id != direction_manifest.visual_revision_id
        or not any(chapter.id == manifest.chapter_id for chapter in revision.project.chapters)
    ):
        raise StorageError("page export visual revision is inconsistent")
    base = _load_revision(workspace.root, direction_manifest.base_revision_id)
    if (
        base.project.id != manifest.project_id
        or base.manifest.revision_id != direction_manifest.base_revision_id
    ):
        raise StorageError("page export base revision is inconsistent")

    layouts: dict[int, StructuralPageLayoutV1] = {}
    for page in chapter.pages:
        try:
            layouts[page.page_number] = structural.read_page_layout(
                structural_manifest_id, page.page_number
            )
        except NotFoundError:
            raise StorageError("page export structural page is missing") from None
    return PageExportInputs(
        root=workspace.root,
        request=request,
        chapter=chapter,
        manifest=manifest,
        structural_manifest_id=structural_manifest_id,
        revision=revision,
        structural=structural,
        published=published,
        layouts=layouts,
    )


def _toolchain() -> PageExportToolchainV1:
    try:
        import zlib

        import fontTools
        import PIL
        import PIL.features
    except ModuleNotFoundError:
        raise _fail(
            "invalid_data",
            "page export codecs are unavailable",
            "invalid_request",
        ) from None
    freetype = PIL.features.version("freetype2")
    return PageExportToolchainV1(
        pillow=PIL.__version__,
        freetype=freetype if freetype else "unknown",
        fonttools=getattr(fontTools, "version", "unknown"),
        zlib=zlib.ZLIB_RUNTIME_VERSION,
    )


def _composition_failure(error: PageCompositionError, page_number: int) -> PageExportError:
    overlay = error.overlay_id is not None
    if (
        error.finding_code
        in {
            "font_required",
            "font_invalid",
            "glyph_missing",
            "text_unfit",
            "layer_limit",
            "invalid_panel",
        }
        or overlay
    ):
        code = "invalid_data"
    else:
        code = "storage_error"
    kept, omitted = bounded_findings(
        [
            finding(
                error.finding_code,
                error.message,
                page_number=page_number,
                panel_id=error.panel_id if isinstance(error.panel_id, UUID) else None,
                text_id=error.text_id if isinstance(error.text_id, UUID) else None,
                overlay_id=error.overlay_id if isinstance(error.overlay_id, UUID) else None,
                role=error.role,
            )
        ]
    )
    return PageExportError(
        code,
        error.message,
        findings=tuple(item.model_dump(mode="json") for item in kept),
        omitted_count=omitted,
    )


def _page_record(
    composition: PageCompositionInputV1,
    members: list[PageExportMemberV1],
) -> PageExportPageV1:
    font = None
    if composition.text.items and composition.font_sha256 is not None:
        font = PageExportFontRecordV1(
            sha256=composition.font_sha256,
            index=0 if composition.font_index is None else composition.font_index,
        )
    return PageExportPageV1(
        page_id=composition.page_id,
        page_number=composition.page_number,
        layout_sha256=composition.layout_sha256,
        reading_order=composition.layout.reading_order,
        font=font,
        references=composition.references,
        drafts=tuple(
            PageExportDraftV1(
                panel_id=draft.panel_id,
                draft_id=draft.draft_id,
                manifest_id=draft.manifest_id,
                media_id=draft.media_id,
                sha256=draft.media_id,
            )
            for draft in composition.drafts
        ),
        overlays=tuple(
            PageExportOverlayV1(
                overlay_id=overlay.overlay_id,
                panel_id=overlay.panel_id,
                sha256=overlay.sha256,
            )
            for overlay in composition.overlays
        ),
        members=tuple(members),
    )


def export_pages(
    project_root: Path,
    *,
    structural_manifest_id: str,
    inputs_path: str | None = None,
    page_number: int | None = None,
    request: PageExportRequestV1 | None = None,
    before_publish: Callable[[], None] | None = None,
    publish_gate: Callable[[], AbstractContextManager[None]] | None = None,
) -> PageExportResultV1:
    """Compose, encode and publish one page or every page in the chapter."""

    toolchain = _toolchain()
    session = load_page_composition_inputs(
        project_root,
        structural_manifest_id=structural_manifest_id,
        inputs_path=inputs_path,
        page_number=page_number,
        request=request,
    )
    selected = (page_number,) if page_number is not None else session.page_numbers
    repository = PageExportRepository(Workspace(session.root))
    records: list[PageExportPageV1] = []
    for number in selected:
        try:
            composition, assets = session.load_page(number)
        except NotFoundError:
            raise
        try:
            composed = compose_page(composition, assets)
        except PageCompositionError as error:
            raise _composition_failure(error, number) from None
        del assets
        png, pdf = encode_page_previews(composed)
        encoded = encode_openraster(composed, png)
        layer_map = PageLayerMapV1(
            page_id=composition.page_id,
            page_number=composition.page_number,
            structural_manifest_id=composition.structural_manifest_id,
            layout_sha256=composition.layout_sha256,
            base_revision_id=composition.base_revision_id,
            visual_revision_id=composition.visual_revision_id,
            ora_sha256=hashlib.sha256(encoded.ora).hexdigest(),
            reading_order=composition.layout.reading_order,
            rows=encoded.rows,
        )
        layers_bytes = encode_json(layer_map)
        text_bytes = encode_json(composition.text)
        members = []
        for kind, data in (
            ("png", png),
            ("pdf", pdf),
            ("ora", encoded.ora),
            ("layers", layers_bytes),
            ("text", text_bytes),
        ):
            member, reused = repository.publish_member_with_status(composition.page_id, kind, data)
            members.append(member)
            if reused:
                _LOGGER.debug(
                    "page export member reused",
                    extra={
                        "event": "page_export_member_reused",
                        "command": "page-export",
                        "entity_id": str(composition.page_id),
                        "artifact_id": member.sha256,
                        "disposition": "reused",
                    },
                )
        record = _page_record(composition, members)
        records.append(record)
        _LOGGER.debug(
            "page export composed",
            extra={
                "event": "page_export_composed",
                "command": "page-export",
                "entity_id": str(composition.page_id),
                "disposition": "composed",
            },
        )
        del composed, composition
    manifest = PageExportManifestV1(
        toolchain=toolchain,
        project_id=session.manifest.project_id,
        chapter_id=session.manifest.chapter_id,
        base_revision_id=session.manifest.base_revision_id,
        visual_revision_id=session.revision.manifest.revision_id,
        structural_manifest_id=session.structural_manifest_id,
        direction_id=session.manifest.direction_id,
        preset=session.manifest.preset,
        page_count=len(records),
        pages=tuple(sorted(records, key=lambda page: page.page_number)),
    )
    if publish_gate is None:
        if before_publish is not None:
            before_publish()
        export_id, relative = repository.publish_manifest(manifest)
    else:
        with publish_gate():
            if before_publish is not None:
                before_publish()
            export_id, relative = repository.publish_manifest(manifest)
    _LOGGER.info(
        "page export published",
        extra={
            "event": "page_export_published",
            "command": "page-export",
            "artifact_id": export_id,
            "entity_id": str(session.manifest.chapter_id),
            "disposition": "published",
        },
    )
    return PageExportResultV1(
        export_id=export_id,
        manifest_path=relative,
        page_count=len(records),
    )


__all__ = ["PageExportInputs", "export_pages", "load_page_composition_inputs"]
