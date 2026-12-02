"""The review stage context reuses verified chapter artifacts."""

from __future__ import annotations

import pytest
import support
from review_support import (
    decision_for,
    make_published_review_fixture,
    open_service,
    published_start_request,
)

from nemu_graph.domain.incremental_review import (
    DialoguePlacementEditV1,
    LayoutEditV1,
    PageReviewTargetV1,
    PublishedBaselineV1,
    SceneReviewTargetV1,
    StoryBeatEditV1,
)
from nemu_graph.domain.structural_nemu import NormalizedEdgesV1
from nemu_graph.errors import NotFoundError
from nemu_graph.layout.templates import ranked_candidates
from nemu_graph.services.generation_gateway import GenerationPolicy
from nemu_graph.services.panel_direction import continuity_artifact_digest
from nemu_graph.services.revision_narrative import apply_story_beat_plan
from nemu_graph.transport.review_baseline import build_published_review_baseline
from nemu_graph.transport.review_stage_context import (
    build_scoped_stage_executor,
    load_review_stage_context,
    rebuild_narrative_for_plan,
    regenerate_page_direction,
)


def test_stage_context_reuses_real_plan_continuity_and_direction(tmp_path) -> None:
    fixture = make_published_review_fixture(tmp_path)
    context = load_review_stage_context(
        fixture.workspace.root, fixture.direction_id, fixture.layout_id
    )
    assert context.plan.chapter_id == fixture.chapter_id
    assert context.plan_id == context.direction.story_plan_id
    assert context.continuity_id == context.direction.continuity_id
    assert context.continuity.story_plan_id == context.plan_id
    assert context.continuity_document.story_plan_id == context.plan_id
    assert context.base_revision.manifest.revision_id == fixture.head
    assert context.visual_revision.manifest.revision_id == fixture.head
    assert context.plan_source
    assert context.continuity_document_bytes
    assert tuple(page.page_number for page in context.direction_pages) == tuple(
        range(1, len(fixture.page_ids) + 1)
    )
    assert context.page_ids == fixture.page_ids


def test_emphasis_edit_revalidates_and_rebuilds_continuity(tmp_path) -> None:
    fixture = make_published_review_fixture(tmp_path)
    context = load_review_stage_context(
        fixture.workspace.root, fixture.direction_id, fixture.layout_id
    )
    beat = context.plan.beats[0]
    scene = next(
        scene
        for scene in context.plan.scenes
        if scene.event_start <= beat.event_ids[0] <= scene.event_end
    )
    emphasis = "low" if beat.emphasis != "low" else "high"
    edit = StoryBeatEditV1(
        scene_id=scene.scene_id, beat_id=beat.beat_id, emphasis=emphasis
    )
    plan = apply_story_beat_plan(context.plan, edit)
    assert plan.beats[0].emphasis == emphasis
    assert plan.events == context.plan.events
    assert plan.pages == context.plan.pages
    rebuilt = rebuild_narrative_for_plan(context, plan)
    assert rebuilt.plan_id != context.plan_id
    assert rebuilt.continuity.story_plan_id == rebuilt.plan_id
    assert rebuilt.continuity_document.story_plan_id == rebuilt.plan_id
    assert len(rebuilt.continuity.snapshots) == len(context.continuity.snapshots)


def test_scoped_direction_page_uses_the_fixture_provider(tmp_path) -> None:
    fixture = make_published_review_fixture(tmp_path)
    context = load_review_stage_context(
        fixture.workspace.root, fixture.direction_id, fixture.layout_id
    )
    beat = context.plan.beats[0]
    scene = next(
        scene
        for scene in context.plan.scenes
        if scene.event_start <= beat.event_ids[0] <= scene.event_end
    )
    plan = apply_story_beat_plan(
        context.plan,
        StoryBeatEditV1(
            scene_id=scene.scene_id,
            beat_id=beat.beat_id,
            emphasis="high" if beat.emphasis != "high" else "low",
        ),
    )
    narrative = rebuild_narrative_for_plan(context, plan)
    provider = support._structural_direction_provider(False)
    policy = GenerationPolicy(
        backend="fixture",
        model="fixture",
        input_token_ceiling=32768,
        output_token_ceiling=4096,
        stage_timeout_seconds=60,
        request_limit_per_minute=60,
        token_limit_per_minute=1_000_000,
        repair_credits=0,
        throttle_credits=0,
    )
    page = regenerate_page_direction(
        context, narrative, 1, provider, policy
    )
    assert page.page_number == 1
    assert page.story_plan_id == narrative.plan_id
    assert page.continuity_id == continuity_artifact_digest(narrative.continuity)
    assert provider.call_count == 1


def test_review_revise_executes_real_narrative_continuity_and_direction(
    tmp_path,
) -> None:
    fixture = make_published_review_fixture(tmp_path)
    root = fixture.workspace.root
    baseline = PublishedBaselineV1(
        direction_id=fixture.direction_id,
        layout_id=fixture.layout_id,
        export_id=fixture.export_id,
        preset="compact",
    )
    baseline_bytes = build_published_review_baseline(root, baseline)
    provider = support._structural_direction_provider(False)
    policy = GenerationPolicy(
        backend="fixture",
        model="fixture",
        input_token_ceiling=32768,
        output_token_ceiling=4096,
        stage_timeout_seconds=60,
        request_limit_per_minute=60,
        token_limit_per_minute=1_000_000,
        repair_credits=0,
        throttle_credits=0,
    )

    service, repository = open_service(
        fixture.workspace,
        executor_factory=lambda repo: build_scoped_stage_executor(
            root, provider, policy, store=repo
        ),
    )
    request = published_start_request(
        fixture, SceneReviewTargetV1(scene_id=fixture.scene_ids[0])
    )
    status = service.start(request, baseline_bytes)
    context = load_review_stage_context(
        root, fixture.direction_id, fixture.layout_id
    )
    scene = next(
        item for item in context.plan.scenes if item.scene_id == fixture.scene_ids[0]
    )
    beat = next(
        item
        for item in context.plan.beats
        if scene.event_start <= item.event_ids[0] <= scene.event_end
    )
    revised = service.decide(
        request.run_id,
        status.active_interrupt_id or "",
        decision_for(
            status,
            fixture.head,
            action="revise",
            edit=StoryBeatEditV1(
                scene_id=fixture.scene_ids[0],
                beat_id=beat.beat_id,
                emphasis="high" if beat.emphasis != "high" else "low",
            ),
        ),
    )
    assert revised.round == 1
    assert f"narrative:{fixture.scene_ids[0]}" in revised.required_nodes
    assert f"continuity:{fixture.scene_ids[0]}" in revised.required_nodes
    assert any(
        node.startswith("direction:") for node in revised.required_nodes
    )
    assert provider.call_count >= 1
    assert repository.stages(request.run_id, 1)
    assert any(
        attempt.stage == "direction" and attempt.state == "completed"
        for attempt in repository.attempts(request.run_id)
    )


def _policy() -> GenerationPolicy:
    return GenerationPolicy(
        backend="fixture",
        model="fixture",
        input_token_ceiling=32768,
        output_token_ceiling=4096,
        stage_timeout_seconds=60,
        request_limit_per_minute=60,
        token_limit_per_minute=1_000_000,
        repair_credits=0,
        throttle_credits=0,
    )


def _published_baseline(root, fixture):
    baseline = PublishedBaselineV1(
        direction_id=fixture.direction_id,
        layout_id=fixture.layout_id,
        export_id=fixture.export_id,
        preset="compact",
    )
    return baseline, build_published_review_baseline(root, baseline)


def test_dialogue_placement_uses_real_lettering_without_generation(
    tmp_path,
) -> None:
    fixture = make_published_review_fixture(tmp_path)
    root = fixture.workspace.root
    context = load_review_stage_context(
        root, fixture.direction_id, fixture.layout_id
    )
    layout = next(
        item for item in context.layouts if any(panel.texts for panel in item.panels)
    )
    panel = next(item for item in layout.panels if item.texts)
    text = panel.texts[0]
    edit = DialoguePlacementEditV1(
        page_id=layout.page_id,
        panel_id=panel.panel_id,
        text_id=text.text_id,
        box=NormalizedEdgesV1(
            x0_num=1, x1_num=5, x_den=10, y0_num=1, y1_num=3, y_den=10
        ),
        anchor="left",
    )
    baseline, baseline_bytes = _published_baseline(root, fixture)
    del baseline
    provider = support._structural_direction_provider(False)
    service, repository = open_service(
        fixture.workspace,
        stage_executor=build_scoped_stage_executor(root, provider, _policy()),
    )
    request = published_start_request(
        fixture, PageReviewTargetV1(page_id=layout.page_id)
    )
    status = service.start(request, baseline_bytes)
    revised = service.decide(
        request.run_id,
        status.active_interrupt_id or "",
        decision_for(status, fixture.head, action="revise", edit=edit),
    )
    page = str(layout.page_id)
    assert revised.round == 1
    assert f"lettering:{page}" in revised.required_nodes
    assert f"geometry:{page}" not in revised.required_nodes
    assert f"generation:{panel.panel_id}" not in revised.required_nodes
    assert provider.call_count == 0
    assert repository.stages(request.run_id, 1)


def test_layout_template_reuses_generation_without_a_crop(tmp_path) -> None:
    fixture = make_published_review_fixture(tmp_path)
    root = fixture.workspace.root
    context = load_review_stage_context(
        root, fixture.direction_id, fixture.layout_id
    )
    page_input = None
    current = None
    template_id = None
    for candidate_input, candidate_layout in zip(
        context.structural_pages, context.layouts, strict=True
    ):
        alternative = next(
            (
                candidate
                for candidate in ranked_candidates(candidate_input)
                if candidate.template_id != candidate_layout.template_id
            ),
            None,
        )
        if alternative is not None:
            page_input = candidate_input
            current = candidate_layout
            template_id = alternative.template_id
            break
    assert page_input is not None
    assert current is not None
    assert template_id is not None
    edit = LayoutEditV1(page_id=current.page_id, template_id=template_id)
    _baseline, baseline_bytes = _published_baseline(root, fixture)
    provider = support._structural_direction_provider(False)
    service, repository = open_service(
        fixture.workspace,
        stage_executor=build_scoped_stage_executor(root, provider, _policy()),
    )
    request = published_start_request(
        fixture, PageReviewTargetV1(page_id=current.page_id)
    )
    status = service.start(request, baseline_bytes)
    revised = service.decide(
        request.run_id,
        status.active_interrupt_id or "",
        decision_for(status, fixture.head, action="revise", edit=edit),
    )
    page = str(current.page_id)
    assert f"geometry:{page}" in revised.required_nodes
    assert not any(
        node.startswith("generation:") for node in revised.required_nodes
    )
    assert provider.call_count == 0


def test_round_zero_preview_serves_the_verified_page_png(tmp_path) -> None:
    from nemu_graph.repositories.page_exports import PageExportRepository

    fixture = make_published_review_fixture(tmp_path)
    repository = PageExportRepository(fixture.workspace)
    manifest, _ = repository.read_verified(fixture.export_id)
    export_page = next(
        page for page in manifest.pages if page.page_id == fixture.page_ids[0]
    )
    member = next(item for item in export_page.members if item.kind == "png")
    png = repository.read_member(export_page.page_id, member)

    def loader(target):
        if str(target.page_id) != str(fixture.page_ids[0]):
            return None
        return png

    _baseline, baseline_bytes = _published_baseline(
        fixture.workspace.root, fixture
    )
    service, _ = open_service(fixture.workspace, preview_loader=loader)
    request = published_start_request(
        fixture, PageReviewTargetV1(page_id=fixture.page_ids[0])
    )
    status = service.start(request, baseline_bytes)
    manifest, data, media = service.preview(
        request.run_id, status.candidate_id, "page"
    )
    assert manifest.preview_member_id == "page"
    assert media == "image/png"
    assert data.startswith(b"\x89PNG\r\n\x1a\n")


def test_overlay_bearing_edited_page_recomposes(tmp_path) -> None:
    import hashlib
    import json
    from dataclasses import replace
    from uuid import uuid4

    from review_support import (
        make_published_review_fixture,
        open_service,
        published_start_request,
    )

    from nemu_graph.domain.incremental_review import (
        DialoguePlacementEditV1,
        PageReviewTargetV1,
        PublishedBaselineV1,
    )
    from nemu_graph.domain.structural_nemu import NormalizedEdgesV1
    from nemu_graph.transport.review_baseline import (
        build_published_review_baseline,
    )
    from nemu_graph.transport.review_stage_context import (
        build_structural_stage_executor,
        load_review_stage_context,
    )
    from nemu_graph.transport.workflow_runtime import export_pages

    fixture = make_published_review_fixture(tmp_path)
    root = fixture.workspace.root
    context = load_review_stage_context(
        root, fixture.direction_id, fixture.layout_id
    )
    layout = next(
        item for item in context.layouts if any(panel.texts for panel in item.panels)
    )
    panel = next(item for item in layout.panels if item.texts)
    text = panel.texts[0]
    trim = layout.geometry.trim
    overlay = support.make_alpha_png(trim.width, trim.height)
    (root / "scripts").mkdir(exist_ok=True)
    (root / "scripts" / "overlay.png").write_bytes(overlay)
    support.write_page_export_request(fixture.workspace)
    request_path = root / "scripts" / "page-export.json"
    document = json.loads(request_path.read_text(encoding="utf-8"))
    document["pages"] = [
        {
            "page_id": str(layout.page_id),
            "overlays": [
                {
                    "overlay_id": str(uuid4()),
                    "panel_id": None,
                    "path": "scripts/overlay.png",
                    "sha256": hashlib.sha256(overlay).hexdigest(),
                }
            ],
        }
    ]
    request_path.write_text(json.dumps(document), encoding="utf-8")
    exported = export_pages(
        root,
        structural_manifest_id=fixture.layout_id,
        inputs_path="scripts/page-export.json",
    )
    published = replace(fixture, export_id=exported.export_id)
    baseline = PublishedBaselineV1(
        direction_id=fixture.direction_id,
        layout_id=fixture.layout_id,
        export_id=exported.export_id,
        preset="compact",
    )
    baseline_bytes = build_published_review_baseline(root, baseline)
    service, _ = open_service(
        fixture.workspace,
        stage_executor=build_structural_stage_executor(root),
    )
    request = published_start_request(
        published, PageReviewTargetV1(page_id=layout.page_id)
    )
    status = service.start(request, baseline_bytes)
    edit = DialoguePlacementEditV1(
        page_id=layout.page_id,
        panel_id=panel.panel_id,
        text_id=text.text_id,
        box=NormalizedEdgesV1(
            x0_num=0, x1_num=9, x_den=10, y0_num=0, y1_num=9, y_den=10
        ),
        anchor="left",
    )
    revised = service.decide(
        request.run_id,
        status.active_interrupt_id or "",
        decision_for(status, fixture.head, action="revise", edit=edit),
    )
    manifest, _ = service.preview(request.run_id, revised.candidate_id)[:2]
    assert any(item.member_id == "page" for item in manifest.members)
    assert service.preview(
        request.run_id, revised.candidate_id, "page"
    )[1].startswith(b"\x89PNG\r\n\x1a\n")


def test_stage_context_rejects_a_missing_script(tmp_path) -> None:
    fixture = make_published_review_fixture(tmp_path)
    script = fixture.workspace.root / "scripts" / "chapter.md"
    script.write_bytes(script.read_bytes() + b"\nchanged")
    with pytest.raises(NotFoundError):
        load_review_stage_context(
            fixture.workspace.root, fixture.direction_id, fixture.layout_id
        )
