"""Verified resolution of exact render inputs from published project artifacts.

This module owns all reads needed to prepare a panel or concept render request.
It never accepts an arbitrary path, never mutates creative data and never
performs network access.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn
from uuid import UUID

import httpx

from nemu_graph.domain.assets import ConceptAsset, ReferenceAsset
from nemu_graph.domain.concepts import (
    ConceptPlanningSeedV1,
    ConceptReferenceV1,
    active_entries,
    resolve_dependency,
    version_key,
)
from nemu_graph.domain.page_composition import (
    PageApprovedAssetV1,
    PageApprovedReferenceV1,
)
from nemu_graph.domain.panel_direction import (
    DirectionAssetPinV1,
    PageDirectionV1,
)
from nemu_graph.domain.project_codec import encode_json
from nemu_graph.domain.render_drafts import (
    ArtFrameV1,
    ConceptRenderSourceV1,
    ConceptRenderTargetV1,
    PanelRenderTargetV1,
    PreparedRenderInputV1,
    RenderJobV1,
    RenderManifestV1,
    RenderParametersV1,
    RenderProvenanceV1,
    RenderReferenceV1,
    selector_fingerprint,
    target_key,
    value_digest,
)
from nemu_graph.domain.render_recipes import (
    MANGA_COMPOSITION_RECIPE_ID,
    MANGA_STORYBOARD_V2_RECIPE_ID,
)
from nemu_graph.domain.revision_bundle import ProjectRevision
from nemu_graph.domain.values import VersionRef
from nemu_graph.domain.visual_bible import ConceptBrief, DesignApproval, DesignVariant
from nemu_graph.errors import (
    CompositionRequiredError,
    InvalidDataError,
    NotFoundError,
    StorageError,
    WorkflowConflictError,
)
from nemu_graph.generation.models import ConceptReferencePackageV1
from nemu_graph.integrations.panel_prompt import (
    PANEL_PROMPT_TEMPLATE_VERSION,
    assemble_comfyui_panel_prompt_fragments,
    selected_design_references,
)
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.render_artifacts import FilesystemRenderArtifactStore
from nemu_graph.repositories.render_jobs import SQLiteRenderJobStore
from nemu_graph.repositories.render_recipes import RenderRecipeRepository
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.services.composition_plans import composition_prompt_fragments
from nemu_graph.services.concept_media import verify_concept_references
from nemu_graph.services.ports import RenderJobBackend
from nemu_graph.services.render_inputs import (
    CONCEPT_PROJECTION_VERSION,
    FIXED_CONCEPT_NEGATIVE,
    applicable_reference_pins,
    assert_prompt_is_clean,
    bounded_prompt,
    concept_prompt_parts,
    continuity_fragments,
    lettering_payloads,
    prompt_digest,
    screen_fragments,
    selected_capture,
)
from nemu_graph.services.render_jobs import RenderJobCoordinator
from nemu_graph.settings import Settings, load_settings
from nemu_graph.transport.composition_runtime import (
    ApprovedComposition,
    composition_guide_reference,
    load_render_composition,
    read_guide_bytes,
)

_LOGGER = logging.getLogger("nemu_graph.transport.render_runtime")


@dataclass(frozen=True, slots=True)
class RenderStartOptions:
    draft_id: UUID
    target: PanelRenderTargetV1 | ConceptRenderTargetV1
    recipe_id: str
    model: str
    model_version: str
    seed: int
    width: int
    height: int
    parent_draft_id: UUID | None = None
    composition_id: str | None = None
    denoise_permille: int | None = None


@dataclass(frozen=True, slots=True)
class PlannedConceptBriefLookup:
    package_id: str
    brief_id: UUID
    brief_version: int
    round: int
    sheet_kinds: tuple[str, ...]


def _load_revision(root: Path, revision_id: UUID) -> ProjectRevision:
    workspace = Workspace(root)
    store = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
    return store.load_project_revision(revision_id)


def _parameters(options: RenderStartOptions) -> RenderParametersV1:
    return RenderParametersV1(
        seed=options.seed,
        width=options.width,
        height=options.height,
        model=options.model,
        model_version=options.model_version,
        recipe_id=options.recipe_id,
        recipe_version=1,
        denoise_permille=options.denoise_permille,
    )


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _reference_from_pin(
    pin: DirectionAssetPinV1,
    entry: VersionRef,
    approval: VersionRef,
    variant: VersionRef,
) -> RenderReferenceV1:
    return RenderReferenceV1(
        asset=pin.asset,
        blob_id=pin.blob_id,
        sha256=pin.blob_sha256,
        entry=entry,
        approval=approval,
        variant=variant,
    )


def _verified_render_references(
    page: PageDirectionV1,
    panel_id: UUID,
    revision: ProjectRevision,
    workspace: Workspace,
) -> tuple[RenderReferenceV1, ...]:
    prompt_references = selected_design_references(page, panel_id)
    concept_refs: list[ConceptReferenceV1] = []
    for reference in prompt_references:
        for pin in reference.assets:
            concept_refs.append(
                ConceptReferenceV1(
                    role="approved_design",
                    asset=pin.asset,
                    blob_id=pin.blob_id,
                    sha256=pin.blob_sha256,
                    entry=reference.entry,
                    approval=reference.approval,
                )
            )
    try:
        verify_concept_references(
            ConceptReferencePackageV1(items=tuple(concept_refs)),
            revision.assets,
            FilesystemArtifactStore(workspace),
        )
    except (InvalidDataError, StorageError):
        raise StorageError("panel render references are not verified") from None
    return _ordered(
        [
            _reference_from_pin(pin, reference.entry, reference.approval, reference.variant)
            for reference in prompt_references
            for pin in reference.assets
        ]
    )


def approved_reference_provenance(
    page: PageDirectionV1,
    panel_id: UUID,
    revision: ProjectRevision,
) -> tuple[PageApprovedReferenceV1, ...]:
    """Verify each selected design pin against the pinned visual revision."""

    bible = revision.assets.visual_bible
    provenance: list[PageApprovedReferenceV1] = []
    for reference in selected_design_references(page, panel_id):
        entry = next(
            (
                item
                for item in bible.entries
                if (item.id, item.version) == (reference.entry.id, reference.entry.version)
            ),
            None,
        )
        if entry is None:
            raise StorageError("approved reference is not in the pinned revision")
        try:
            _, applicable = resolve_dependency(revision.assets, entry.subject)
        except ValueError:
            raise StorageError("approved reference does not resolve") from None
        if applicable is None:
            raise StorageError("approved reference has no applicable design")
        if (
            applicable.applicable_entry != reference.entry
            or applicable.approval != reference.approval
            or applicable.variant != reference.variant
        ):
            raise StorageError("approved reference identity is inconsistent")
        media = tuple(
            PageApprovedAssetV1(asset=item.asset, blob_id=item.blob_id, sha256=item.sha256)
            for item in applicable.media
        )
        pinned = tuple(
            PageApprovedAssetV1(asset=pin.asset, blob_id=pin.blob_id, sha256=pin.blob_sha256)
            for pin in reference.assets
        )
        if media != pinned:
            raise StorageError("approved reference media is inconsistent")
        provenance.append(
            PageApprovedReferenceV1(
                panel_id=panel_id,
                kind=reference.kind,
                subject_id=None if entry.subject.ref is None else entry.subject.ref.id,
                entry=reference.entry,
                approval=reference.approval,
                variant=reference.variant,
                digest=reference.digest,
                assets=pinned,
            )
        )
    return tuple(provenance)


def prepare_panel_render(
    project_root: Path,
    options: RenderStartOptions,
    target: PanelRenderTargetV1,
) -> PreparedRenderInputV1:
    workspace = Workspace(project_root)
    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open_direction_read() as store:
        published = store.get_by_id(target.direction_id)
        if published.direction_id != target.direction_id:
            raise StorageError("direction digest does not match its request")
        page_ref = next(
            (item for item in published.manifest.pages if item.page_number == target.page_number),
            None,
        )
        if page_ref is None:
            raise NotFoundError("direction page not found")
        seed = store.get_seed(
            published.run_id,
            target.page_number,
            expected_sha256=page_ref.seed_sha256,
        )
        page = published.page(target.page_number)
    manifest = published.manifest
    if (
        page.project_id != manifest.project_id
        or page.chapter_id != manifest.chapter_id
        or page.base_revision_id != manifest.base_revision_id
        or page.visual_revision_id != seed.visual_revision_id
        or page.story_plan_id != seed.story_plan_id
        or page.continuity_id != seed.continuity_id
        or seed.page_number != target.page_number
        or seed.project_id != page.project_id
        or seed.chapter_id != page.chapter_id
        or seed.base_revision_id != page.base_revision_id
    ):
        raise StorageError("direction page provenance is inconsistent")
    panel = next((item for item in page.panels if item.id == target.panel_id), None)
    if panel is None:
        raise NotFoundError("render panel is not part of the direction page")

    structural = StructuralExportRepository(workspace)
    structural_manifest = structural.read_manifest(target.structural_manifest_id)
    layout = structural.read_page_layout(target.structural_manifest_id, target.page_number)
    if (
        structural_manifest.project_id != page.project_id
        or structural_manifest.chapter_id != page.chapter_id
        or structural_manifest.direction_id != target.direction_id
        or structural_manifest.base_revision_id != page.base_revision_id
        or layout.project_id != page.project_id
        or layout.chapter_id != page.chapter_id
    ):
        raise StorageError("structural manifest does not match the direction")
    layout_panel = next((item for item in layout.panels if item.panel_id == panel.id), None)
    if layout_panel is None:
        raise StorageError("structural layout does not contain the render panel")
    if layout_panel.beat_ids != panel.beat_ids:
        raise StorageError("structural layout panel beats are inconsistent")
    layout_sha256 = structural_manifest.pages[target.page_number - 1].layout_sha256

    snapshot = selected_capture(page, panel)

    approved: ApprovedComposition | None = None
    if options.composition_id is not None:
        if options.recipe_id != MANGA_COMPOSITION_RECIPE_ID:
            raise InvalidDataError("composition requires the composition recipe")
        if options.denoise_permille is None:
            raise InvalidDataError("composition render requires an explicit denoise")
        approved = load_render_composition(
            workspace.root,
            options.composition_id,
            page=page,
            panel=panel,
            layout_panel=layout_panel,
            direction_id=target.direction_id,
            page_sha256=page_ref.page_sha256,
            seed_sha256=page_ref.seed_sha256,
            layout_sha256=layout_sha256,
        )
    elif options.recipe_id == MANGA_COMPOSITION_RECIPE_ID:
        raise CompositionRequiredError()

    prompt_recipe = MANGA_STORYBOARD_V2_RECIPE_ID if approved is not None else options.recipe_id
    positive_fragments, negative_fragments, _references = assemble_comfyui_panel_prompt_fragments(
        page, panel.id, recipe_id=prompt_recipe
    )
    if approved is not None:
        positive_fragments = (
            *positive_fragments,
            *composition_prompt_fragments(approved.composition),
        )
    payloads = lettering_payloads(seed)
    if prompt_recipe == MANGA_STORYBOARD_V2_RECIPE_ID:
        # v2 condenses direction prose into clauses. Screen the unsplit source
        # first so a verbatim lettering payload cannot be fragmented past the
        # assembly-time screen and leak into the prompt.
        for source in (panel.action_focus, panel.emotional_intent):
            if not screen_fragments((source,), payloads):
                raise InvalidDataError("render prompt repeats source lettering")
    positive_parts = screen_fragments(positive_fragments, payloads)
    negative_parts = screen_fragments(negative_fragments, payloads)
    if snapshot is not None:
        positive_parts = (
            *positive_parts,
            *screen_fragments(continuity_fragments(snapshot), payloads),
        )
    positive = ", ".join(positive_parts)
    negative = ", ".join(negative_parts)
    assert_prompt_is_clean(positive, payloads)
    assert_prompt_is_clean(negative, payloads)
    bounded_prompt(positive, negative)

    revision = _load_revision(workspace.root, page.visual_revision_id)
    references = _verified_render_references(page, panel.id, revision, workspace)
    if approved is not None:
        references = _ordered([*references, composition_guide_reference(approved.composition)])

    frame = ArtFrameV1(
        x=layout_panel.art.x,
        y=layout_panel.art.y,
        width=layout_panel.art.width,
        height=layout_panel.art.height,
    )
    source_material = (
        f"{target.direction_id}:{page_ref.page_sha256}:{page_ref.seed_sha256}:"
        f"{target.structural_manifest_id}:{layout.page_id}"
    )
    if approved is not None:
        source_material = (
            f"{source_material}:{approved.composition_id}:{approved.composition.guide.sha256}"
        )
    provenance = RenderProvenanceV1(
        target_kind="panel",
        project_id=page.project_id,
        chapter_id=page.chapter_id,
        visual_revision_id=page.visual_revision_id,
        direction_id=target.direction_id,
        page_sha256=page_ref.page_sha256,
        seed_sha256=page_ref.seed_sha256,
        continuity_id=page.continuity_id,
        structural_manifest_id=target.structural_manifest_id,
        layout_sha256=layout_sha256,
        source_sha256=_sha256(source_material),
        prompt_sha256=prompt_digest(positive, negative),
        logical_target=target_key(target),
        panel_art_frame=frame,
        composition_id=None if approved is None else approved.composition_id,
        composition_guide_sha256=(None if approved is None else approved.composition.guide.sha256),
        composition_plan_sha256=None if approved is None else approved.composition_id,
        assembler_version=PANEL_PROMPT_TEMPLATE_VERSION,
    )
    _LOGGER.debug(
        "render input verified",
        extra={
            "event": "render_input_verified",
            "target_kind": "panel",
            "project_id": str(page.project_id),
            "artifact_id": target.direction_id,
            "revision_id": str(page.visual_revision_id),
        },
    )
    return PreparedRenderInputV1(
        target=target,
        parameters=_parameters(options),
        positive=positive,
        negative=negative,
        references=references,
        provenance=provenance,
    )


def prepare_concept_render(
    project_root: Path,
    options: RenderStartOptions,
    target: ConceptRenderTargetV1,
) -> PreparedRenderInputV1:
    workspace = Workspace(project_root)
    source = target.source
    references: tuple[RenderReferenceV1, ...]
    if source.visual_revision_id is not None:
        revision = _load_revision(workspace.root, source.visual_revision_id)
        bible = revision.assets.visual_bible
        brief = next(
            (
                item
                for item in bible.briefs
                if item.id == target.brief_id and item.version == target.brief_version
            ),
            None,
        )
        if brief is None:
            raise NotFoundError("concept brief not found")
        _validate_sheet(brief, target.sheet)
        references = _published_references(brief, revision, workspace)
        provenance = RenderProvenanceV1(
            target_kind="concept",
            project_id=revision.project.id,
            visual_revision_id=source.visual_revision_id,
            brief_sha256=_brief_digest(brief),
            brief_id=brief.id,
            brief_version=brief.version,
            sheet=target.sheet,
            prompt_sha256="0" * 64,
            source_sha256=_sha256(
                f"{source.visual_revision_id}:{brief.id}:{brief.version}:"
                f"{revision.manifest.revision_id}"
            ),
            logical_target=target_key(target),
            projection_version=CONCEPT_PROJECTION_VERSION,
        )
    else:
        assert source.concept_run_id is not None
        assert source.round is not None
        assert source.planned_brief_package_id is not None
        repository = WorkflowRuntimeRepository(workspace.root)
        with repository.open_concept_read() as store:
            published = store.get_round(source.concept_run_id, source.round, "brief")
            if published is None:
                raise NotFoundError("planned concept brief is not ready")
            if published.package_id != source.planned_brief_package_id:
                raise WorkflowConflictError("planned concept brief package does not match")
            registration = store.get_seed(source.concept_run_id)
        package = published.package
        brief = getattr(package, "brief", None)
        if not isinstance(brief, ConceptBrief):
            raise StorageError("planned concept brief is invalid")
        if (brief.id, brief.version) != (target.brief_id, target.brief_version):
            raise WorkflowConflictError("planned concept brief identity does not match")
        _validate_sheet(brief, target.sheet)
        base = _load_revision(workspace.root, registration.seed.story_plan_base)
        references = _planned_references(registration.seed, base, workspace)
        provenance = RenderProvenanceV1(
            target_kind="concept",
            project_id=registration.seed.project_id,
            chapter_id=registration.seed.chapter_id,
            planned_brief_package_id=source.planned_brief_package_id,
            concept_run_id=source.concept_run_id,
            round=source.round,
            brief_sha256=_brief_digest(brief),
            brief_id=brief.id,
            brief_version=brief.version,
            sheet=target.sheet,
            prompt_sha256="0" * 64,
            source_sha256=_sha256(
                f"{source.concept_run_id}:{source.round}:{source.planned_brief_package_id}:"
                f"{registration.seed.input_sha256}"
            ),
            logical_target=target_key(target),
            projection_version=CONCEPT_PROJECTION_VERSION,
        )
        revision = base

    parts = concept_prompt_parts(brief, target.sheet)
    positive = ", ".join(part.strip() for part in parts if part.strip())
    if not positive:
        raise InvalidDataError("concept brief has no visual guidance")
    negative = FIXED_CONCEPT_NEGATIVE
    bounded_prompt(positive, negative)
    provenance = provenance.model_copy(update={"prompt_sha256": prompt_digest(positive, negative)})
    _LOGGER.debug(
        "render input verified",
        extra={
            "event": "render_input_verified",
            "target_kind": "concept",
            "project_id": str(provenance.project_id),
            "artifact_id": str(brief.id),
            "revision_id": None
            if provenance.visual_revision_id is None
            else str(provenance.visual_revision_id),
        },
    )
    return PreparedRenderInputV1(
        target=target,
        parameters=_parameters(options),
        positive=positive,
        negative=negative,
        references=references,
        provenance=provenance,
    )


def _validate_sheet(brief: ConceptBrief, sheet: str) -> None:
    if brief.design is None:
        if sheet != "general":
            raise InvalidDataError("legacy brief only supports the general sheet")
        return
    if sheet == "general" or sheet not in brief.design.sheet_kinds:
        raise InvalidDataError("render sheet does not match the concept brief")


def _brief_digest(brief: ConceptBrief) -> str:
    return hashlib.sha256(encode_json(brief)).hexdigest()


def _published_references(
    brief: ConceptBrief, revision: ProjectRevision, workspace: Workspace
) -> tuple[RenderReferenceV1, ...]:
    bible = revision.assets.visual_bible
    subject_key = (
        "project_style" if brief.subject is None else f"{brief.subject.kind}:{brief.subject.ref.id}"
    )
    approvals = {(item.id, item.version): item for item in bible.approvals}
    variants = {(item.id, item.version): item for item in bible.variants}
    concepts = {(item.id, item.version): item for item in revision.assets.concepts}
    items: list[RenderReferenceV1] = []
    brief_ref = VersionRef(id=brief.id, version=brief.version)
    for entry in active_entries(bible.entries):
        if entry.status != "approved" or entry.approval is None:
            continue
        entry_subject = (
            "project_style"
            if entry.subject.kind == "project_style"
            else f"{entry.subject.kind}:{entry.subject.ref.id}"
            if entry.subject.ref is not None
            else entry.subject.kind
        )
        if entry_subject != subject_key:
            continue
        approval: DesignApproval | None = approvals.get(version_key(entry.approval))
        if approval is None or approval.decision != "approved":
            continue
        variant: DesignVariant | None = variants.get(version_key(approval.variant))
        if variant is None or variant.brief != brief_ref:
            continue
        for asset_ref in variant.concept_assets:
            asset = concepts.get(version_key(asset_ref))
            if asset is None:
                raise StorageError("concept approval asset is missing")
            FilesystemArtifactStore(workspace).verify_catalog_blob(asset.blob)
            items.append(
                RenderReferenceV1(
                    asset=asset_ref,
                    blob_id=asset.blob.blob_id,
                    sha256=asset.blob.sha256,
                    entry=entry_ref(entry.id, entry.version),
                    approval=entry.approval,
                    variant=approval.variant,
                )
            )
    return _ordered(items)


def entry_ref(entity_id: UUID, version: int) -> VersionRef:
    return VersionRef(id=entity_id, version=version)


def _planned_references(
    seed: ConceptPlanningSeedV1, revision: ProjectRevision, workspace: Workspace
) -> tuple[RenderReferenceV1, ...]:
    items = applicable_reference_pins(seed.approved_references)
    refs: list[RenderReferenceV1] = []
    for item in items:
        asset = next(
            (
                concept
                for concept in _revision_assets(revision)
                if concept.id == item.asset.id and concept.version == item.asset.version
            ),
            None,
        )
        if asset is None:
            raise StorageError("planned concept reference asset is missing")
        FilesystemArtifactStore(workspace).verify_catalog_blob(asset.blob)
        if asset.blob.sha256 != item.sha256:
            raise StorageError("planned concept reference does not match its blob")
        refs.append(item)
    return _ordered(refs)


def _revision_assets(
    revision: ProjectRevision,
) -> tuple[ConceptAsset | ReferenceAsset, ...]:
    return (*revision.assets.concepts, *revision.assets.references)


def _ordered(items: list[RenderReferenceV1]) -> tuple[RenderReferenceV1, ...]:
    unique: dict[tuple[str, UUID, int], RenderReferenceV1] = {}
    for item in items:
        unique[(item.role, item.asset.id, item.asset.version)] = item
    return tuple(
        unique[key] for key in sorted(unique, key=lambda key: (key[0], str(key[1]), key[2]))
    )


def read_planned_concept_brief(
    project_root: Path,
    *,
    run_id: UUID,
    round: int,
) -> PlannedConceptBriefLookup:
    repository = WorkflowRuntimeRepository(Workspace(project_root).root)
    with repository.open_concept_read() as store:
        published = store.get_round(run_id, round, "brief")
        if published is None:
            raise NotFoundError("planned concept brief is not ready")
    package = published.package
    brief = getattr(package, "brief", None)
    if not isinstance(brief, ConceptBrief):
        raise StorageError("planned concept brief is invalid")
    if brief.design is None:
        kinds: tuple[str, ...] = ("general",)
    else:
        kinds = tuple(brief.design.sheet_kinds)
    return PlannedConceptBriefLookup(
        package_id=published.package_id,
        brief_id=brief.id,
        brief_version=brief.version,
        round=round,
        sheet_kinds=kinds,
    )


@dataclass(frozen=True, slots=True)
class RenderCommandResult:
    job: RenderJobV1
    manifest: RenderManifestV1 | None = None

    @property
    def published(self) -> bool:
        return self.job.state == "published"


class RenderCommandService:
    """Synchronous command surface over the durable render ledger."""

    def __init__(
        self,
        project_root: Path,
        settings: Settings | None = None,
        *,
        backend: RenderJobBackend | None = None,
        env_file: Path | None = None,
    ) -> None:
        self._root = project_root
        self._settings = settings
        self._env_file = env_file
        self._workspace = Workspace(project_root)
        self._store = SQLiteRenderJobStore(self._workspace)
        self._artifacts = FilesystemRenderArtifactStore(self._workspace)
        self._backend = backend
        self._owned_backend = backend is None
        self._client: httpx.AsyncClient | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def settings(self) -> Settings:
        if self._settings is None:
            self._settings = load_settings(self._env_file)
        return self._settings

    def _endpoint_digest(self) -> str:
        from nemu_graph.integrations.comfyui import endpoint_digest

        return endpoint_digest(self.settings.comfyui_base_url)

    def _coordinator(self) -> RenderJobCoordinator:
        backend = self._backend
        if backend is None:
            backend = self._build_backend()
            self._backend = backend
        return RenderJobCoordinator(
            self._store,
            backend,
            self._artifacts,
            total_wait_seconds=self.settings.render_total_wait_seconds,
            poll_interval_seconds=self.settings.render_poll_interval_seconds,
        )

    def _build_backend(self) -> RenderJobBackend:
        import httpx

        from nemu_graph.domain.assets import CatalogBlobRef
        from nemu_graph.integrations.comfyui import ComfyUIRenderBackend

        client = httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(
                self.settings.render_request_timeout_seconds,
                connect=self.settings.render_connect_timeout_seconds,
            ),
        )
        self._client = client
        artifacts = FilesystemArtifactStore(self._workspace)

        def read_reference(reference: RenderReferenceV1) -> bytes:
            if reference.role == "composition_guide":
                return read_guide_bytes(self._root, reference.sha256)
            return artifacts.read_catalog_blob(
                CatalogBlobRef(
                    blob_id=reference.blob_id,
                    path=f".nemu/assets/{reference.blob_id}.png",
                    sha256=reference.sha256,
                )
            )

        return ComfyUIRenderBackend(
            self.settings.comfyui_base_url,
            client=client,
            read_reference=read_reference,
            ws_connector=_websocket_connector(),
            connect_timeout=self.settings.render_connect_timeout_seconds,
            request_timeout=self.settings.render_request_timeout_seconds,
            poll_interval=self.settings.render_poll_interval_seconds,
            total_wait=self.settings.render_total_wait_seconds,
        )

    def _event_loop(self) -> asyncio.AbstractEventLoop:
        loop = self._loop
        if loop is None or loop.is_closed():
            loop = asyncio.new_event_loop()
            self._loop = loop
        return loop

    def _run[T](self, awaitable: Coroutine[Any, Any, T]) -> T:
        """Dispatch work on the service-owned loop, reusing it for cleanup."""

        return self._event_loop().run_until_complete(awaitable)

    def close(self) -> None:
        """Close the owned client and loop without masking an in-flight error.

        The AsyncClient binds its transports to the first loop that uses it. The
        command service therefore owns one loop for every dispatch and closes the
        client on that same loop. Cleanup failures are logged but never replace
        the exception that caused the caller to unwind.
        """

        client = self._client
        loop = self._loop
        self._client = None
        self._loop = None
        try:
            if client is not None:
                try:
                    self._run_on(loop, client.aclose())
                except Exception:
                    _LOGGER.warning(
                        "render client cleanup failed",
                        extra={"event": "render_cleanup_failed"},
                    )
            if loop is not None and not loop.is_closed():
                try:
                    loop.run_until_complete(loop.shutdown_asyncgens())
                except Exception:
                    pass
                try:
                    loop.close()
                except Exception:
                    pass
        finally:
            self._client = None
            self._loop = None

    @staticmethod
    def _run_on[T](
        loop: asyncio.AbstractEventLoop | None,
        awaitable: Coroutine[Any, Any, T],
    ) -> T:
        if loop is None or loop.is_closed():
            loop = asyncio.new_event_loop()
            try:
                return loop.run_until_complete(awaitable)
            finally:
                loop.close()
        return loop.run_until_complete(awaitable)

    def status(self, draft_id: UUID) -> RenderJobV1:
        job = self._store.get(draft_id)
        if job is None:
            raise NotFoundError("render draft not found")
        return job

    def media(self, draft_id: UUID, media_id: str) -> bytes:
        job = self.status(draft_id)
        return self._artifacts.read_published_media(job, media_id)

    def start(self, options: RenderStartOptions) -> RenderCommandResult:
        job = self._store.get(options.draft_id)
        if job is not None:
            expected = selector_fingerprint(
                target=options.target,
                recipe_id=options.recipe_id,
                model=options.model,
                model_version=options.model_version,
                seed=options.seed,
                width=options.width,
                height=options.height,
                parent_draft_id=options.parent_draft_id,
                denoise_permille=options.denoise_permille,
            )
            if job.selector_fingerprint != expected:
                raise WorkflowConflictError("render draft selectors conflict")
            return self._resume_existing(job)
        if self.settings.render_backend != "comfyui" and self._backend is None:
            from nemu_graph.errors import RenderUnavailableError

            raise RenderUnavailableError()
        prepared = self._prepare(options)
        recipe, _digest = RenderRecipeRepository(self._workspace).load(options.recipe_id)
        coordinator = self._coordinator()
        result = self._run(
            coordinator.start(
                prepared=prepared,
                recipe=recipe,
                draft_id=options.draft_id,
                prompt_id=self._prompt_for(options),
                parent_draft_id=options.parent_draft_id,
                endpoint_digest=_backend_endpoint_digest(self._backend, self.settings),
            )
        )
        return RenderCommandResult(result.job, result.manifest)

    def resume(self, draft_id: UUID) -> RenderCommandResult:
        job = self.status(draft_id)
        return self._resume_existing(job)

    def cancel(self, draft_id: UUID) -> RenderJobV1:
        job = self.status(draft_id)
        if job.state in {"published", "stale", "failed", "cancelled"}:
            return job
        job = self._store.request_cancel(draft_id)
        if job.state in {"published", "stale", "failed", "cancelled"}:
            return job
        if self.settings.render_backend != "comfyui" and self._backend is None:
            return job
        return self._run(self._coordinator().cancel(job))

    def _prepare(self, options: RenderStartOptions) -> PreparedRenderInputV1:
        target = options.target
        if isinstance(target, PanelRenderTargetV1):
            return prepare_panel_render(self._root, options, target)
        return prepare_concept_render(self._root, options, target)

    def _prompt_for(self, options: RenderStartOptions) -> UUID:
        from uuid import uuid5

        namespace = UUID("6f9619ff-8b86-d011-b42d-00cf4fc964ff")
        return uuid5(namespace, f"nemu-render-prompt:{options.draft_id}")

    def _resume_existing(self, job: RenderJobV1) -> RenderCommandResult:
        if job.state == "published":
            return RenderCommandResult(job, self._artifacts.read_published_manifest(job))
        if job.state == "output_ready":
            try:
                manifest = self._artifacts.verify_candidate(job)
            except StorageError:
                if self.settings.render_backend != "comfyui" and self._backend is None:
                    raise
                result = self._run(
                    self._coordinator().resume(
                        job=job,
                        prepared=None,
                        recipe=None,
                        endpoint_digest=_backend_endpoint_digest(self._backend, self.settings),
                    )
                )
                return RenderCommandResult(result.job, result.manifest)
            updated = self._store.publish(
                job.draft_id,
                expected_revision=job.revision,
                manifest_id=value_digest(manifest),
                media_sha256=manifest.png_sha256,
                expected_head=job.expected_head,
            )
            return RenderCommandResult(updated, manifest if updated.state == "published" else None)
        if job.state in {"published", "stale", "failed", "cancelled"}:
            return RenderCommandResult(job)
        prepared = None
        recipe = None
        if job.state == "prepared":
            if self.settings.render_backend != "comfyui" and self._backend is None:
                from nemu_graph.errors import RenderUnavailableError

                raise RenderUnavailableError()
            options = _options_from_job(job)
            prepared = self._prepare(options)
            recipe, _digest = RenderRecipeRepository(self._workspace).load(job.parameters.recipe_id)
        coordinator = self._coordinator()
        result = self._run(
            coordinator.resume(
                job=job,
                prepared=prepared,
                recipe=recipe,
                endpoint_digest=_backend_endpoint_digest(self._backend, self.settings),
            )
        )
        return RenderCommandResult(result.job, result.manifest)


def render_start(
    project_root: Path,
    options: RenderStartOptions,
    settings: Settings | None = None,
    *,
    backend: RenderJobBackend | None = None,
    env_file: Path | None = None,
) -> RenderCommandResult:
    service = RenderCommandService(project_root, settings, backend=backend, env_file=env_file)
    try:
        return service.start(options)
    finally:
        service.close()


def render_resume(
    project_root: Path,
    draft_id: UUID,
    settings: Settings | None = None,
    *,
    backend: RenderJobBackend | None = None,
    env_file: Path | None = None,
) -> RenderCommandResult:
    service = RenderCommandService(project_root, settings, backend=backend, env_file=env_file)
    try:
        return service.resume(draft_id)
    finally:
        service.close()


def render_status(project_root: Path, draft_id: UUID) -> RenderJobV1:
    return SQLiteRenderJobStore(Workspace(project_root)).get(draft_id) or _missing_draft()


def render_cancel(
    project_root: Path,
    draft_id: UUID,
    settings: Settings | None = None,
    *,
    backend: RenderJobBackend | None = None,
    env_file: Path | None = None,
) -> RenderJobV1:
    service = RenderCommandService(project_root, settings, backend=backend, env_file=env_file)
    try:
        return service.cancel(draft_id)
    finally:
        service.close()


def render_media(project_root: Path, draft_id: UUID, media_id: str) -> bytes:
    store = SQLiteRenderJobStore(Workspace(project_root))
    job = store.get(draft_id) or _missing_draft()
    return FilesystemRenderArtifactStore(Workspace(project_root)).read_published_media(
        job, media_id
    )


def _missing_draft() -> NoReturn:
    raise NotFoundError("render draft not found")


def _options_from_job(job: RenderJobV1) -> RenderStartOptions:
    params = job.parameters
    provenance = job.provenance
    target: PanelRenderTargetV1 | ConceptRenderTargetV1
    if provenance.target_kind == "panel":
        _, direction_id, page_text, panel_text = provenance.logical_target.split(":", 3)
        if provenance.structural_manifest_id is None:
            raise InvalidDataError("render draft provenance is incomplete")
        target = PanelRenderTargetV1(
            direction_id=direction_id,
            structural_manifest_id=provenance.structural_manifest_id,
            page_number=int(page_text),
            panel_id=UUID(panel_text),
        )
    else:
        if provenance.visual_revision_id is not None:
            source = ConceptRenderSourceV1(visual_revision_id=provenance.visual_revision_id)
        else:
            source = ConceptRenderSourceV1(
                concept_run_id=provenance.concept_run_id,
                round=provenance.round,
                planned_brief_package_id=provenance.planned_brief_package_id,
            )
        if (
            provenance.sheet is None
            or provenance.brief_id is None
            or provenance.brief_version is None
        ):
            raise InvalidDataError("render draft provenance is incomplete")
        target = ConceptRenderTargetV1(
            source=source,
            brief_id=provenance.brief_id,
            brief_version=provenance.brief_version,
            sheet=provenance.sheet,
        )
    return RenderStartOptions(
        draft_id=job.draft_id,
        target=target,
        recipe_id=params.recipe_id,
        model=params.model,
        model_version=params.model_version,
        seed=params.seed,
        width=params.width,
        height=params.height,
        parent_draft_id=job.parent_draft_id,
        composition_id=provenance.composition_id,
        denoise_permille=params.denoise_permille,
    )


def _backend_endpoint_digest(backend: RenderJobBackend | None, settings: Settings) -> str:
    if backend is not None:
        digest = getattr(backend, "endpoint_digest", None)
        if isinstance(digest, str):
            return digest
    from nemu_graph.integrations.comfyui import endpoint_digest

    return endpoint_digest(settings.comfyui_base_url)


def _websocket_connector() -> Callable[[str], Awaitable[Any]] | None:
    try:
        import websockets
    except ModuleNotFoundError:
        return None
    from nemu_graph.integrations.comfyui import MAX_WS_FRAME_BYTES

    async def connect(url: str) -> Any:
        return await websockets.connect(
            url,
            max_size=MAX_WS_FRAME_BYTES,
            compression=None,
        )

    return connect


__all__ = [
    "ConceptRenderSourceV1",
    "ConceptRenderTargetV1",
    "PanelRenderTargetV1",
    "PlannedConceptBriefLookup",
    "RenderCommandResult",
    "RenderCommandService",
    "RenderJobV1",
    "RenderManifestV1",
    "RenderStartOptions",
    "prepare_concept_render",
    "prepare_panel_render",
    "read_planned_concept_brief",
    "render_cancel",
    "render_media",
    "render_resume",
    "render_start",
    "render_status",
]
