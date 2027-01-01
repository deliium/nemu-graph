"""Verified composition proposal, guide, approval, and render authorization.

This module is the composition composition-root helper. It reads published
direction and structural artifacts, writes only derived composition records, and
never mutates creative revisions or render drafts.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from nemu_graph.domain.panel_composition import (
    CompositionApprovalV1,
    PanelCompositionV1,
    composition_digest,
    composition_reference_id,
)
from nemu_graph.domain.panel_direction import PageDirectionV1, PanelDirectionV1
from nemu_graph.domain.render_drafts import ArtFrameV1, RenderReferenceV1
from nemu_graph.domain.render_recipes import MANGA_COMPOSITION_RECIPE_ID
from nemu_graph.domain.structural_nemu import PanelLayoutV1
from nemu_graph.domain.values import VersionRef
from nemu_graph.errors import InvalidDataError, StorageError
from nemu_graph.repositories.composition_plans import CompositionPlanRepository
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.services.composition_plans import (
    approval_status,
    authorize_composition,
    build_composition,
    parse_composition_authoring,
    validate_composition_against_direction,
)

_MAX_INPUT_BYTES = 256 * 1024
_MAX_GUIDE_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class CompositionProposeOptions:
    direction_id: str
    structural_manifest_id: str
    page_number: int
    panel_id: UUID
    input_path: Path
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class CompositionSketchOptions(CompositionProposeOptions):
    guide_path: Path


@dataclass(frozen=True, slots=True)
class CompositionProposalResult:
    composition: PanelCompositionV1
    composition_id: str
    guide_sha256: str
    plan_path: str
    guide_path: str


@dataclass(frozen=True, slots=True)
class CompositionReadResult:
    composition: PanelCompositionV1
    composition_id: str
    approvals: tuple[CompositionApprovalV1, ...]


@dataclass(frozen=True, slots=True)
class ApprovedComposition:
    composition: PanelCompositionV1
    composition_id: str
    guide_bytes: bytes


@dataclass(frozen=True, slots=True)
class PinnedPanel:
    page: PageDirectionV1
    panel: PanelDirectionV1
    layout_panel: PanelLayoutV1
    page_sha256: str
    seed_sha256: str
    layout_sha256: str
    frame: ArtFrameV1


def _resolve_pinned_panel(
    project_root: Path,
    *,
    direction_id: str,
    structural_manifest_id: str,
    page_number: int,
    panel_id: UUID,
) -> PinnedPanel:
    workspace = Workspace(project_root)
    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open_direction_read() as store:
        published = store.get_by_id(direction_id)
        if published.direction_id != direction_id:
            raise StorageError("direction digest does not match its request")
        page_ref = next(
            (item for item in published.manifest.pages if item.page_number == page_number),
            None,
        )
        if page_ref is None:
            raise InvalidDataError("direction page not found")
        seed = store.get_seed(
            published.run_id,
            page_number,
            expected_sha256=page_ref.seed_sha256,
        )
        page = published.page(page_number)
    manifest = published.manifest
    if (
        page.project_id != manifest.project_id
        or page.chapter_id != manifest.chapter_id
        or page.base_revision_id != manifest.base_revision_id
        or page.visual_revision_id != seed.visual_revision_id
        or page.story_plan_id != seed.story_plan_id
        or page.continuity_id != seed.continuity_id
        or seed.page_number != page_number
        or seed.project_id != page.project_id
        or seed.chapter_id != page.chapter_id
        or seed.base_revision_id != page.base_revision_id
    ):
        raise StorageError("direction page provenance is inconsistent")
    panel = next((item for item in page.panels if item.id == panel_id), None)
    if panel is None:
        raise InvalidDataError("render panel is not part of the direction page")

    structural = StructuralExportRepository(workspace)
    structural_manifest = structural.read_manifest(structural_manifest_id)
    layout = structural.read_page_layout(structural_manifest_id, page_number)
    if (
        structural_manifest.project_id != page.project_id
        or structural_manifest.chapter_id != page.chapter_id
        or structural_manifest.direction_id != direction_id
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
    layout_ref = next(
        (item for item in structural_manifest.pages if item.page_number == page_number),
        None,
    )
    if layout_ref is None:
        raise StorageError("structural manifest page is missing")
    return PinnedPanel(
        page=page,
        panel=panel,
        layout_panel=layout_panel,
        page_sha256=page_ref.page_sha256,
        seed_sha256=page_ref.seed_sha256,
        layout_sha256=layout_ref.layout_sha256,
        frame=ArtFrameV1(
            x=layout_panel.art.x,
            y=layout_panel.art.y,
            width=layout_panel.art.width,
            height=layout_panel.art.height,
        ),
    )


def _grounding_texts(page: PageDirectionV1, panel: PanelDirectionV1) -> tuple[str, ...]:
    texts: list[str] = [panel.action_focus, panel.emotional_intent]
    by_beat = {beat.beat_id: beat for beat in page.beats}
    for beat_id in panel.beat_ids:
        beat = by_beat.get(beat_id)
        if beat is not None:
            texts.append(beat.excerpt)
    for snapshot in page.continuity:
        if snapshot.beat_id in panel.beat_ids:
            if snapshot.location_name:
                texts.append(snapshot.location_name)
            for subject in snapshot.scope_subjects:
                texts.append(subject.name)
    return tuple(texts)


def _read_authoring(path: Path) -> bytes:
    if not path.exists() or not path.is_file():
        raise InvalidDataError("composition input not found")
    try:
        with path.open("rb") as handle:
            data = handle.read(_MAX_INPUT_BYTES + 1)
    except OSError:
        raise StorageError("composition input could not be read") from None
    if len(data) > _MAX_INPUT_BYTES:
        raise InvalidDataError("composition input exceeds its bound")
    return data


def _read_guide_file(path: Path) -> bytes:
    if not path.exists() or not path.is_file():
        raise InvalidDataError("composition sketch not found")
    try:
        with path.open("rb") as handle:
            data = handle.read(_MAX_GUIDE_BYTES + 1)
    except OSError:
        raise StorageError("composition sketch could not be read") from None
    if len(data) > _MAX_GUIDE_BYTES:
        raise InvalidDataError("composition sketch exceeds its bound")
    return data


def _dimension(value: int) -> int:
    if value % 8 != 0 or not 64 <= value <= 2048:
        raise InvalidDataError("composition guide dimension is invalid")
    return value


def propose_composition(
    project_root: Path,
    options: CompositionProposeOptions,
) -> CompositionProposalResult:
    """Validate an operator proposal, render its guide, and publish both."""

    workspace = Workspace(project_root)
    pinned = _resolve_pinned_panel(
        workspace.root,
        direction_id=options.direction_id,
        structural_manifest_id=options.structural_manifest_id,
        page_number=options.page_number,
        panel_id=options.panel_id,
    )
    width = _dimension(options.width)
    height = _dimension(options.height)
    try:
        authoring = parse_composition_authoring(_read_authoring(options.input_path))
    except ValueError:
        raise InvalidDataError("composition input is invalid") from None
    composition, guide_bytes = build_composition(
        authoring=authoring,
        project_id=pinned.page.project_id,
        chapter_id=pinned.page.chapter_id,
        direction_id=options.direction_id,
        page_number=pinned.page.page_number,
        page_sha256=pinned.page_sha256,
        seed_sha256=pinned.seed_sha256,
        structural_manifest_id=options.structural_manifest_id,
        layout_sha256=pinned.layout_sha256,
        panel_id=pinned.panel.id,
        panel_art_frame=pinned.frame,
        action=pinned.panel.action_focus,
        shot_scale=pinned.panel.shot_scale,
        camera_angle=pinned.panel.camera_angle,
        width=width,
        height=height,
    )
    validate_composition_against_direction(
        composition,
        page=pinned.page,
        panel=pinned.panel,
        layout_panel=pinned.layout_panel,
        direction_id=options.direction_id,
        page_sha256=pinned.page_sha256,
        seed_sha256=pinned.seed_sha256,
        layout_sha256=pinned.layout_sha256,
        grounding_texts=_grounding_texts(pinned.page, pinned.panel),
    )
    repository = CompositionPlanRepository(workspace)
    repository.publish_guide(composition.guide, guide_bytes)
    composition_id = repository.publish_plan(composition)
    return CompositionProposalResult(
        composition=composition,
        composition_id=composition_id,
        guide_sha256=composition.guide.sha256,
        plan_path=repository.plan_path(composition_id),
        guide_path=repository.guide_path(composition.guide.sha256),
    )


def sketch_composition(
    project_root: Path,
    options: CompositionSketchOptions,
) -> CompositionProposalResult:
    """Publish a new plan bound to an artist-exported composition sketch.

    The sketch is an opaque verified PNG. It does not replace or mutate the
    deterministic plan, and it is never auto-approved.
    """

    workspace = Workspace(project_root)
    pinned = _resolve_pinned_panel(
        workspace.root,
        direction_id=options.direction_id,
        structural_manifest_id=options.structural_manifest_id,
        page_number=options.page_number,
        panel_id=options.panel_id,
    )
    width = _dimension(options.width)
    height = _dimension(options.height)
    try:
        authoring = parse_composition_authoring(_read_authoring(options.input_path))
    except ValueError:
        raise InvalidDataError("composition input is invalid") from None
    try:
        composition, guide_bytes = build_composition(
            authoring=authoring,
            project_id=pinned.page.project_id,
            chapter_id=pinned.page.chapter_id,
            direction_id=options.direction_id,
            page_number=pinned.page.page_number,
            page_sha256=pinned.page_sha256,
            seed_sha256=pinned.seed_sha256,
            structural_manifest_id=options.structural_manifest_id,
            layout_sha256=pinned.layout_sha256,
            panel_id=pinned.panel.id,
            panel_art_frame=pinned.frame,
            action=pinned.panel.action_focus,
            shot_scale=pinned.panel.shot_scale,
            camera_angle=pinned.panel.camera_angle,
            width=width,
            height=height,
            guide_bytes=_read_guide_file(options.guide_path),
        )
    except ValueError:
        raise InvalidDataError("composition sketch is invalid") from None
    validate_composition_against_direction(
        composition,
        page=pinned.page,
        panel=pinned.panel,
        layout_panel=pinned.layout_panel,
        direction_id=options.direction_id,
        page_sha256=pinned.page_sha256,
        seed_sha256=pinned.seed_sha256,
        layout_sha256=pinned.layout_sha256,
        grounding_texts=_grounding_texts(pinned.page, pinned.panel),
    )
    repository = CompositionPlanRepository(workspace)
    repository.publish_guide(composition.guide, guide_bytes)
    composition_id = repository.publish_plan(composition)
    return CompositionProposalResult(
        composition=composition,
        composition_id=composition_id,
        guide_sha256=composition.guide.sha256,
        plan_path=repository.plan_path(composition_id),
        guide_path=repository.guide_path(composition.guide.sha256),
    )


def read_composition(project_root: Path, composition_id: str) -> CompositionReadResult:
    repository = CompositionPlanRepository(Workspace(project_root))
    composition = repository.read_plan(composition_id)
    return CompositionReadResult(
        composition=composition,
        composition_id=composition_digest(composition),
        approvals=repository.read_approvals(composition_id),
    )


def approve_composition(
    project_root: Path,
    *,
    composition_id: str,
    reviewer_id: UUID,
    note: str | None = None,
) -> CompositionApprovalV1:
    repository = CompositionPlanRepository(Workspace(project_root))
    composition = repository.read_plan(composition_id)
    repository.read_guide(composition)
    approval = CompositionApprovalV1(
        decision_id=uuid4(),
        composition_id=composition_digest(composition),
        guide_sha256=composition.guide.sha256,
        reviewer_id=reviewer_id,
        note=note,
    )
    repository.publish_approval(approval)
    return approval


def read_guide(project_root: Path, composition_id: str) -> bytes:
    repository = CompositionPlanRepository(Workspace(project_root))
    composition = repository.read_plan(composition_id)
    return repository.read_guide(composition)


def read_guide_bytes(project_root: Path, sha256: str) -> bytes:
    return CompositionPlanRepository(Workspace(project_root)).read_guide_bytes(sha256)


def load_render_composition(
    project_root: Path,
    composition_id: str,
    *,
    page: PageDirectionV1,
    panel: PanelDirectionV1,
    layout_panel: PanelLayoutV1,
    direction_id: str,
    page_sha256: str,
    seed_sha256: str,
    layout_sha256: str,
) -> ApprovedComposition:
    """Resolve one composition and require an exact, current approval."""

    repository = CompositionPlanRepository(Workspace(project_root))
    composition = repository.read_plan(composition_id)
    validate_composition_against_direction(
        composition,
        page=page,
        panel=panel,
        layout_panel=layout_panel,
        direction_id=direction_id,
        page_sha256=page_sha256,
        seed_sha256=seed_sha256,
        layout_sha256=layout_sha256,
        grounding_texts=_grounding_texts(page, panel),
    )
    guide_bytes = repository.read_guide(composition)
    authorize_composition(composition, repository.read_approvals(composition_id))
    return ApprovedComposition(
        composition=composition,
        composition_id=composition_digest(composition),
        guide_bytes=guide_bytes,
    )


def composition_guide_reference(composition: PanelCompositionV1) -> RenderReferenceV1:
    """One opaque render reference carrying the exact guide digest."""

    digest = composition_digest(composition)
    reference_id = composition_reference_id(digest)
    return RenderReferenceV1(
        role="composition_guide",
        asset=VersionRef(id=reference_id, version=1),
        blob_id=reference_id,
        sha256=composition.guide.sha256,
        entry=None,
        approval=None,
        variant=None,
    )


__all__ = [
    "ApprovedComposition",
    "CompositionProposalResult",
    "CompositionProposeOptions",
    "CompositionReadResult",
    "CompositionSketchOptions",
    "MANGA_COMPOSITION_RECIPE_ID",
    "PinnedPanel",
    "approval_status",
    "approve_composition",
    "composition_guide_reference",
    "load_render_composition",
    "propose_composition",
    "read_composition",
    "read_guide",
    "read_guide_bytes",
    "sketch_composition",
]
