"""Stage usage, reused-unit accounting, and durable retry budget."""

from __future__ import annotations

import pytest
from review_support import (
    EDGES,
    baseline_bytes,
    decision_for,
    make_review_fixture,
    open_service,
    start_request,
)

from nemu_graph.domain.incremental_review import (
    ArtistPaintEditV1,
    DialoguePlacementEditV1,
    LayoutEditV1,
    PageReviewTargetV1,
)
from nemu_graph.errors import RetryExhaustedError


def _setup(fixture, *, retry_budget: int = 1, overlay_loader=None):
    service, repository = open_service(fixture.workspace, overlay_loader=overlay_loader)
    request = start_request(
        fixture,
        PageReviewTargetV1(page_id=fixture.page_ids[0]),
        retry_budget=retry_budget,
    )
    status = service.start(request, baseline_bytes(fixture))
    return service, repository, request, status


@pytest.mark.parametrize("edit", ["dialogue", "layout", "paint"])
def test_deterministic_edits_report_zero_llm_attempts(tmp_path, edit: str) -> None:
    fixture = make_review_fixture(tmp_path)
    loader = None
    paint_digest = "c" * 64
    paint_path = "krita/paint.png"
    if edit == "paint":
        import hashlib

        import support

        data = support.make_alpha_png(24, 24)
        (fixture.workspace.root / "krita" / "paint.png").write_bytes(data)
        paint_digest = hashlib.sha256(data).hexdigest()

        def loader(change):
            return (fixture.workspace.root / change.png_path).read_bytes()

    service, repository, request, status = _setup(fixture, overlay_loader=loader)
    if edit == "dialogue":
        change = DialoguePlacementEditV1(
            page_id=fixture.page_ids[0],
            panel_id=fixture.panel_ids[0],
            text_id=fixture.page_ids[0],
            box=EDGES,
            anchor="left",
        )
    elif edit == "layout":
        change = LayoutEditV1(page_id=fixture.page_ids[0], template_id="grid_2x2")
    else:
        change = ArtistPaintEditV1(
            scope="page",
            page_id=fixture.page_ids[0],
            page_slot="author-page",
            artist_save_id=fixture.head,
            png_path=paint_path,
            png_sha256=paint_digest,
        )
    service.decide(
        request.run_id,
        status.active_interrupt_id or "",
        decision_for(status, fixture.head, action="revise", edit=change),
    )
    usage = service.usage(request.run_id)
    assert all(stage.provider_attempts == 0 for stage in usage.stages)
    assert all(stage.observed_input_tokens is None for stage in usage.stages)
    direction = next(stage for stage in usage.stages if stage.stage == "direction")
    assert direction.reused_units == 3
    if edit != "paint":
        assert direction.estimated_input_tokens_avoided is None
        assert direction.avoided_units_without_estimate == 3


def test_known_and_unknown_provider_usage_are_separate(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository, request, status = _setup(fixture)
    first = repository.reserve_attempt(
        run_id=request.run_id,
        round=0,
        effect_key="a" * 64,
        stage="direction",
        node_scope="page-1",
    )
    repository.complete_attempt(
        run_id=request.run_id,
        round=0,
        effect_key="a" * 64,
        ordinal=first.ordinal,
        state="completed",
        input_tokens=120,
        output_tokens=30,
    )
    second = repository.reserve_attempt(
        run_id=request.run_id,
        round=0,
        effect_key="b" * 64,
        stage="direction",
        node_scope="page-1",
    )
    repository.complete_attempt(
        run_id=request.run_id,
        round=0,
        effect_key="b" * 64,
        ordinal=second.ordinal,
        state="completed",
    )
    usage = service.usage(request.run_id)
    direction = next(stage for stage in usage.stages if stage.stage == "direction")
    assert direction.observed_input_tokens == 120
    assert direction.observed_output_tokens == 30
    assert direction.unknown_usage_attempts == 1
    assert direction.estimated_input_tokens_avoided is None


def test_reused_direction_uses_a_comparable_pinned_estimate(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository, request, status = _setup(fixture)
    change = DialoguePlacementEditV1(
        page_id=fixture.page_ids[0],
        panel_id=fixture.panel_ids[0],
        text_id=fixture.page_ids[0],
        box=EDGES,
        anchor="left",
    )
    service.decide(
        request.run_id,
        status.active_interrupt_id or "",
        decision_for(status, fixture.head, action="revise", edit=change),
    )
    reused = [
        receipt
        for receipt in repository.stages(request.run_id, 1)
        if receipt.node_stage == "direction" and receipt.disposition == "reused"
    ]
    assert reused
    attempt = repository.reserve_attempt(
        run_id=request.run_id,
        round=1,
        effect_key="e" * 64,
        stage="direction",
        node_scope=reused[0].node_scope,
    )
    repository.complete_attempt(
        run_id=request.run_id,
        round=1,
        effect_key="e" * 64,
        ordinal=attempt.ordinal,
        state="completed",
        input_tokens=120,
        output_tokens=30,
    )
    usage = service.usage(request.run_id)
    direction = next(stage for stage in usage.stages if stage.stage == "direction")
    assert direction.estimated_input_tokens_avoided == 120
    assert direction.avoided_units_without_estimate == len(reused) - 1


def test_retry_budget_is_stable_across_restart(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository, request, status = _setup(fixture, retry_budget=3)
    for ordinal in range(4):
        attempt = repository.reserve_attempt(
            run_id=request.run_id,
            round=0,
            effect_key="c" * 64,
            stage="direction",
            node_scope="page-1",
        )
        repository.complete_attempt(
            run_id=request.run_id,
            round=0,
            effect_key="c" * 64,
            ordinal=attempt.ordinal,
            state="failed" if ordinal < 3 else "completed",
            error_code="provider_unavailable" if ordinal < 3 else None,
        )
    restarted, _ = open_service(fixture.workspace)
    usage = restarted.usage(request.run_id)
    assert usage.initial_credits == 3
    assert usage.remaining_credits == 0
    with pytest.raises(RetryExhaustedError):
        repository.reserve_attempt(
            run_id=request.run_id,
            round=0,
            effect_key="c" * 64,
            stage="direction",
            node_scope="page-1",
        )
    direction = next(stage for stage in usage.stages if stage.stage == "direction")
    assert len(direction.failed_attempts) == 3


def test_duplicate_cached_nodes_are_not_double_counted(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository, request, status = _setup(fixture)
    first = service.usage(request.run_id)
    second = service.usage(request.run_id)
    assert first == second
    planned = sum(stage.planned_units for stage in first.stages)
    assert planned == len(repository.stages(request.run_id))


def test_review_usage_exposes_completed_attempt_latency(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository = open_service(fixture.workspace)
    request = start_request(fixture, PageReviewTargetV1(page_id=fixture.page_ids[0]))
    service.start(request, baseline_bytes(fixture))
    attempt = repository.reserve_attempt(
        run_id=request.run_id,
        round=0,
        effect_key="d" * 64,
        stage="direction",
        node_scope="page-1",
    )
    repository.complete_attempt(
        run_id=request.run_id,
        round=0,
        effect_key="d" * 64,
        ordinal=attempt.ordinal,
        state="completed",
        input_tokens=10,
        output_tokens=4,
        latency_ms=12,
    )
    usage = service.usage(request.run_id)
    direction = next(stage for stage in usage.stages if stage.stage == "direction")
    assert direction.completed_attempts == 1
    assert direction.latency_ms == 12
