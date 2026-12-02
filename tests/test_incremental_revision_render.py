"""Lettering isolation, crop math, and explicit render requirements."""

from __future__ import annotations

import pytest
from review_support import (
    baseline_bytes,
    decision_for,
    make_review_fixture,
    open_service,
    start_request,
)
from test_structural_layout import _page

from nemu_graph.domain.incremental_review import (
    DialoguePlacementEditV1,
    LayoutEditV1,
    PageReviewTargetV1,
)
from nemu_graph.domain.structural_nemu import NormalizedEdgesV1
from nemu_graph.errors import StructuralLayoutInvalidError
from nemu_graph.layout.structural_layout import (
    apply_dialogue_placement,
    apply_layout_template,
    crop_has_aspect,
    crop_source_rect,
    layout_page,
    measure_text,
    validate_incremental_edit,
)


def test_dialogue_placement_reflows_only_the_selected_reservation() -> None:
    page = _page(2, texts={0: ("ザアア",), 1: ("静かに",)})
    result = layout_page(page)
    assert result.layout is not None
    layout = result.layout
    selected = layout.panels[0]
    text = selected.texts[0]
    box = NormalizedEdgesV1(
        x0_num=1, x1_num=8, x_den=10, y0_num=1, y1_num=2, y_den=10
    )
    edited = apply_dialogue_placement(
        page,
        layout,
        DialoguePlacementEditV1(
            page_id=page.page_id,
            panel_id=selected.panel_id,
            text_id=text.text_id,
            box=box,
            anchor="left",
        ),
    )
    assert edited.panels[1] == layout.panels[1]
    moved = edited.panels[0].texts[0]
    assert moved.text == text.text
    assert moved.sha256 == text.sha256
    assert moved.lines == measure_text(text.text, moved.box.width)
    assert moved.anchor == "left"
    assert edited.template_id == layout.template_id


def test_layout_template_uses_explicit_catalog_entry() -> None:
    page = _page(1, texts={0: ("ザアア",)})
    layout = layout_page(page).layout
    assert layout is not None
    edited = apply_layout_template(
        page,
        layout,
        LayoutEditV1(page_id=page.page_id, template_id="p1-safe"),
    )
    assert edited.template_id == "p1-safe"
    assert edited.panels[0].texts[0].text == "ザアア"


def test_incremental_delta_rejects_out_of_scope_panel_changes() -> None:
    page = _page(2, texts={0: ("ザアア",), 1: ("静かに",)})
    layout = layout_page(page).layout
    assert layout is not None
    tampered = layout.model_copy(
        update={
            "panels": (
                layout.panels[0],
                layout.panels[1].model_copy(update={"texts": ()}),
            )
        }
    )
    with pytest.raises(StructuralLayoutInvalidError):
        validate_incremental_edit(
            page,
            layout,
            tampered,
            allowed_panels={layout.panels[0].panel_id},
            allowed_text_ids={layout.panels[0].texts[0].text_id},
        )


def test_crop_rounding_and_aspect_are_explicit() -> None:
    edges = NormalizedEdgesV1(
        x0_num=1, x1_num=2, x_den=3, y0_num=0, y1_num=1, y_den=2
    )
    rect = crop_source_rect(edges, 300, 200)
    assert (rect.x, rect.y, rect.width, rect.height) == (100, 0, 100, 100)
    assert crop_has_aspect(rect, 200, 200)
    assert not crop_has_aspect(rect, 300, 200)


def test_published_panel_regeneration_dispatches_real_render(tmp_path) -> None:
    from uuid import UUID

    import support
    from review_support import (
        make_published_review_fixture,
        published_start_request,
    )

    from nemu_graph.domain.incremental_review import (
        PanelReviewTargetV1,
        PublishedBaselineV1,
        ReviewRenderOptionsV1,
    )
    from nemu_graph.transport.review_baseline import build_published_review_baseline
    from nemu_graph.transport.review_stage_context import (
        build_review_render_executor,
    )

    fixture = make_published_review_fixture(tmp_path)
    baseline = PublishedBaselineV1(
        direction_id=fixture.direction_id,
        layout_id=fixture.layout_id,
        export_id=fixture.export_id,
        preset="compact",
    )
    data = build_published_review_baseline(fixture.workspace.root, baseline)
    png = support.make_png(64, 64)
    backend = support.FakeRenderJobBackend(png)
    service, repository = open_service(
        fixture.workspace,
        render_policy="deferred",
        allow_fixture_render=False,
        render_executor=build_review_render_executor(
            fixture.workspace.root, backend=backend
        ),
    )
    request = published_start_request(
        fixture,
        PanelReviewTargetV1(
            page_id=fixture.page_ids[1], panel_id=fixture.panel_ids[1]
        ),
        render=ReviewRenderOptionsV1(
            recipe_id="baseline-v1",
            model="fixture.safetensors",
            model_version="fixture-1",
            seed=7,
            width=64,
            height=64,
        ),
    )
    status = service.start(request, data)
    assert status.render_requirement_id is not None
    completed = service.complete_render(
        request.run_id, UUID(status.render_requirement_id)
    )
    assert completed.status == "interrupted"
    assert completed.active_interrupt_id is not None
    manifest, _ = service.preview(request.run_id, completed.candidate_id)[:2]
    member = next(
        item for item in manifest.members if item.member_id.startswith("draft:")
    )
    import hashlib

    returned = service.preview(
        request.run_id, completed.candidate_id, member.member_id
    )[1]
    assert returned.startswith(b"\x89PNG\r\n\x1a\n")
    assert hashlib.sha256(returned).hexdigest() == member.sha256


def test_fixture_render_completion_is_opt_in(tmp_path) -> None:
    from nemu_graph.errors import WorkflowConflictError

    fixture = make_review_fixture(tmp_path)
    service, repository = open_service(
        fixture.workspace,
        render_policy="deferred",
        allow_fixture_render=False,
    )
    request = start_request(
        fixture, PageReviewTargetV1(page_id=fixture.page_ids[0])
    )
    waiting = service.start(request, baseline_bytes(fixture))
    assert waiting.render_requirement_id is not None
    with pytest.raises(WorkflowConflictError):
        service.complete_render(
            request.run_id, __import__("uuid").UUID(waiting.render_requirement_id)
        )


def test_deferred_render_blocks_then_resumes_exactly(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository = open_service(fixture.workspace, render_policy="deferred")
    request = start_request(
        fixture, PageReviewTargetV1(page_id=fixture.page_ids[0])
    )
    waiting = service.start(request, baseline_bytes(fixture))
    assert waiting.status == "interrupted"
    assert waiting.render_requirement_id is not None
    assert waiting.active_interrupt_id is None
    requirement = repository.get_requirement(
        __import__("uuid").UUID(waiting.render_requirement_id)
    )
    assert requirement is not None and requirement.status == "waiting"
    resumed = service.complete_render(
        request.run_id, __import__("uuid").UUID(waiting.render_requirement_id)
    )
    assert resumed.status == "interrupted"
    assert resumed.active_interrupt_id is not None
    assert resumed.candidate_id is not None
    decision = decision_for(resumed, fixture.head, action="approve")
    completed = service.decide(
        request.run_id, resumed.active_interrupt_id or "", decision
    )
    assert completed.status == "completed"
