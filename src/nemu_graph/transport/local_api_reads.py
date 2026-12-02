"""Verified, authenticated read projections for the local editor API."""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from nemu_graph.domain.assets import AssetManifest, ConceptAsset
from nemu_graph.domain.concepts import CandidatePackageV1
from nemu_graph.domain.page_composition import PageLayerMapV1
from nemu_graph.domain.project import Chapter, Page, Panel
from nemu_graph.domain.project_codec import encode_project
from nemu_graph.domain.revision_bundle import ProjectRevision, Revision
from nemu_graph.domain.values import VersionRef
from nemu_graph.domain.visual_bible import DesignVariant
from nemu_graph.errors import InvalidDataError, NemuError, NotFoundError, StorageError
from nemu_graph.repositories.editor_bindings import BoundPage, EditorBindingsRepository
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.page_exports import PageExportRepository
from nemu_graph.repositories.render_artifacts import FilesystemRenderArtifactStore
from nemu_graph.repositories.render_jobs import SQLiteRenderJobStore
from nemu_graph.repositories.revision_reviews import RevisionReviewRepository
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.transport.local_api_models import (
    ArtifactLocatorV1,
    CapabilitiesV1,
    ConceptCandidateV1,
    ConceptRoundV1,
    ConceptRunListV1,
    ConceptRunSummaryV1,
    ConceptSheetV1,
    ExportManifestV1,
    ExportMemberDescriptorV1,
    ExportPageV1,
    PageListV1,
    PageViewV1,
    PanelListV1,
    PanelViewV1,
    ProjectListV1,
    ProjectSummaryV1,
    ReviewRunDetailV1,
    ReviewRunListV1,
    ReviewRunSummaryV1,
    VisualBibleEntryV1,
    VisualBibleSheetV1,
    VisualBibleV1,
    WorkingRefV1,
)

_LOGGER = logging.getLogger("nemu_graph.transport.local_api_reads")
_CORE_VERSION = "0.1.0"
_MAX_ANCESTRY_HOPS = 64


@dataclass(frozen=True, slots=True)
class ResolvedScope:
    revision: ProjectRevision
    requested_revision_id: UUID
    structural_base_revision_id: UUID
    current_head_revision_id: UUID
    compatible: bool
    binding: BoundPage | None


class LocalApiReads:
    """One explicitly opened project, read through verified repositories."""

    def __init__(
        self,
        workspace: Workspace,
        store: SQLiteProjectStore,
        bindings: EditorBindingsRepository | None,
    ) -> None:
        self._workspace = workspace
        self._store = store
        self._bindings = bindings
        self._blobs = FilesystemArtifactStore(workspace)
        self._structural = StructuralExportRepository(workspace)
        self._exports = PageExportRepository(workspace)

    @classmethod
    def open(cls, root: Path, *, bindings_path: str | None = None) -> LocalApiReads:
        workspace = Workspace(root)
        store = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
        bindings = None
        if bindings_path:
            bindings = EditorBindingsRepository.load(
                workspace, bindings_path=bindings_path, store=store
            )
        return cls(workspace, store, bindings)

    @property
    def project_id(self) -> UUID:
        return self._store.descriptor().project_id

    @property
    def bindings(self) -> EditorBindingsRepository | None:
        return self._bindings

    def capabilities(self, *, commands: bool) -> CapabilitiesV1:
        extensions = {"editor_reads": 1}
        if commands:
            extensions["editor_commands"] = 1
        return CapabilitiesV1(
            core_version=_CORE_VERSION,
            storyboard_schema_versions=(1, 2),
            artifact_kinds=("layered",),
            layered_media_types=("image/openraster", "image/svg+xml"),
            extensions=extensions,
        )

    def projects(self) -> ProjectListV1:
        descriptor = self._store.descriptor()
        return ProjectListV1(
            projects=(
                ProjectSummaryV1(
                    project_id=descriptor.project_id,
                    title=descriptor.title,
                    head_revision_id=self._store.head_revision_id(),
                ),
            )
        )

    def resolve(self, requested_revision_id: UUID) -> ResolvedScope:
        revision = self._store.load_project_revision(requested_revision_id)
        head = self._store.head_revision_id()
        if head is None:
            raise NotFoundError("project head was not found")
        compatible = self._editor_only_path(requested_revision_id, head, revision)
        return ResolvedScope(
            revision=revision,
            requested_revision_id=requested_revision_id,
            structural_base_revision_id=requested_revision_id,
            current_head_revision_id=head,
            compatible=compatible,
            binding=None,
        )

    def pages(self, revision_id: UUID, *, offset: int = 0, limit: int = 100) -> PageListV1:
        if offset < 0 or not 1 <= limit <= 100:
            raise InvalidDataError("page pagination is invalid")
        revision = self._store.load_project_revision(revision_id)
        head = self._store.head_revision_id()
        if head is None:
            raise NotFoundError("project head was not found")
        compatible = self._editor_only_path(revision_id, head, revision)
        rows: list[PageViewV1] = []
        ordinal = 0
        for chapter in revision.project.chapters:
            for page in chapter.pages:
                if ordinal < offset:
                    ordinal += 1
                    continue
                if len(rows) >= limit:
                    break
                rows.append(
                    self._page_view(
                        revision_id, revision, chapter, page, ordinal + 1, head, compatible
                    )
                )
                ordinal += 1
        total = sum(len(chapter.pages) for chapter in revision.project.chapters)
        next_cursor = offset + len(rows) if offset + len(rows) < total else None
        return PageListV1(pages=tuple(rows), next_cursor=next_cursor)

    def page(self, revision_id: UUID, page_id: UUID) -> PageViewV1:
        revision = self._store.load_project_revision(revision_id)
        head = self._store.head_revision_id()
        if head is None:
            raise NotFoundError("project head was not found")
        compatible = self._editor_only_path(revision_id, head, revision)
        ordinal = 0
        for chapter in revision.project.chapters:
            for page in chapter.pages:
                ordinal += 1
                if page.id == page_id:
                    return self._page_view(
                        revision_id, revision, chapter, page, ordinal, head, compatible
                    )
        raise NotFoundError("page not found")

    def panels(self, revision_id: UUID, page_id: UUID) -> PanelListV1:
        revision = self._store.load_project_revision(revision_id)
        chapter, page = self._find_page(revision, page_id)
        bound = self._bound_page(revision_id, page_id)
        order = {panel_id: index for index, panel_id in enumerate(page.reading_order.panel_ids)}
        rows = tuple(
            self._panel_view(revision.project.id, chapter, page.id, panel, order[panel.id], bound)
            for panel in page.panels
        )
        return PanelListV1(panels=rows)

    def panel(self, revision_id: UUID, page_id: UUID, panel_id: UUID) -> PanelViewV1:
        revision = self._store.load_project_revision(revision_id)
        chapter, page = self._find_page(revision, page_id)
        bound = self._bound_page(revision_id, page_id)
        order = {value: index for index, value in enumerate(page.reading_order.panel_ids)}
        for panel in page.panels:
            if panel.id == panel_id:
                return self._panel_view(
                    revision.project.id, chapter, page.id, panel, order[panel.id], bound
                )
        raise NotFoundError("panel not found")

    def visual_bible(self, revision_id: UUID) -> VisualBibleV1:
        revision = self._store.load_project_revision(revision_id)
        bible = revision.assets.visual_bible
        approvals = {(item.id, item.version): item for item in bible.approvals}
        variants = {(item.id, item.version): item for item in bible.variants}
        assets = {(item.id, item.version): item for item in revision.assets.concepts}
        entries: list[VisualBibleEntryV1] = []
        for entry in sorted(bible.entries, key=lambda item: (str(item.id), item.version)):
            if entry.status != "approved" or entry.approval is None:
                continue
            approval = approvals.get((entry.approval.id, entry.approval.version))
            if approval is None or approval.decision != "approved":
                continue
            variant = variants.get((approval.variant.id, approval.variant.version))
            if variant is None:
                continue
            sheets = self._variant_sheets(variant, assets)
            entries.append(
                VisualBibleEntryV1(
                    entry_id=entry.id,
                    version=entry.version,
                    subject_kind=entry.subject.kind,
                    subject_id=None if entry.subject.ref is None else entry.subject.ref.id,
                    subject_version=(
                        None if entry.subject.ref is None else entry.subject.ref.version
                    ),
                    status=entry.status,
                    approval_id=approval.id,
                    approval_version=approval.version,
                    label=variant.label,
                    sheets=sheets,
                )
            )
        return VisualBibleV1(revision_id=revision_id, entries=tuple(entries))

    def visual_bible_media(self, revision_id: UUID, blob_id: UUID) -> tuple[bytes, str]:
        revision = self._store.load_project_revision(revision_id)
        approved_blobs = self._approved_blob_ids(revision)
        if blob_id not in approved_blobs:
            raise NotFoundError("approved visual-bible media was not found")
        asset = next(
            (item for item in revision.assets.concepts if item.blob.blob_id == blob_id),
            None,
        )
        if asset is None:
            raise NotFoundError("approved visual-bible media was not found")
        data = self._blobs.read_concept_blob(asset.blob)
        return data, "image/png"

    def layered_artifacts(self, revision_id: UUID) -> tuple[ArtifactLocatorV1, ...]:
        revision = self._store.load_project_revision(revision_id)
        seen: dict[UUID, ArtifactLocatorV1] = {}
        refs = []
        if isinstance(revision.manifest, Revision):
            refs = [page.artifact for page in revision.assets.pages]
        else:
            refs = [item for item in revision.manifest.artifacts if item.kind == "layered"]
        for ref in refs:
            media_type = self._layered_media_type(ref.path)
            if media_type is None:
                continue
            data = self._blobs.read(ref)
            locator = ArtifactLocatorV1(
                artifact_id=ref.artifact_id,
                media_type=media_type,
                sha256=ref.sha256,
                size_bytes=len(data),
            )
            existing = seen.get(ref.artifact_id)
            if existing is not None:
                if existing != locator:
                    raise StorageError("layered artifact identity is ambiguous")
                continue
            seen[ref.artifact_id] = locator
        return tuple(seen.values())

    def layered_artifact(self, revision_id: UUID, artifact_id: UUID) -> tuple[bytes, str]:
        revision = self._store.load_project_revision(revision_id)
        refs = []
        if isinstance(revision.manifest, Revision):
            refs = [page.artifact for page in revision.assets.pages]
        else:
            refs = [item for item in revision.manifest.artifacts if item.kind == "layered"]
        matches = [ref for ref in refs if ref.artifact_id == artifact_id]
        if not matches:
            raise NotFoundError("layered artifact not found")
        ref = matches[0]
        media_type = self._layered_media_type(ref.path)
        if media_type is None:
            raise NotFoundError("layered artifact not found")
        return self._blobs.read(ref), media_type

    def export(self, export_id: str) -> ExportManifestV1:
        manifest, _ = self._exports.read_verified(export_id)
        pages = tuple(
            ExportPageV1(
                page_id=page.page_id,
                page_number=page.page_number,
                members=tuple(
                    ExportMemberDescriptorV1(
                        kind=member.kind,
                        media_type=member.media_type,
                        sha256=member.sha256,
                        size_bytes=member.size_bytes,
                    )
                    for member in page.members
                ),
                drafts=tuple(
                    {
                        "panel_id": str(item.panel_id),
                        "draft_id": str(item.draft_id),
                        "sha256": item.sha256,
                    }
                    for item in page.drafts
                ),
            )
            for page in manifest.pages
        )
        return ExportManifestV1(
            export_id=export_id,
            structural_manifest_id=manifest.structural_manifest_id,
            base_revision_id=manifest.base_revision_id,
            visual_revision_id=manifest.visual_revision_id,
            pages=pages,
        )

    def export_member(self, export_id: str, page_id: UUID, kind: str) -> tuple[bytes, str, str]:
        manifest, _ = self._exports.read_verified(export_id)
        page = next((item for item in manifest.pages if item.page_id == page_id), None)
        if page is None:
            raise NotFoundError("export page not found")
        member = next((item for item in page.members if item.kind == kind), None)
        if member is None:
            raise NotFoundError("export member not found")
        data = self._exports.read_member(page_id, member)
        return data, member.media_type, member.sha256

    def export_page_map(self, export_id: str, page_id: UUID) -> PageLayerMapV1:
        manifest, _ = self._exports.read_verified(export_id)
        page = next((item for item in manifest.pages if item.page_id == page_id), None)
        if page is None:
            raise NotFoundError("export page not found")
        member = next((item for item in page.members if item.kind == "layers"), None)
        if member is None:
            raise NotFoundError("export layer map not found")
        return self._exports.read_page_map(page_id, member)

    def concept_runs(self, chapter_id: UUID) -> ConceptRunListV1:
        repository = WorkflowRuntimeRepository(self._workspace.root)
        try:
            requests = repository.list_run_requests()
        except NotFoundError:
            requests = ()
        runs: list[ConceptRunSummaryV1] = []
        for request in requests:
            if request.chapter_id != chapter_id or request.concept is None:
                continue
            round_number = 0
            with repository.open_concept_read() as concepts:
                for candidate_round in (2, 1, 0):
                    published = concepts.get_round(request.run_id, candidate_round, "candidates")
                    if published is not None:
                        round_number = candidate_round
                        break
            runs.append(
                ConceptRunSummaryV1(
                    run_id=request.run_id,
                    chapter_id=request.chapter_id,
                    round=round_number,
                    status="registered",
                    gate="closed",
                )
            )
        return ConceptRunListV1(runs=tuple(runs))

    def concept_round(self, run_id: UUID, round_number: int) -> ConceptRoundV1:
        repository = WorkflowRuntimeRepository(self._workspace.root)
        with repository.open_concept_read() as store:
            published = store.get_round(run_id, round_number, "candidates")
            if published is None or not isinstance(published.package, CandidatePackageV1):
                raise NotFoundError("concept round not found")
            package = published.package
        chapter_id = self._chapter_for_run(run_id)
        return self._concept_round_view(run_id, chapter_id, round_number, package)

    def concept_media(
        self, run_id: UUID, round_number: int, asset_id: UUID, version: int
    ) -> tuple[bytes, str]:
        repository = WorkflowRuntimeRepository(self._workspace.root)
        with repository.open_concept_read() as store:
            published = store.get_round(run_id, round_number, "candidates")
            if published is None or not isinstance(published.package, CandidatePackageV1):
                raise NotFoundError("concept media package not found")
            package = published.package
            asset = next(
                (item for item in package.assets if (item.id, item.version) == (asset_id, version)),
                None,
            )
            if asset is None:
                raise NotFoundError("concept media asset not found")
            data = self._blobs.read_concept_blob(asset.blob)
        return data, "image/png"

    def review_runs(self, chapter_id: UUID) -> ReviewRunListV1:
        repository = RevisionReviewRepository(self._workspace)
        runs: list[ReviewRunSummaryV1] = []
        for run_id in repository.run_ids():
            run = repository.get_run(run_id)
            if run is None or run.chapter_id != chapter_id:
                continue
            round_record = repository.get_round(run_id, 0)
            runs.append(
                ReviewRunSummaryV1(
                    run_id=run.run_id,
                    chapter_id=run.chapter_id,
                    status=run.status,
                    target_kind=run.target.kind,
                    round=0 if round_record is None else round_record.round,
                    review_id=None if round_record is None else round_record.review_id,
                    candidate_id=None if round_record is None else round_record.candidate_id,
                )
            )
        return ReviewRunListV1(runs=tuple(runs))

    def review_run(self, run_id: UUID) -> ReviewRunDetailV1:
        repository = RevisionReviewRepository(self._workspace)
        run = repository.require_run(run_id)
        round_record = self._latest_round(repository, run_id)
        preview_members: list[dict[str, str]] = []
        candidate_digest = None
        if round_record is not None:
            candidate_digest = round_record.candidate_digest
            candidate = repository.get_candidate(round_record.candidate_id)
            if candidate is not None:
                manifest, _ = candidate
                preview_members = [
                    {
                        "member_id": member.member_id,
                        "media_type": member.media_type,
                        "sha256": member.sha256,
                    }
                    for member in manifest.members
                    if member.media_type == "image/png" and member.kind in {"preview", "png"}
                ]
        interrupt_id, gate = self._review_gate(run_id, run.status, round_record)
        return ReviewRunDetailV1(
            run_id=run.run_id,
            chapter_id=run.chapter_id,
            status=run.status,
            target_kind=run.target.kind,
            round=0 if round_record is None else round_record.round,
            review_id=None if round_record is None else round_record.review_id,
            interrupt_id=interrupt_id,
            candidate_id=None if round_record is None else round_record.candidate_id,
            candidate_digest=candidate_digest,
            gate=gate,
            preview_members=tuple(preview_members),
        )

    def variants(
        self, revision_id: UUID, page_id: UUID, panel_id: UUID
    ) -> tuple[dict[str, object], ...]:
        self._find_page(self._store.load_project_revision(revision_id), page_id)
        target_panel_id = panel_id
        bound = self._bound_page(revision_id, page_id)
        if bound is not None:
            mapping = next(
                (item for item in bound.page.panels if item.creative_panel_id == panel_id),
                None,
            )
            if mapping is not None:
                target_panel_id = mapping.structural_panel_id
        store = SQLiteRenderJobStore(self._workspace)
        rows = store.list_published_for_panel(self.project_id, target_panel_id)
        return tuple(
            {
                "draft_id": str(job.draft_id),
                "state": job.state,
                "panel_id": str(panel_id),
                "media_id": job.media_sha256,
                "expected_head": None if job.expected_head is None else str(job.expected_head),
                "compatible": job.expected_head == self._store.head_revision_id(),
            }
            for job in rows
        )

    def render_draft_member(self, draft_id: UUID, media_id: str) -> tuple[bytes, str]:
        store = SQLiteRenderJobStore(self._workspace)
        job = store.get(draft_id)
        if job is None or job.state != "published":
            raise NotFoundError("published render draft was not found")
        if job.project_id != self.project_id:
            raise NotFoundError("published render draft was not found")
        data = FilesystemRenderArtifactStore(self._workspace).read_published_media(job, media_id)
        return data, "image/png"

    # -- helpers ---------------------------------------------------------

    def _page_view(
        self,
        revision_id: UUID,
        revision: ProjectRevision,
        chapter: Chapter,
        page: Page,
        page_number: int,
        head: UUID,
        compatible: bool,
    ) -> PageViewV1:
        bound = self._bound_page(revision_id, page.id)
        editor_page = next(
            (item for item in revision.editor_map.pages if item.page_id == page.id),
            None,
        )
        working = None
        if editor_page is not None and editor_page.working is not None:
            working = WorkingRefV1(
                path=editor_page.working.path,
                artist_revision_id=editor_page.working.artist_revision_id,
                layer_count=len(editor_page.working.layers),
            )
        return PageViewV1(
            project_id=revision.project.id,
            chapter_id=chapter.id,
            page_id=page.id,
            page_number=page_number,
            requested_revision_id=revision_id,
            structural_base_revision_id=revision_id,
            current_head_revision_id=head,
            compatible=compatible,
            reading_order=page.reading_order.panel_ids,
            canvas=(
                None
                if page.canvas is None
                else {
                    "width_px": page.canvas.width_px,
                    "height_px": page.canvas.height_px,
                }
            ),
            bound=bound is not None,
            structural_manifest_id=(
                None if bound is None else bound.chapter.structural_manifest_id
            ),
            structural_page_id=None if bound is None else bound.page.structural_page_id,
            layout_sha256=None if bound is None else self._layout_sha256(bound),
            bindings_digest=None if self._bindings is None else self._bindings.digest,
            initial_export_id=None if bound is None else bound.initial_export_id,
            working=working,
        )

    def _panel_view(
        self,
        project_id: UUID,
        chapter: Chapter,
        page_id: UUID,
        panel: Panel,
        index: int,
        bound: BoundPage | None,
    ) -> PanelViewV1:
        mapping = None
        if bound is not None:
            mapping = next(
                (item for item in bound.page.panels if item.creative_panel_id == panel.id),
                None,
            )
        return PanelViewV1(
            project_id=project_id,
            chapter_id=chapter.id,
            page_id=page_id,
            panel_id=panel.id,
            structural_panel_id=None if mapping is None else mapping.structural_panel_id,
            intent=panel.intent,
            reading_order=index,
            geometry=(
                None
                if panel.geometry is None
                else {
                    "x_px": panel.geometry.x_px,
                    "y_px": panel.geometry.y_px,
                    "width_px": panel.geometry.width_px,
                    "height_px": panel.geometry.height_px,
                    "z_index": panel.geometry.z_index,
                }
            ),
            camera=(
                None
                if panel.camera is None
                else {
                    "framing": panel.camera.framing,
                    "angle": panel.camera.angle,
                    "movement": panel.camera.movement,
                }
            ),
            dialogue_ids=tuple(line.id for line in panel.dialogue),
            sfx_ids=tuple(item.id for item in panel.sfx),
            bound=mapping is not None,
        )

    def _find_page(self, revision: ProjectRevision, page_id: UUID) -> tuple[Chapter, Page]:
        for chapter in revision.project.chapters:
            for page in chapter.pages:
                if page.id == page_id:
                    return chapter, page
        raise NotFoundError("page not found")

    def _bound_page(self, revision_id: UUID, page_id: UUID) -> BoundPage | None:
        if self._bindings is None:
            return None
        binding_revision = self._bindings.bindings.creative_revision_id
        if revision_id != binding_revision:
            requested = self._store.load_project_revision(revision_id)
            binding = self._store.load_project_revision(binding_revision)
            if not self._editor_only_path(binding_revision, revision_id, binding):
                return None
            if encode_project(requested.project) != encode_project(binding.project):
                return None
        return self._bindings.page(page_id)

    def _layout_sha256(self, bound: BoundPage) -> str | None:
        try:
            manifest = self._structural.read_manifest(bound.chapter.structural_manifest_id)
        except (NotFoundError, StorageError):
            return None
        reference = next(
            (page for page in manifest.pages if page.page_id == bound.page.structural_page_id),
            None,
        )
        return None if reference is None else reference.layout_sha256

    def _editor_only_path(
        self, ancestor_id: UUID, descendant_id: UUID, ancestor: ProjectRevision
    ) -> bool:
        if ancestor_id == descendant_id:
            return True
        current: UUID | None = descendant_id
        seen: set[UUID] = set()
        chain: list[ProjectRevision] = []
        for _ in range(_MAX_ANCESTRY_HOPS):
            if current is None or current in seen:
                return False
            seen.add(current)
            revision = self._store.load_project_revision(current)
            chain.append(revision)
            if current == ancestor_id:
                break
            current = revision.manifest.parent_revision_id
        else:
            return False
        for revision in chain[:-1]:
            manifest = revision.manifest
            if not isinstance(manifest, Revision) or manifest.origin != "artist":
                return False
            if manifest.reviews:
                return False
            if encode_project(revision.project) != encode_project(ancestor.project):
                return False
            if self._normalized_assets(revision.assets, ancestor_id) != self._normalized_assets(
                ancestor.assets, ancestor_id
            ):
                return False
        return True

    @staticmethod
    def _normalized_assets(assets: AssetManifest, revision_id: UUID) -> bytes:
        payload = assets.model_dump(mode="json")
        payload["revision_id"] = str(revision_id)
        return json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")

    @staticmethod
    def _layered_media_type(path: str) -> str | None:
        from pathlib import PurePosixPath

        pure = PurePosixPath(path)
        if pure.parent.as_posix() != "pages/layered":
            return None
        if pure.suffix == ".ora":
            return "image/openraster"
        if pure.suffix == ".svg":
            return "image/svg+xml"
        return None

    def _approved_blob_ids(self, revision: ProjectRevision) -> set[UUID]:
        bible = revision.assets.visual_bible
        approvals = {(item.id, item.version): item for item in bible.approvals}
        variants = {(item.id, item.version): item for item in bible.variants}
        concepts = {(item.id, item.version): item for item in revision.assets.concepts}
        blobs: set[UUID] = set()
        for entry in bible.entries:
            if entry.status != "approved" or entry.approval is None:
                continue
            approval = approvals.get((entry.approval.id, entry.approval.version))
            if approval is None or approval.decision != "approved":
                continue
            variant = variants.get((approval.variant.id, approval.variant.version))
            if variant is None:
                continue
            for asset_ref in variant.concept_assets:
                asset = concepts.get((asset_ref.id, asset_ref.version))
                if asset is not None:
                    blobs.add(asset.blob.blob_id)
        return blobs

    def _variant_sheets(
        self,
        variant: DesignVariant,
        assets: dict[tuple[UUID, int], ConceptAsset],
    ) -> tuple[VisualBibleSheetV1, ...]:
        rows: list[VisualBibleSheetV1] = []
        references: tuple[tuple[str, VersionRef, str], ...] = tuple(
            (sheet.kind, sheet.asset, sheet.kind) for sheet in variant.sheets
        )
        if not references:
            references = tuple(
                ("concept", asset_ref, "concept") for asset_ref in variant.concept_assets
            )
        for kind, ref, tag_kind in references:
            asset = assets.get((ref.id, ref.version))
            if asset is None:
                continue
            try:
                data = self._blobs.read_concept_blob(asset.blob)
            except NemuError:
                continue
            rows.append(
                VisualBibleSheetV1(
                    kind=kind,
                    asset_id=ref.id,
                    asset_version=ref.version,
                    blob_id=asset.blob.blob_id,
                    sha256=asset.blob.sha256,
                    size_bytes=len(data),
                    media_type="image/png",
                    tag_id=self._sheet_tag(ref, tag_kind),
                )
            )
        return tuple(rows)

    @staticmethod
    def _sheet_tag(ref: VersionRef, kind: str) -> UUID:
        return UUID(
            hashlib.sha256(
                f"nemu:visual-bible-sheet:{ref.id}:{ref.version}:{kind}".encode()
            ).hexdigest()[:32]
        )

    def _chapter_for_run(self, run_id: UUID) -> UUID:
        repository = WorkflowRuntimeRepository(self._workspace.root)
        try:
            requests = repository.list_run_requests()
        except NotFoundError:
            raise NotFoundError("concept run not found") from None
        for request in requests:
            if request.run_id == run_id:
                return request.chapter_id
        raise NotFoundError("concept run not found")

    def _concept_round_view(
        self,
        run_id: UUID,
        chapter_id: UUID,
        round_number: int,
        package: CandidatePackageV1,
    ) -> ConceptRoundV1:
        prompt = self._concept_gate(run_id, round_number)
        assets = {(item.id, item.version): item for item in package.assets}
        media = {(item.asset.id, item.asset.version): item for item in package.media}
        variants = {(item.id, item.version): item for item in package.variants}
        alternatives = {item.key: item for item in package.alternatives}
        candidates: list[ConceptCandidateV1] = []
        for candidate in package.candidates:
            variant = variants.get((candidate.variant.id, candidate.variant.version))
            if variant is None:
                continue
            alternative = alternatives.get(candidate.alternative_key)
            sheets: list[ConceptSheetV1] = []
            for sheet_ref in variant.sheets:
                asset = assets.get((sheet_ref.asset.id, sheet_ref.asset.version))
                metadata = media.get((sheet_ref.asset.id, sheet_ref.asset.version))
                if asset is None:
                    continue
                sheets.append(
                    ConceptSheetV1(
                        kind=sheet_ref.kind,
                        asset_id=asset.id,
                        asset_version=asset.version,
                        blob_id=asset.blob.blob_id,
                        sha256=asset.blob.sha256,
                        size_bytes=0 if metadata is None else metadata.size_bytes,
                        media_type="image/png",
                        tag_id=self._sheet_tag(sheet_ref.asset, sheet_ref.kind),
                    )
                )
            candidates.append(
                ConceptCandidateV1(
                    alternative_key=candidate.alternative_key,
                    candidate_id=candidate.ref.id,
                    candidate_version=candidate.ref.version,
                    variant_id=variant.id,
                    variant_version=variant.version,
                    label=variant.label,
                    description=(variant.label if alternative is None else alternative.description),
                    sheets=tuple(sheets),
                )
            )
        gate: Literal["active", "closed", "unavailable"] = "unavailable"
        interrupt_id = None
        expected_head = self._store.head_revision_id() or self.project_id
        expected_entry = None
        if prompt is not None:
            gate = "active" if prompt.round == round_number else "closed"
            if gate == "active":
                interrupt_id = prompt.interrupt_id
            expected_head = prompt.expected_head
            expected_entry = prompt.expected_entry
        return ConceptRoundV1(
            project_id=self.project_id,
            chapter_id=chapter_id,
            run_id=run_id,
            round=round_number,
            review_id=(
                self._concept_review_id(run_id, round_number)
                if prompt is None
                else prompt.review_id
            ),
            interrupt_id=interrupt_id,
            expected_head=expected_head,
            expected_entry_id=None if expected_entry is None else expected_entry.id,
            expected_entry_version=None if expected_entry is None else expected_entry.version,
            gate=gate,
            candidates=tuple(candidates),
            constraints=tuple(package.brief.constraints),
            advisory_notes=(
                tuple(item.text for item in package.brief.design.uncertainties)
                if package.brief.design is not None
                else ()
            ),
        )

    def _concept_review_id(self, run_id: UUID, round_number: int) -> UUID:
        del round_number
        return UUID(hashlib.sha256(f"nemu:concept-review:{run_id}".encode()).hexdigest()[:32])

    def _concept_gate(self, run_id: UUID, round_number: int) -> Any:
        paths = WorkflowRuntimeRepository(self._workspace.root).paths
        if not paths.checkpoints.is_file():
            return None
        try:
            from nemu_graph.transport.workflow_runtime import open_workflow_service

            status = open_workflow_service(self._workspace.root).status(run_id)
        except NemuError:
            return None
        prompt = status.concept_review
        if prompt is not None and prompt.round == round_number:
            return prompt
        return None

    def _review_gate(
        self, run_id: UUID, status: str, round_record: Any
    ) -> tuple[str | None, Literal["active", "closed", "unavailable"]]:
        if status != "interrupted" or round_record is None:
            return None, "closed"
        try:
            from nemu_graph.transport.workflow_runtime import review_status

            snapshot = review_status(self._workspace.root, run_id)
        except NemuError:
            return None, "unavailable"
        return snapshot.active_interrupt_id, "active"

    @staticmethod
    def _latest_round(repository: RevisionReviewRepository, run_id: UUID) -> Any:
        for number in (2, 1, 0):
            record = repository.get_round(run_id, number)
            if record is not None:
                return record
        return None


__all__ = ["LocalApiReads", "ResolvedScope"]
