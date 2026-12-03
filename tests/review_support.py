"""Shared offline review fixtures for the v1-12 tests."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import support

from nemu_graph.domain.incremental_review import (
    PublishedBaselineV1,
    RevisionDecisionV1,
    RevisionReviewStartV1,
)
from nemu_graph.domain.structural_nemu import NormalizedEdgesV1
from nemu_graph.repositories.review_checkpoints import (
    open_review_checkpoint_connection,
    review_checkpoint_exists,
)
from nemu_graph.repositories.revision_reviews import RevisionReviewRepository
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.services.revision_dependencies import (
    PageState,
    PanelState,
    RevisionSnapshot,
    SceneState,
    snapshot_payload,
)
from nemu_graph.services.revision_review_runs import RevisionReviewService
from nemu_graph.transport.workflow_runtime import (
    export_pages,
    export_structural_nemu,
    read_direction,
)
from nemu_graph.workflows.checkpoints import make_checkpointer
from nemu_graph.workflows.incremental_review import (
    IncrementalReviewDeps,
    build_incremental_review_graph,
)

EDGES = NormalizedEdgesV1(x0_num=1, x1_num=5, x_den=10, y0_num=1, y1_num=5, y_den=10)


@dataclass(frozen=True)
class ReviewFixture:
    workspace: Workspace
    head: UUID
    chapter_id: UUID
    snapshot: RevisionSnapshot
    page_ids: tuple[UUID, ...]
    panel_ids: tuple[UUID, ...]


@dataclass(frozen=True)
class PublishedReviewFixture:
    workspace: Workspace
    head: UUID
    chapter_id: UUID
    direction_id: str
    layout_id: str
    export_id: str
    preset: str
    page_ids: tuple[UUID, ...]
    panel_ids: tuple[UUID, ...]
    text_ids: tuple[UUID, ...]
    scene_ids: tuple[str, ...]
    beat_ids: tuple[str, ...]


def make_review_fixture(tmp_path: Path) -> ReviewFixture:
    workspace, head = support.publish_example_project(tmp_path)
    project_id = workspace.descriptor().project_id
    chapter_id = uuid4()
    page_ids = tuple(uuid5(NAMESPACE_URL, f"nemu:review-test:page:{index}") for index in (1, 2, 3))
    panel_ids = tuple(
        uuid5(NAMESPACE_URL, f"nemu:review-test:panel:{index}") for index in (1, 2, 3)
    )
    pages = (
        PageState(
            page_id=str(page_ids[0]),
            page_number=1,
            scene_id="scene-1",
            template_id="grid_1x1",
            layout_digest="layout-1",
            lettering_digest="lettering-1",
            panels=(
                PanelState(
                    panel_id=str(panel_ids[0]),
                    page_id=str(page_ids[0]),
                    page_number=1,
                    beat_ids=("beat-1",),
                    direction_digest="direction-1",
                    prompt_digest="prompt-1",
                    generation_digest="generation-1",
                    crop_digest=None,
                ),
            ),
        ),
        PageState(
            page_id=str(page_ids[1]),
            page_number=2,
            scene_id="scene-1",
            template_id="grid_1x1",
            layout_digest="layout-2",
            lettering_digest="lettering-2",
            panels=(
                PanelState(
                    panel_id=str(panel_ids[1]),
                    page_id=str(page_ids[1]),
                    page_number=2,
                    beat_ids=("beat-2",),
                    direction_digest="direction-2",
                    prompt_digest="prompt-2",
                    generation_digest="generation-2",
                    crop_digest=None,
                ),
            ),
        ),
        PageState(
            page_id=str(page_ids[2]),
            page_number=3,
            scene_id="scene-2",
            template_id="grid_1x1",
            layout_digest="layout-3",
            lettering_digest="lettering-3",
            panels=(
                PanelState(
                    panel_id=str(panel_ids[2]),
                    page_id=str(page_ids[2]),
                    page_number=3,
                    beat_ids=("beat-3",),
                    direction_digest="direction-3",
                    prompt_digest="prompt-3",
                    generation_digest="generation-3",
                    crop_digest=None,
                ),
            ),
        ),
    )
    scenes = (
        SceneState(
            scene_id="scene-1",
            event_ids=(1, 2),
            beat_ids=("beat-1", "beat-2"),
            narrative_digest="narrative-1",
            incoming_continuity_digest="incoming-1",
            outgoing_continuity_digest="outgoing-1",
        ),
        SceneState(
            scene_id="scene-2",
            event_ids=(3,),
            beat_ids=("beat-3",),
            narrative_digest="narrative-2",
            incoming_continuity_digest="outgoing-1",
            outgoing_continuity_digest="outgoing-2",
        ),
    )
    snapshot = RevisionSnapshot(
        project_id=project_id,
        chapter_id=chapter_id,
        creative_head=head,
        incremental_revision_id=None,
        source_digest="source-digest",
        revision_digest="revision-digest",
        scenes=scenes,
        pages=pages,
        pins=("recipe-v1",),
    )
    return ReviewFixture(
        workspace=workspace,
        head=head,
        chapter_id=chapter_id,
        snapshot=snapshot,
        page_ids=page_ids,
        panel_ids=panel_ids,
    )


def make_published_review_fixture(tmp_path: Path) -> PublishedReviewFixture:
    """Publish the real v1-05/08/09/11 fixture chain for baseline derivation."""

    ctx = support.publish_structural_direction_fixture(tmp_path, "chapter-story-plan-sfx.md")
    root = ctx["workspace"].root
    structural = export_structural_nemu(root, direction_id=ctx["direction_id"], preset="compact")
    support.write_page_export_request(ctx["workspace"])
    exported = export_pages(
        root,
        structural_manifest_id=structural.manifest_id,
        inputs_path="scripts/page-export.json",
    )
    page_ids = tuple(page.page_id for page in structural.manifest.pages)
    panel_ids: list[UUID] = []
    text_ids: list[UUID] = []
    layouts = StructuralExportRepository(ctx["workspace"])
    for page in structural.manifest.pages:
        direction = read_direction(root, direction_id=ctx["direction_id"], page=page.page_number)
        if direction.page is None:
            raise AssertionError("published direction page is missing")
        panel_ids.extend(panel.id for panel in direction.page.panels)
        layout = layouts.read_page_layout(structural.manifest_id, page.page_number)
        text_ids.extend(text.text_id for panel in layout.panels for text in panel.texts)
    plan = ctx["plan"]
    return PublishedReviewFixture(
        workspace=ctx["workspace"],
        head=ctx["revision"].manifest.revision_id,
        chapter_id=plan.chapter_id,
        direction_id=ctx["direction_id"],
        layout_id=structural.manifest_id,
        export_id=exported.export_id,
        preset="compact",
        page_ids=page_ids,
        panel_ids=tuple(panel_ids),
        text_ids=tuple(text_ids),
        scene_ids=tuple(scene.scene_id for scene in plan.scenes),
        beat_ids=tuple(beat.beat_id for beat in plan.beats),
    )


def open_service(
    workspace: Workspace,
    *,
    render_policy: str = "fixture",
    overlay_loader=None,
    stage_executor=None,
    preview_loader=None,
    executor_factory=None,
    allow_fixture_render: bool = True,
    render_executor=None,
) -> tuple[RevisionReviewService, RevisionReviewRepository]:
    repository = RevisionReviewRepository(workspace)
    if executor_factory is not None:
        stage_executor = executor_factory(repository)

    @contextlib.contextmanager
    def open_checkpointer(create: bool) -> Iterator[object]:
        with open_review_checkpoint_connection(workspace.root, create=create) as connection:
            yield make_checkpointer(connection)

    def build_graph(run, checkpointer, materializer, store):
        return build_incremental_review_graph(
            IncrementalReviewDeps(run=run, store=store, materializer=materializer),
            checkpointer,
        )

    return (
        RevisionReviewService(
            repository,
            open_checkpointer,
            build_graph,
            render_policy=render_policy,
            overlay_loader=overlay_loader,
            stage_executor=stage_executor,
            preview_loader=preview_loader,
            allow_fixture_render=allow_fixture_render,
            render_executor=render_executor,
            checkpoint_exists=lambda: review_checkpoint_exists(workspace.root),
        ),
        repository,
    )


def baseline_bytes(fixture: ReviewFixture) -> bytes:
    return json.dumps(
        snapshot_payload(fixture.snapshot),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def start_request(
    fixture: ReviewFixture,
    target,
    *,
    retry_budget: int = 1,
    run_id: UUID | None = None,
    render=None,
) -> RevisionReviewStartV1:
    return RevisionReviewStartV1(
        run_id=run_id or uuid4(),
        project_id=fixture.snapshot.project_id,
        chapter_id=fixture.chapter_id,
        expected_creative_head=fixture.head,
        target=target,
        baseline=PublishedBaselineV1(
            direction_id="a" * 64,
            layout_id="b" * 64,
        ),
        requester_id=uuid4(),
        retry_budget=retry_budget,
        render=render,
    )


def published_start_request(
    fixture: PublishedReviewFixture,
    target,
    *,
    retry_budget: int = 1,
    run_id: UUID | None = None,
    requester_id: UUID | None = None,
    render=None,
) -> RevisionReviewStartV1:
    return RevisionReviewStartV1(
        run_id=run_id or uuid4(),
        project_id=fixture.workspace.descriptor().project_id,
        chapter_id=fixture.chapter_id,
        expected_creative_head=fixture.head,
        target=target,
        baseline=PublishedBaselineV1(
            direction_id=fixture.direction_id,
            layout_id=fixture.layout_id,
            export_id=fixture.export_id,
            preset="compact",  # type: ignore[arg-type]
        ),
        requester_id=requester_id or uuid4(),
        retry_budget=retry_budget,
        render=render,
    )


def write_start_request(
    fixture,
    start: RevisionReviewStartV1,
    *,
    folder: str = "review",
) -> str:
    root = fixture.workspace.root
    (root / folder).mkdir(parents=True, exist_ok=True)
    request_path = f"{folder}/request.json"
    (root / request_path).write_text(json.dumps(start.model_dump(mode="json")), encoding="utf-8")
    return request_path


def write_decision(
    fixture: ReviewFixture, decision: RevisionDecisionV1, *, folder: str = "review"
) -> str:
    root = fixture.workspace.root
    (root / folder).mkdir(parents=True, exist_ok=True)
    relative = f"{folder}/decision-{decision.decision_id}.json"
    (root / relative).write_text(json.dumps(decision.model_dump(mode="json")), encoding="utf-8")
    return relative


def decision_for(
    status,
    head: UUID,
    *,
    action: str,
    edit=None,
    parent: UUID | None = None,
    decision_id: UUID | None = None,
    actor_id: UUID | None = None,
) -> RevisionDecisionV1:
    return RevisionDecisionV1(
        decision_id=decision_id or uuid4(),
        review_id=status.review_id,
        round=status.round,
        expected_creative_head=head,
        expected_incremental_revision_id=parent,
        candidate_id=status.candidate_id,
        candidate_digest=status.candidate_digest,
        actor_id=actor_id or uuid4(),
        action=action,  # type: ignore[arg-type]
        edit=edit,
    )
