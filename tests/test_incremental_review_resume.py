"""Restart, replay, and exact interrupt handling for review threads."""

from __future__ import annotations

import json
from uuid import uuid4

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
    ConceptReviewTargetV1,
    DialoguePlacementEditV1,
    PageReviewTargetV1,
    PanelRegenerationEditV1,
    PanelReviewTargetV1,
    PromptOverrideV1,
    SceneReviewTargetV1,
)
from nemu_graph.domain.values import VersionRef
from nemu_graph.errors import StorageError, WorkflowConflictError


def _target(fixture, kind: str):
    if kind == "scene":
        return SceneReviewTargetV1(scene_id="scene-1")
    if kind == "panel":
        return PanelReviewTargetV1(
            page_id=fixture.page_ids[0], panel_id=fixture.panel_ids[0]
        )
    return PageReviewTargetV1(page_id=fixture.page_ids[0])


@pytest.mark.parametrize("kind", ["page", "panel", "scene"])
def test_fresh_service_resumes_after_interrupt(tmp_path, kind: str) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository = open_service(fixture.workspace)
    request = start_request(fixture, _target(fixture, kind))
    first = service.start(request, baseline_bytes(fixture))
    assert first.status == "interrupted"
    restarted, _ = open_service(fixture.workspace)
    second = restarted.status(request.run_id)
    assert second.round == 0
    assert second.active_interrupt_id == first.active_interrupt_id
    decision = decision_for(second, fixture.head, action="approve")
    result = restarted.decide(
        request.run_id, second.active_interrupt_id or "", decision
    )
    assert result.status == "completed"
    assert repository.accepted(fixture.chapter_id) is not None


def test_wrong_interrupt_id_is_rejected(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, _, request, status = _setup(fixture)
    decision = decision_for(status, fixture.head, action="approve")
    with pytest.raises(WorkflowConflictError):
        service.decide(request.run_id, "0" * 32, decision)


def test_two_revisions_across_restart_preserve_both_edits(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository, request, status = _setup(fixture)
    first_edit = DialoguePlacementEditV1(
        page_id=fixture.page_ids[0],
        panel_id=fixture.panel_ids[0],
        text_id=fixture.page_ids[0],
        box=EDGES,
        anchor="left",
    )
    revision = decision_for(
        status, fixture.head, action="revise", edit=first_edit
    )
    second = service.decide(
        request.run_id, status.active_interrupt_id or "", revision
    )
    assert second.round == 1

    restarted, _ = open_service(fixture.workspace)
    second_edit = PanelRegenerationEditV1(
        page_id=fixture.page_ids[0],
        panel_id=fixture.panel_ids[0],
        overrides=(PromptOverrideV1(field="action_focus", value="run"),),
    )
    revised = decision_for(
        second, fixture.head, action="revise", edit=second_edit
    )
    third = restarted.decide(
        request.run_id, second.active_interrupt_id or "", revised
    )
    assert third.round == 2
    approve = decision_for(third, fixture.head, action="approve")
    completed = restarted.decide(
        request.run_id, third.active_interrupt_id or "", approve
    )
    assert completed.status == "completed"
    candidate = repository.get_candidate(completed.candidate_id)
    assert candidate is not None
    manifest, _ = candidate
    snapshot = json.loads(
        repository.read_member(manifest.candidate_id, "snapshot")
    )
    page = snapshot["pages"][0]
    panel = page["panels"][0]

    def digest(value: str) -> bool:
        return len(value) == 64

    assert digest(page["lettering_digest"])
    assert panel["generation_digest"] is None
    assert manifest.materialization_parent is not None


def test_status_does_not_advance_or_write(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository, request, status = _setup(fixture)
    stages = repository.stages(request.run_id)
    candidate = repository.get_round(request.run_id, 0)
    again = service.status(request.run_id)
    assert again.candidate_id == status.candidate_id
    assert repository.stages(request.run_id) == stages
    assert repository.get_round(request.run_id, 0) == candidate


def test_replay_after_terminal_returns_recorded_outcome(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository, request, status = _setup(fixture)
    decision = decision_for(status, fixture.head, action="approve")
    completed = service.decide(
        request.run_id, status.active_interrupt_id or "", decision
    )
    accepted = repository.accepted(fixture.chapter_id)
    replayed = service.decide(
        request.run_id, status.active_interrupt_id or "", decision
    )
    assert replayed.status == "completed"
    assert repository.accepted(fixture.chapter_id) == accepted
    assert completed.status == "completed"


def test_continue_recovers_a_journaled_decision_without_duplicate_effect(
    tmp_path,
) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository, request, status = _setup(fixture)
    decision = decision_for(status, fixture.head, action="approve")
    record = repository.journal_decision(
        request.run_id, status.active_interrupt_id, decision
    )
    assert record.outcome is None
    restarted, _ = open_service(fixture.workspace)
    result = restarted.continue_run(request.run_id)
    assert result.status == "completed"
    assert repository.get_decision(decision.decision_id).outcome == "applied"


def test_missing_checkpoint_after_progress_fails_closed(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, _, request, _ = _setup(fixture)
    (fixture.workspace.root / ".nemu" / "review-checkpoints.sqlite3").unlink()
    with pytest.raises(StorageError):
        service.status(request.run_id)


def test_generic_decision_cannot_replace_native_concept_authority(tmp_path) -> None:
    from dataclasses import replace

    from nemu_graph.services.revision_dependencies import (
        ConceptSlotState,
        snapshot_payload,
    )

    fixture = make_review_fixture(tmp_path)
    service, repository = open_service(fixture.workspace)
    target = ConceptReviewTargetV1(
        slot="costume",
        entry=VersionRef(id=uuid4(), version=1),
        approval=VersionRef(id=uuid4(), version=1),
        candidate_id=uuid4(),
    )
    snapshot = replace(
        fixture.snapshot,
        concept_slots=(
            ConceptSlotState(slot="costume", version="1", digest="d" * 64),
        ),
    )
    request = start_request(fixture, target)
    service.start(
        request,
        json.dumps(
            snapshot_payload(snapshot),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8"),
    )
    status = service.status(request.run_id)
    decision = decision_for(status, fixture.head, action="approve")
    with pytest.raises(WorkflowConflictError):
        service.decide(
            request.run_id, status.active_interrupt_id or "", decision
        )


def _setup(fixture):
    service, repository = open_service(fixture.workspace)
    request = start_request(
        fixture, PageReviewTargetV1(page_id=fixture.page_ids[0])
    )
    status = service.start(request, baseline_bytes(fixture))
    return service, repository, request, status
