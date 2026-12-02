"""Verified stage context for scoped review materialization.

The review graph reuses the chapter workflow's real plan, continuity, direction
and revision artifacts instead of inventing digests. This module loads and
cross-checks that context; it never calls a provider or mutates project state.
"""

from __future__ import annotations

import hashlib
import json
import struct
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import UUID

from nemu_graph.composition.page_raster import compose_page
from nemu_graph.domain.continuity import (
    ContinuityArtifactV1,
    ContinuityInputV1,
    decode_continuity_input,
)
from nemu_graph.domain.incremental_review import (
    AttemptRecordV1,
    DialoguePlacementEditV1,
    GenerationRequirementV1,
    LayoutEditV1,
    ReviewRunRecordV1,
)
from nemu_graph.domain.page_composition import (
    PageCompositionAssets,
    PageCompositionInputV1,
    PageOverlayMediaV1,
    PageTextItemV1,
    PageTextSourceV1,
)
from nemu_graph.domain.panel_direction import (
    PageDirectionV1,
    PanelDirectionManifestV1,
)
from nemu_graph.domain.project_codec import encode_json
from nemu_graph.domain.revision_bundle import ProjectRevision
from nemu_graph.domain.story_plan import (
    StoryPlan,
    encode_story_plan,
    story_plan_digest,
)
from nemu_graph.domain.structural_nemu import (
    StructuralPageInputV1,
    StructuralPageLayoutV1,
    encode_structural_layout,
)
from nemu_graph.errors import InvalidDataError, NotFoundError, StorageError, WorkflowConflictError
from nemu_graph.export.page_previews import encode_rgb_png
from nemu_graph.layout.structural_layout import (
    apply_dialogue_placement,
    apply_layout_template,
    crop_has_aspect,
    crop_source_rect,
)
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.page_exports import PageExportRepository
from nemu_graph.repositories.revision_review_inputs import (
    find_workspace_file_by_sha256,
)
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.services.continuity import (
    BoundContinuityInput,
    bind_continuity_inputs,
    evaluate_continuity,
)
from nemu_graph.services.generation_gateway import GenerationPolicy
from nemu_graph.services.incremental_stages import (
    StageExecutionResult,
    StageExecutor,
)
from nemu_graph.services.ports import RevisionReviewStore, StructuredLLMProvider
from nemu_graph.services.revision_dependencies import (
    PageState,
    RevisionSnapshot,
    SceneState,
)
from nemu_graph.services.revision_narrative import apply_story_beat_plan
from nemu_graph.services.revision_review_runs import RenderExecutor
from nemu_graph.transport.review_baseline import (
    _digest,
    _model_digest,
    _prompt_projection,
    _scene_beats,
    _snapshot_digest,
    geometry_digest,
    lettering_digest,
)


@dataclass(frozen=True)
class ReviewStageContext:
    """Exact published inputs that a scoped review edit may reuse or rebuild."""

    plan: StoryPlan
    plan_id: str
    plan_source: bytes
    continuity: ContinuityArtifactV1
    continuity_id: str
    continuity_document: ContinuityInputV1
    continuity_document_bytes: bytes
    bound_continuity: BoundContinuityInput
    base_revision: ProjectRevision
    visual_revision: ProjectRevision
    direction: PanelDirectionManifestV1
    direction_pages: tuple[PageDirectionV1, ...]
    page_ids: tuple[UUID, ...]
    structural_pages: tuple[StructuralPageInputV1, ...]
    layouts: tuple[StructuralPageLayoutV1, ...]
    project_root: Path


def load_review_stage_context(
    project_root: Path, direction_id: str, layout_id: str
) -> ReviewStageContext:
    """Load and verify the real stage context behind one published direction."""

    from nemu_graph.transport.workflow_runtime import (
        load_structural_inputs,
        read_continuity,
        read_story_plan,
    )

    workspace = Workspace(project_root)
    repository = WorkflowRuntimeRepository(project_root)
    with repository.open_direction_read() as store:
        published = store.get_by_id(direction_id)
        if published is None:
            raise NotFoundError("direction not found")
        request = store.get_run_request(published.run_id)
    if request.direction is None:
        raise WorkflowConflictError("review direction inputs are missing")
    selectors = request.direction
    if (
        selectors.continuity_run_id is None
        or selectors.script_sha256 is None
        or selectors.continuity_input_sha256 is None
    ):
        raise WorkflowConflictError("review direction lineage is incomplete")

    manifest = published.manifest
    plan_result = read_story_plan(project_root, plan_id=manifest.story_plan_id)
    plan = plan_result.plan
    continuity_result = read_continuity(
        project_root, run_id=selectors.continuity_run_id
    )
    if continuity_result.continuity_id != manifest.continuity_id:
        raise WorkflowConflictError("review continuity lineage changed")
    plan_source = find_workspace_file_by_sha256(
        project_root, selectors.script_sha256, suffixes=(".md",)
    )
    continuity_bytes = find_workspace_file_by_sha256(
        project_root, selectors.continuity_input_sha256, suffixes=(".json",)
    )
    try:
        document = decode_continuity_input(continuity_bytes)
    except ValueError:
        raise InvalidDataError("review continuity input is invalid") from None
    if document.story_plan_id != manifest.story_plan_id:
        raise WorkflowConflictError("review continuity input names another plan")

    reader = SQLiteProjectStore.open_existing(
        workspace, FilesystemArtifactStore(workspace)
    )
    try:
        base_revision = reader.load_project_revision(manifest.base_revision_id)
        visual_revision = reader.load_project_revision(manifest.visual_revision_id)
    except NotFoundError:
        raise StorageError("review stage revision is missing") from None
    bound = bind_continuity_inputs(
        plan,
        manifest.story_plan_id,
        base_revision,
        document,
        selectors.continuity_input_sha256,
    )
    if not _same_continuity_core(
        evaluate_continuity(bound), continuity_result.artifact
    ):
        raise WorkflowConflictError("review continuity artifact is not reproducible")

    structural_repository = StructuralExportRepository(workspace)
    structural = structural_repository.read_manifest(layout_id)
    if (
        structural.direction_id != direction_id
        or structural.story_plan_id != manifest.story_plan_id
        or len(structural.pages) != len(manifest.pages)
    ):
        raise WorkflowConflictError("review structural lineage changed")
    chapter = load_structural_inputs(
        project_root, direction_id=direction_id, preset=structural.preset
    )
    layouts = tuple(
        structural_repository.read_page_layout(layout_id, reference.page_number)
        for reference in structural.pages
    )
    if tuple(page.page_id for page in chapter.pages) != tuple(
        page.page_id for page in layouts
    ):
        raise WorkflowConflictError("review structural page order changed")

    pages = tuple(
        _direction_page(project_root, direction_id, page.page_number)
        for page in manifest.pages
    )
    return ReviewStageContext(
        plan=plan,
        plan_id=manifest.story_plan_id,
        plan_source=plan_source,
        continuity=continuity_result.artifact,
        continuity_id=manifest.continuity_id,
        continuity_document=document,
        continuity_document_bytes=continuity_bytes,
        bound_continuity=bound,
        base_revision=base_revision,
        visual_revision=visual_revision,
        direction=manifest,
        direction_pages=pages,
        page_ids=tuple(page.page_id for page in structural.pages),
        structural_pages=chapter.pages,
        layouts=layouts,
        project_root=project_root,
    )


@dataclass(frozen=True)
class RebuiltNarrative:
    """A revalidated plan and its deterministic continuity result."""

    plan: StoryPlan
    plan_id: str
    continuity: ContinuityArtifactV1
    continuity_document: ContinuityInputV1
    continuity_document_bytes: bytes
    bound_continuity: BoundContinuityInput


def rebuild_narrative_for_plan(
    context: ReviewStageContext, plan: StoryPlan
) -> RebuiltNarrative:
    """Rebind continuity to a changed plan and rerun the deterministic reducer."""

    plan_id = story_plan_digest(encode_story_plan(plan))
    document = context.continuity_document.model_copy(
        update={"story_plan_id": plan_id}
    )
    document_bytes = encode_json(document)
    digest = hashlib.sha256(document_bytes).hexdigest()
    bound = bind_continuity_inputs(
        plan, plan_id, context.base_revision, document, digest
    )
    return RebuiltNarrative(
        plan=plan,
        plan_id=plan_id,
        continuity=evaluate_continuity(bound),
        continuity_document=document,
        continuity_document_bytes=document_bytes,
        bound_continuity=bound,
    )


def regenerate_page_direction(
    context: ReviewStageContext,
    narrative: RebuiltNarrative,
    page_number: int,
    provider: StructuredLLMProvider,
    policy: GenerationPolicy,
    *,
    on_result: Callable[[object], None] | None = None,
) -> PageDirectionV1:
    """Generate exactly one page through the existing direction validators."""

    from nemu_graph.domain.execution import ExecutionControl
    from nemu_graph.generation.models import StructuredLLMRequest
    from nemu_graph.generation.panel_direction_stages import PANEL_DIRECTION_SPEC
    from nemu_graph.services.panel_direction import (
        build_direction_seed,
        build_direction_stage_input,
        continuity_artifact_digest,
        materialize_direction_page,
    )
    from nemu_graph.transport.workflow_runtime import verify_concept_ancestry

    if not isinstance(policy, GenerationPolicy):
        raise InvalidDataError("review direction policy is invalid")
    workspace = Workspace(context.project_root)
    seed_bundle = build_direction_seed(
        narrative.plan,
        narrative.plan_id,
        context.plan_source,
        narrative.continuity,
        continuity_artifact_digest(narrative.continuity),
        narrative.continuity_document,
        narrative.continuity_document_bytes,
        context.base_revision,
        context.visual_revision,
        lambda base, child: verify_concept_ancestry(workspace, base, child),
    )
    seed = next(
        (item for item in seed_bundle.pages if item.page_number == page_number), None
    )
    if seed is None:
        raise InvalidDataError("review direction page is not in scope")
    stage_input = build_direction_stage_input(seed, policy)
    request = StructuredLLMRequest(
        messages=stage_input.messages,
        model=policy.model,
        max_output_tokens=policy.output_token_ceiling,
    )
    result = provider.generate_structured(request, ExecutionControl())
    if on_result is not None:
        on_result(result)
    try:
        draft = PANEL_DIRECTION_SPEC.draft_model.model_validate_json(result.text)
        normalized = PANEL_DIRECTION_SPEC.normalize(draft, stage_input)
        if PANEL_DIRECTION_SPEC.validate_normalized is not None:
            PANEL_DIRECTION_SPEC.validate_normalized(normalized, stage_input)
    except ValueError:
        raise InvalidDataError("review direction decision is invalid") from None
    return materialize_direction_page(seed, normalized)  # type: ignore[arg-type]


def rebuild_snapshot_after_narrative(
    snapshot: RevisionSnapshot,
    narrative: RebuiltNarrative,
    direction_pages: dict[int, PageDirectionV1],
) -> RevisionSnapshot:
    """Project real plan/continuity/direction outputs back into the review DAG."""

    states: dict[str, str] = {}
    for direction_page in sorted(
        direction_pages.values(), key=lambda item: item.page_number
    ):
        for captured in direction_page.continuity:
            states[captured.scene_id] = _digest(
                captured.scene_id,
                captured.beat_id,
                captured.event_id,
                captured.state.model_dump(mode="json"),
            )
    incoming = _digest("start")
    scenes: list[SceneState] = []
    for scene in narrative.plan.scenes:
        beats = _scene_beats(narrative.plan, scene)
        outgoing = states.get(
            scene.scene_id,
            _digest("scene", scene.scene_id, [beat.beat_id for beat in beats]),
        )
        scenes.append(
            SceneState(
                scene_id=scene.scene_id,
                event_ids=tuple(range(scene.event_start, scene.event_end + 1)),
                beat_ids=tuple(beat.beat_id for beat in beats),
                narrative_digest=_digest(
                    scene.scene_id,
                    scene.event_start,
                    scene.event_end,
                    [
                        {
                            "beat_id": beat.beat_id,
                            "event_ids": beat.event_ids,
                            "emphasis": beat.emphasis,
                        }
                        for beat in beats
                    ],
                ),
                incoming_continuity_digest=incoming,
                outgoing_continuity_digest=outgoing,
            )
        )
        incoming = outgoing

    pages: list[PageState] = []
    for state_page in snapshot.pages:
        directed = direction_pages.get(state_page.page_number)
        if directed is None:
            raise WorkflowConflictError("review direction page is missing")
        by_id = {item.id: item for item in directed.panels}
        if len(directed.panels) != len(state_page.panels):
            raise WorkflowConflictError("review direction panel count changed")
        panels = []
        for index, state_panel in enumerate(state_page.panels):
            directed_panel = by_id.get(UUID(state_panel.panel_id))
            if directed_panel is None:
                matches = [
                    candidate
                    for candidate in directed.panels
                    if set(candidate.beat_ids) & set(state_panel.beat_ids)
                ]
                if len(matches) == 1:
                    directed_panel = matches[0]
                else:
                    # A regenerated plan changes the direction panel slot digest.
                    # Preserve the reviewed panel identity only for a same-page,
                    # same-order match with identical beat membership.
                    candidate = directed.panels[index]
                    if set(candidate.beat_ids) != set(state_panel.beat_ids):
                        raise WorkflowConflictError(
                            "review direction panel identity changed"
                        )
                    directed_panel = candidate
            panels.append(
                replace(
                    state_panel,
                    direction_digest=_model_digest(directed_panel),
                    prompt_digest=_prompt_projection(directed_panel),
                )
            )
        pages.append(replace(state_page, panels=tuple(panels)))
    return replace(
        snapshot,
        scenes=tuple(scenes),
        pages=tuple(pages),
        revision_digest=_snapshot_digest(
            narrative.plan,
            tuple(scenes),
            tuple(pages),
            snapshot.concept_slots,
            snapshot.pins,
        ),
    )


def _find_workspace_bytes(
    root: Path, digest: str, directories: tuple[str, ...]
) -> bytes | None:
    for directory in directories:
        try:
            return find_workspace_file_by_sha256(
                root, digest, directory=directory, suffixes=(".png",)
            )
        except (InvalidDataError, NotFoundError, StorageError):
            continue
    return None


def _png_size(data: bytes) -> tuple[int, int]:
    if len(data) < 24 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise StorageError("review overlay is not a PNG")
    width, height = struct.unpack(">II", data[16:24])
    if width <= 0 or height <= 0:
        raise StorageError("review overlay dimensions are invalid")
    return width, height


def compose_edited_preview(
    context: ReviewStageContext,
    layout: StructuralPageLayoutV1,
    export_id: str | None,
) -> bytes | None:
    """Compose a faithful art-free preview; refuse to drop existing art."""

    if export_id is None:
        return None
    workspace = Workspace(context.project_root)
    try:
        manifest, _ = PageExportRepository(workspace).read_verified(export_id)
    except (InvalidDataError, StorageError, NotFoundError):
        return None
    page = next(
        (item for item in manifest.pages if item.page_number == layout.page_number),
        None,
    )
    if page is None:
        return None
    from nemu_graph.domain.page_composition import PageDraftMediaV1
    from nemu_graph.domain.render_drafts import ArtFrameV1
    from nemu_graph.transport.render_runtime import render_media, render_status

    drafts = []
    draft_png: list[tuple[UUID, bytes]] = []
    for record in page.drafts:
        panel = next(
            (item for item in layout.panels if item.panel_id == record.panel_id),
            None,
        )
        if panel is None:
            return None
        try:
            job = render_status(context.project_root, record.draft_id)
            media = render_media(context.project_root, record.draft_id, record.media_id)
        except (InvalidDataError, StorageError, NotFoundError):
            return None
        if hashlib.sha256(media).hexdigest() != record.sha256:
            return None
        drafts.append(
            PageDraftMediaV1(
                panel_id=record.panel_id,
                draft_id=record.draft_id,
                manifest_id=record.manifest_id,
                media_id=record.media_id,
                width=job.parameters.width,
                height=job.parameters.height,
                frame=ArtFrameV1(
                    x=panel.art.x,
                    y=panel.art.y,
                    width=panel.art.width,
                    height=panel.art.height,
                ),
            )
        )
        draft_png.append((record.panel_id, media))
    overlays = []
    overlay_png: list[tuple[UUID, bytes]] = []
    for overlay_record in page.overlays:
        data = _find_workspace_bytes(
            context.project_root,
            overlay_record.sha256,
            ("scripts", "pages", "renders"),
        )
        if data is None:
            return None
        width, height = _png_size(data)
        overlays.append(
            PageOverlayMediaV1(
                overlay_id=overlay_record.overlay_id,
                panel_id=overlay_record.panel_id,
                sha256=overlay_record.sha256,
                width=width,
                height=height,
            )
        )
        overlay_png.append((overlay_record.overlay_id, data))
    structural = StructuralExportRepository(workspace).read_manifest(
        manifest.structural_manifest_id
    )
    if page.font is None and any(panel.texts for panel in layout.panels):
        return None
    font_bytes = (
        None
        if page.font is None
        else find_workspace_file_by_sha256(
            context.project_root, page.font.sha256, suffixes=(".ttf",)
        )
    )
    layout_sha256 = hashlib.sha256(encode_structural_layout(layout)).hexdigest()
    items = tuple(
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
        for panel in layout.panels
        for text in panel.texts
    )
    text = PageTextSourceV1(
        page_id=layout.page_id,
        page_number=layout.page_number,
        structural_manifest_id=manifest.structural_manifest_id,
        layout_sha256=layout_sha256,
        base_revision_id=manifest.base_revision_id,
        visual_revision_id=manifest.visual_revision_id,
        story_plan_id=structural.story_plan_id,
        reading_order=layout.reading_order,
        items=items,
    )
    composition = PageCompositionInputV1(
        page_id=layout.page_id,
        page_number=layout.page_number,
        page_count=layout.page_count,
        preset=layout.preset,
        geometry=layout.geometry,
        base_revision_id=manifest.base_revision_id,
        visual_revision_id=manifest.visual_revision_id,
        structural_manifest_id=manifest.structural_manifest_id,
        layout_sha256=layout_sha256,
        story_plan_id=structural.story_plan_id,
        direction_id=manifest.direction_id,
        layout=layout,
        text=text,
        drafts=tuple(drafts),
        overlays=tuple(overlays),
        font_sha256=None if page.font is None else page.font.sha256,
        font_index=None if page.font is None else page.font.index,
    )
    composed = compose_page(
        composition,
        PageCompositionAssets(
            font_bytes=font_bytes,
            draft_png=tuple(draft_png),
            overlay_png=tuple(overlay_png),
        ),
    )
    return encode_rgb_png(composed.composite_rgb, composed.width, composed.height)


def apply_structural_edit(
    context: ReviewStageContext,
    page_number: int,
    edit: DialoguePlacementEditV1 | LayoutEditV1,
) -> StructuralPageLayoutV1:
    """Apply one typed structural edit through the existing layout validators."""

    page_input = next(
        (page for page in context.structural_pages if page.page_number == page_number),
        None,
    )
    layout = next(
        (item for item in context.layouts if item.page_number == page_number), None
    )
    if page_input is None or layout is None:
        raise WorkflowConflictError("review structural page is missing")
    if isinstance(edit, DialoguePlacementEditV1):
        return apply_dialogue_placement(page_input, layout, edit)
    if isinstance(edit, LayoutEditV1):
        return apply_layout_template(page_input, layout, edit)
    raise InvalidDataError("review structural edit is unsupported")


def rebuild_snapshot_after_layout(
    context: ReviewStageContext,
    snapshot: RevisionSnapshot,
    page_number: int,
    edit: DialoguePlacementEditV1 | LayoutEditV1,
    layout: StructuralPageLayoutV1,
) -> RevisionSnapshot:
    """Project the edited layout and its scoped crop effects into the review DAG."""

    crops = (
        {crop.panel_id: crop.edges for crop in edit.crops}
        if isinstance(edit, LayoutEditV1)
        else {}
    )
    updated_pages: list[PageState] = []
    for page in snapshot.pages:
        if page.page_number != page_number:
            updated_pages.append(page)
            continue
        by_id = {panel.panel_id: panel for panel in layout.panels}
        panels = []
        for panel in page.panels:
            current = by_id.get(UUID(panel.panel_id))
            if current is None:
                raise WorkflowConflictError("review layout panel identity changed")
            crop = crops.get(current.panel_id)
            if crop is None:
                panels.append(
                    replace(panel, crop_digest=None, prompt_digest=panel.prompt_digest)
                )
                continue
            rect = crop_source_rect(
                crop, current.art.width, current.art.height
            )
            compatible = crop_has_aspect(
                rect, current.art.width, current.art.height
            )
            panels.append(
                replace(
                    panel,
                    crop_digest=_digest("crop", crop.model_dump(mode="json")),
                    generation_digest=panel.generation_digest if compatible else None,
                )
            )
        updated_pages.append(
            replace(
                page,
                layout_digest=geometry_digest(layout),
                lettering_digest=lettering_digest(layout),
                panels=tuple(panels),
            )
        )
    return replace(
        snapshot,
        pages=tuple(updated_pages),
        revision_digest=_snapshot_digest(
            context.plan,
            snapshot.scenes,
            tuple(updated_pages),
            snapshot.concept_slots,
            snapshot.pins,
        ),
    )


def build_review_render_executor(
    project_root: Path, *, backend: object | None = None
) -> RenderExecutor:
    """Dispatch one review requirement through the explicit v1-10 renderer."""

    from uuid import UUID as _UUID

    from nemu_graph.domain.render_drafts import PanelRenderTargetV1
    from nemu_graph.transport.render_runtime import (
        RenderStartOptions,
        render_media,
        render_resume,
        render_start,
    )

    def execute(
        run: ReviewRunRecordV1, requirement: GenerationRequirementV1
    ) -> tuple[str, bytes]:
        del run
        try:
            binding = json.loads(requirement.binding)
        except (TypeError, ValueError):
            raise WorkflowConflictError("review render binding is invalid") from None
        if not isinstance(binding, dict):
            raise WorkflowConflictError("review render binding is invalid")
        render = binding.get("render")
        if not isinstance(render, dict):
            raise WorkflowConflictError("review render options are missing")
        direction_id = binding.get("direction_id")
        structural_id = binding.get("structural_manifest_id")
        page_number = binding.get("page_number")
        panel_id = binding.get("panel_id")
        if (
            not isinstance(direction_id, str)
            or not isinstance(structural_id, str)
            or not isinstance(panel_id, str)
            or not isinstance(page_number, int)
        ):
            raise WorkflowConflictError("review render scope is incomplete")
        recipe_id = render.get("recipe_id")
        model = render.get("model")
        model_version = render.get("model_version")
        seed = render.get("seed")
        width = render.get("width")
        height = render.get("height")
        if (
            not isinstance(recipe_id, str)
            or not isinstance(model, str)
            or not isinstance(model_version, str)
            or not isinstance(seed, int)
            or not isinstance(width, int)
            or not isinstance(height, int)
        ):
            raise WorkflowConflictError("review render options are incomplete")
        options = RenderStartOptions(
            draft_id=requirement.draft_id,
            target=PanelRenderTargetV1(
                direction_id=direction_id,
                structural_manifest_id=structural_id,
                page_number=page_number,
                panel_id=_UUID(panel_id),
            ),
            recipe_id=recipe_id,
            model=model,
            model_version=model_version,
            seed=seed,
            width=width,
            height=height,
        )
        result = render_start(
            project_root, options, backend=backend  # type: ignore[arg-type]
        )
        if result.job.state != "published":
            result = render_resume(
                project_root,
                requirement.draft_id,
                backend=backend,  # type: ignore[arg-type]
            )
        if result.job.state != "published" or result.job.media_sha256 is None:
            raise WorkflowConflictError("review render did not publish media")
        media = render_media(
            project_root,
            requirement.draft_id,
            result.job.media_sha256,
        )
        if hashlib.sha256(media).hexdigest() != result.job.media_sha256:
            raise StorageError("review render media digest is inconsistent")
        return result.job.media_sha256, media

    return execute


def build_structural_stage_executor(project_root: Path) -> StageExecutor:
    """Execute dialogue/layout edits without any provider or renderer."""

    from nemu_graph.domain.incremental_review import (
        RevisionEditV1,
    )
    from nemu_graph.services.revision_dependencies import apply_edit

    def execute(
        run: ReviewRunRecordV1,
        round: int,
        snapshot: RevisionSnapshot,
        edit: RevisionEditV1,
    ) -> RevisionSnapshot | StageExecutionResult:
        del run, round
        if not isinstance(edit, (DialoguePlacementEditV1, LayoutEditV1)):
            return apply_edit(snapshot, edit)
        direction_id = next(
            item.split(":", 1)[1]
            for item in snapshot.pins
            if item.startswith("direction:")
        )
        layout_id = next(
            item.split(":", 1)[1]
            for item in snapshot.pins
            if item.startswith("structural:")
        )
        context = load_review_stage_context(project_root, direction_id, layout_id)
        number = next(
            (
                page.page_number
                for page in context.layouts
                if str(page.page_id) == str(edit.page_id)
            ),
            None,
        )
        if number is None:
            raise WorkflowConflictError("review structural page is out of scope")
        layout = apply_structural_edit(context, number, edit)
        rebuilt = rebuild_snapshot_after_layout(
            context, snapshot, number, edit, layout
        )
        export_id = next(
            (
                item.split(":", 1)[1]
                for item in snapshot.pins
                if item.startswith("export:")
            ),
            None,
        )
        return StageExecutionResult(
            rebuilt, compose_edited_preview(context, layout, export_id)
        )

    return execute


def build_scoped_stage_executor(
    project_root: Path,
    provider: StructuredLLMProvider,
    policy: GenerationPolicy,
    *,
    store: RevisionReviewStore | None = None,
) -> StageExecutor:
    """Build the review stage executor used by the service and CLI wiring."""

    from nemu_graph.domain.incremental_review import (
        RevisionEditV1,
        StoryBeatEditV1,
    )
    from nemu_graph.services.revision_dependencies import apply_edit

    def execute(
        run: ReviewRunRecordV1,
        round: int,
        snapshot: RevisionSnapshot,
        edit: RevisionEditV1,
    ) -> RevisionSnapshot | StageExecutionResult:
        direction_id = next(
            item.split(":", 1)[1]
            for item in snapshot.pins
            if item.startswith("direction:")
        )
        layout_id = next(
            item.split(":", 1)[1]
            for item in snapshot.pins
            if item.startswith("structural:")
        )
        context = load_review_stage_context(project_root, direction_id, layout_id)
        if isinstance(edit, StoryBeatEditV1):
            plan = apply_story_beat_plan(context.plan, edit)
            narrative = rebuild_narrative_for_plan(context, plan)
            pages = {page.page_number: page for page in context.direction_pages}
            for page in context.direction_pages:
                if not any(beat.beat_id == edit.beat_id for beat in page.beats):
                    continue
                effect_key = hashlib.sha256(
                    f"{run.run_id}:{round}:{page.page_number}".encode()
                ).hexdigest()
                attempt = None
                if store is not None:
                    attempt = store.reserve_attempt(
                        run_id=run.run_id,
                        round=round,
                        effect_key=effect_key,
                        stage="direction",
                        node_scope=str(page.page_number),
                    )

                def record_result(
                    result: object,
                    *,
                    _attempt: AttemptRecordV1 | None = attempt,
                    _effect_key: str = effect_key,
                ) -> None:
                    if store is None or _attempt is None:
                        return
                    usage = getattr(result, "usage", None)
                    store.complete_attempt(
                        run_id=run.run_id,
                        round=round,
                        effect_key=_effect_key,
                        ordinal=_attempt.ordinal,
                        state="completed",
                        input_tokens=getattr(usage, "input_tokens", None),
                        output_tokens=getattr(usage, "output_tokens", None),
                    )

                try:
                    pages[page.page_number] = regenerate_page_direction(
                        context,
                        narrative,
                        page.page_number,
                        provider,
                        policy,
                        on_result=record_result,
                    )
                except Exception:
                    if store is not None and attempt is not None:
                        store.complete_attempt(
                            run_id=run.run_id,
                            round=round,
                            effect_key=effect_key,
                            ordinal=attempt.ordinal,
                            state="failed",
                            error_code="provider_error",
                        )
                    raise
            return rebuild_snapshot_after_narrative(snapshot, narrative, pages)
        if isinstance(edit, (DialoguePlacementEditV1, LayoutEditV1)):
            number = next(
                (
                    page.page_number
                    for page in context.layouts
                    if str(page.page_id) == str(edit.page_id)
                ),
                None,
            )
            if number is None:
                raise WorkflowConflictError("review structural page is out of scope")
            layout = apply_structural_edit(context, number, edit)
            rebuilt = rebuild_snapshot_after_layout(
                context, snapshot, number, edit, layout
            )
            export_id = next(
                (
                    item.split(":", 1)[1]
                    for item in snapshot.pins
                    if item.startswith("export:")
                ),
                None,
            )
            return StageExecutionResult(
                rebuilt, compose_edited_preview(context, layout, export_id)
            )
        return apply_edit(snapshot, edit)

    return execute


def _same_continuity_core(
    rebuilt: ContinuityArtifactV1, published: ContinuityArtifactV1
) -> bool:
    if (
        rebuilt.recipe_version != published.recipe_version
        or rebuilt.project_id != published.project_id
        or rebuilt.chapter_id != published.chapter_id
        or rebuilt.base_revision_id != published.base_revision_id
        or rebuilt.story_plan_id != published.story_plan_id
        or rebuilt.storyboard_sha256 != published.storyboard_sha256
        or rebuilt.input_sha256 != published.input_sha256
        or rebuilt.catalog_sha256 != published.catalog_sha256
        or len(rebuilt.snapshots) != len(published.snapshots)
    ):
        return False
    for current, prior in zip(rebuilt.snapshots, published.snapshots, strict=True):
        if (
            current.scene_id != prior.scene_id
            or current.phase != prior.phase
            or current.event_id != prior.event_id
            or current.panel_id != prior.panel_id
            or current.state != prior.state
        ):
            return False
    return True


def _direction_page(
    project_root: Path, direction_id: str, page_number: int
) -> PageDirectionV1:
    from nemu_graph.transport.workflow_runtime import read_direction

    result = read_direction(project_root, direction_id=direction_id, page=page_number)
    if result.page is None:
        raise StorageError("review direction page is missing")
    return result.page


__all__ = [
    "RebuiltNarrative",
    "ReviewStageContext",
    "apply_structural_edit",
    "build_review_render_executor",
    "build_scoped_stage_executor",
    "build_structural_stage_executor",
    "load_review_stage_context",
    "rebuild_narrative_for_plan",
    "rebuild_snapshot_after_layout",
    "rebuild_snapshot_after_narrative",
    "regenerate_page_direction",
]
