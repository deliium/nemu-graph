"""Durable review ledger, crash-safe acceptance, and retry accounting."""

from __future__ import annotations

from uuid import uuid4

import pytest
import support
from review_support import (
    baseline_bytes,
    decision_for,
    make_review_fixture,
    open_service,
    start_request,
)

from nemu_graph.domain.incremental_review import PageReviewTargetV1
from nemu_graph.errors import RetryExhaustedError, StorageError, WorkflowConflictError
from nemu_graph.repositories.revision_reviews import RevisionReviewRepository
from nemu_graph.repositories.sqlite import SQLiteProjectStore


def _start(fixture):
    service, repository = open_service(fixture.workspace)
    request = start_request(
        fixture, PageReviewTargetV1(page_id=fixture.page_ids[0])
    )
    status = service.start(request, baseline_bytes(fixture))
    return service, repository, request, status


def test_initialization_is_additive_and_read_only_stays_empty(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    repository = RevisionReviewRepository(fixture.workspace)
    assert repository.schema_version() is None
    assert repository.get_run(uuid4()) is None
    assert repository.has_progress() is False
    repository.initialize()
    repository.initialize()
    assert repository.schema_version() == 1
    assert repository.has_progress() is False


def test_unknown_review_schema_fails_closed(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    import sqlite3

    connection = sqlite3.connect(fixture.workspace.root / ".nemu" / "state.sqlite3")
    connection.execute(
        "CREATE TABLE revision_review_schema (singleton INTEGER PRIMARY KEY, version INTEGER)"
    )
    connection.execute(
        "INSERT INTO revision_review_schema (singleton, version) VALUES (1, 9)"
    )
    connection.commit()
    connection.close()
    repository = RevisionReviewRepository(fixture.workspace)
    with pytest.raises(StorageError):
        repository.schema_version()


def test_duplicate_round_intent_and_identical_replay(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository, request, status = _start(fixture)
    first = decision_for(status, fixture.head, action="approve")
    repository.journal_decision(request.run_id, status.active_interrupt_id, first)
    assert (
        repository.journal_decision(
            request.run_id, status.active_interrupt_id, first
        ).decision_id
        == first.decision_id
    )
    second = decision_for(status, fixture.head, action="approve")
    with pytest.raises(WorkflowConflictError):
        repository.journal_decision(
            request.run_id, status.active_interrupt_id, second
        )


def test_acceptance_loses_to_a_creative_head_writer(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository, request, status = _start(fixture)
    artifacts = support.FilesystemArtifactStore(fixture.workspace)
    store = SQLiteProjectStore.open(fixture.workspace, artifacts)
    revision = store.load_project_revision(fixture.head)
    new_head = uuid4()
    store.project_revision_transaction(fixture.head, artifacts).commit(
        new_head,
        revision.project,
        revision.assets.model_copy(update={"revision_id": new_head}),
        revision.editor_map.model_copy(update={"revision_id": new_head}),
        origin="artist",
    )
    decision = decision_for(status, fixture.head, action="approve")
    result = service.decide(request.run_id, status.active_interrupt_id, decision)
    assert result.status == "failed"
    assert result.error_code == "workflow_conflict"
    assert repository.accepted(fixture.chapter_id) is None


def test_rejection_never_moves_the_accepted_pointer(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository, request, status = _start(fixture)
    decision = decision_for(status, fixture.head, action="reject")
    result = service.decide(request.run_id, status.active_interrupt_id, decision)
    assert result.status == "rejected"
    assert repository.accepted(fixture.chapter_id) is None


def test_retry_reservation_uses_one_credit_per_effect(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository, request, status = _start(fixture)
    first = repository.reserve_attempt(
        run_id=request.run_id,
        round=0,
        effect_key="a" * 64,
        stage="direction",
        node_scope="page-1",
    )
    assert first.credit_consumed is False
    second = repository.reserve_attempt(
        run_id=request.run_id,
        round=0,
        effect_key="a" * 64,
        stage="direction",
        node_scope="page-1",
    )
    assert second.credit_consumed is True
    assert second.ordinal == 2
    repository.complete_attempt(
        run_id=request.run_id,
        round=0,
        effect_key="a" * 64,
        ordinal=2,
        state="failed",
        error_code="provider_unavailable",
    )


def test_zero_retry_budget_exhausts_without_spending_initial_attempt(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository = open_service(fixture.workspace)
    request = start_request(
        fixture, PageReviewTargetV1(page_id=fixture.page_ids[0]), retry_budget=0
    )
    service.start(request, baseline_bytes(fixture))
    repository.reserve_attempt(
        run_id=request.run_id,
        round=0,
        effect_key="b" * 64,
        stage="direction",
        node_scope="page-1",
    )
    with pytest.raises(RetryExhaustedError):
        repository.reserve_attempt(
            run_id=request.run_id,
            round=0,
            effect_key="b" * 64,
            stage="direction",
            node_scope="page-1",
        )


def test_krita_sentinel_is_never_touched_by_acceptance(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    sentinel = fixture.workspace.root / "krita" / "page-001.kra"
    before = sentinel.read_bytes()
    service, repository, request, status = _start(fixture)
    decision = decision_for(status, fixture.head, action="approve")
    result = service.decide(request.run_id, status.active_interrupt_id, decision)
    assert result.status == "completed"
    assert sentinel.read_bytes() == before
    assert repository.accepted(fixture.chapter_id) is not None
