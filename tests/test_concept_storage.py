"""Concept registry and package verification through real effects SQLite."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from uuid import uuid4

import pytest
from test_concept_planning import _bind, _prepare, _reply_body
from test_concept_planning import evidence as evidence
from test_generation_gateway import _gateway, _reply

from nemu_graph.domain.concepts import (
    ConceptDecisionRecordV1,
    ConceptDecisionResultV1,
    ConceptRegistrationV1,
    ConceptReviewCommandV1,
    concept_review_id,
)
from nemu_graph.domain.values import SourceProvenance
from nemu_graph.domain.visual_bible import ApprovalDecision
from nemu_graph.errors import NotFoundError, StorageError, WorkflowConflictError
from nemu_graph.generation.models import ConceptReferencePackageV1
from nemu_graph.integrations.fixtures import FixtureConceptRenderBackend, FixtureLLMProvider
from nemu_graph.repositories.concept_sqlite import CONCEPT_TABLES
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.services.concept_media import FixtureConceptMedia, stage_candidates
from nemu_graph.services.concept_planning import (
    concept_binding,
    plan_brief,
    recover_concept_context,
)
from nemu_graph.transport.workflow_runtime import open_workflow_service


def _publish(evidence, request=None):
    workspace, repository, *_ = evidence
    seed = _bind(evidence)
    record, context, policy, binding = _prepare(seed, request)
    request = context.request
    with repository.open(initialize=True, migrate=True) as session:
        session.run_store.register(
            request, binding=binding, concept=ConceptRegistrationV1(seed=seed)
        )
        store = session.concept_store
        assert not store.has_progress(request.run_id)
        store.put_round_input(request.run_id, record)
        assert store.has_progress(request.run_id)
        gateway = _gateway(
            session.generation_store, FixtureLLMProvider([_reply(_reply_body())]), policy
        )
        planned = plan_brief(record, context, gateway)
        stored_brief = store.put_round(request.run_id, 0, planned)
        assert store.put_round(request.run_id, 0, planned) == stored_brief
        candidates = stage_candidates(
            planned,
            FixtureConceptMedia(FixtureConceptRenderBackend(), store, ConceptReferencePackageV1()),
            0,
            blobs=FilesystemArtifactStore(workspace),
        )
        candidate_round = store.put_round(request.run_id, 0, candidates)
        return request, candidate_round, record, policy, binding


def test_concept_packages_survive_saver_loss_and_preserve_registry_shape(evidence) -> None:
    _, repository, *_ = evidence
    request, candidates, *_ = _publish(evidence)
    with sqlite3.connect(repository.paths.effects) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 8
        encoded = connection.execute(
            "SELECT request_json FROM workflow_run WHERE run_id=?", (str(request.run_id),)
        ).fetchone()[0]
        raw = json.loads(encoded)
        assert raw["schema_version"] == 5
        assert raw["generation_mode"] == "visual-development"
        assert "fixture" not in raw["concept"]
        legacy = connection.execute(
            "SELECT request_json FROM workflow_run WHERE run_id<>?", (str(request.run_id),)
        ).fetchone()[0]
        assert json.loads(legacy)["schema_version"] == 3
    report = open_workflow_service(evidence[0].root).usage(request.run_id).to_dict()
    assert [row["stage"] for row in report["stages"]] == ["concept_brief"]
    assert [row["slot"] for row in report["units"]] == [1]
    repository.paths.checkpoints.unlink()
    with repository.open_concept_read() as reader:
        assert reader.get_round(request.run_id, 0, "candidates") == candidates
    with pytest.raises(StorageError):
        open_workflow_service(evidence[0].root).status(request.run_id)


def test_v6_and_earlier_are_read_only_until_explicit_migration(evidence) -> None:
    _, repository, *_ = evidence
    with sqlite3.connect(repository.paths.effects) as connection:
        for name in reversed(CONCEPT_TABLES):
            connection.execute(f"DROP TABLE {name}")
        connection.execute("PRAGMA user_version=6")
    original = repository.paths.effects.read_bytes()
    with repository.open_concept_read() as reader, pytest.raises(NotFoundError):
        reader.get_seed(uuid4())
    assert repository.paths.effects.read_bytes() == original
    with repository.open(initialize=False, migrate=True) as session:
        assert session.state.effects_schema_version == 8
        assert session.story_plan_store.get_for_run(uuid4()) is None


def test_registration_is_atomic_and_reads_fail_for_missing_rows(evidence) -> None:
    _, repository, *_ = evidence
    seed = _bind(evidence)
    _, context, policy, _ = _prepare(seed)
    request = context.request
    binding = concept_binding(request, policy)
    registration = ConceptRegistrationV1(seed=seed)
    with sqlite3.connect(repository.paths.effects) as connection:
        connection.execute(
            "CREATE TRIGGER reject_registration BEFORE INSERT ON workflow_concept_input "
            "BEGIN SELECT RAISE(ABORT,'forced test rollback'); END"
        )
    with repository.open(initialize=False) as session:
        with pytest.raises(StorageError):
            session.run_store.register(request, binding=binding, concept=registration)
        assert session.run_store.get(request.run_id) is None
        assert session.generation_store.get_binding(request.run_id) is None
    with sqlite3.connect(repository.paths.effects) as connection:
        connection.execute("DROP TRIGGER reject_registration")
    with repository.open(initialize=False) as session:
        session.run_store.register(request, binding=binding, concept=registration)
        assert session.run_store.get(request.run_id) == request
    with sqlite3.connect(repository.paths.effects) as connection:
        connection.execute("DELETE FROM workflow_concept_input")
    with repository.open_concept_read() as reader, pytest.raises(StorageError, match="seed"):
        reader.get_seed(request.run_id)


def test_decision_replay_verifies_exact_consumed_review(evidence) -> None:
    _, repository, *_ = evidence
    request, published, *_ = _publish(evidence)
    candidate = published.package.review_set()[0].ref
    command = ConceptReviewCommandV1(
        decision_id=uuid4(),
        review_id=concept_review_id(request.run_id, 0, published.package_id),
        expected_head=request.revision_id,
        expected_entry=None,
        candidate=candidate,
        action="reject",
        reviewer_id=uuid4(),
    )
    intent = ConceptDecisionRecordV1(
        run_id=request.run_id, round=0, interrupt_id="interrupt", command=command
    )
    with repository.open(initialize=False) as session:
        store = session.concept_store
        assert store.reserve_decision(intent) == intent
        result = ConceptDecisionResultV1(
            decision_id=command.decision_id,
            review_id=command.review_id,
            round=0,
            action="reject",
            outcome="applied",
        )
        rejection = ApprovalDecision(
            id=command.decision_id,
            version=1,
            source=SourceProvenance(kind="authored"),
            variant=published.package.review_set()[0].variant,
            decision="rejected",
            reviewer_id=command.reviewer_id,
        )
        assert store.finish_decision(result, rejection=rejection).result == result
        assert store.reserve_decision(intent).result == result
        alternate = intent.model_copy(
            update={"command": command.model_copy(update={"decision_id": uuid4()})}
        )
        with pytest.raises(WorkflowConflictError):
            store.reserve_decision(alternate)
    with sqlite3.connect(repository.paths.effects) as connection:
        connection.execute("UPDATE workflow_concept_decision SET command_sha256=?", ("0" * 64,))
    with repository.open_concept_read() as reader, pytest.raises(StorageError, match="metadata"):
        reader.get_decision(command.decision_id)


def test_round_recovery_after_source_loss_does_not_dispatch(evidence) -> None:
    workspace, repository, *_ = evidence
    request, _, expected_round, policy, binding = _publish(evidence)
    (workspace.root / "scripts/chapter.md").unlink()
    with repository.open(initialize=False) as session:
        seed = session.concept_store.get_seed(request.run_id).seed
        record = session.concept_store.get_round_input(request.run_id, 0)
        assert record == expected_round
        context = recover_concept_context(request, seed, record, policy, binding)
        provider = FixtureLLMProvider()
        gateway = _gateway(session.generation_store, provider, policy)
        assert plan_brief(record, context, gateway).brief.design is not None
        assert provider.call_count == 0
        with pytest.raises(WorkflowConflictError):
            session.concept_store.put_round_input(
                request.run_id, record.model_copy(update={"cache_key": "0" * 64})
            )
        assert session.run_store.get(replace(request, run_id=uuid4()).run_id) is None


def test_missing_v7_tables_fail_closed(evidence) -> None:
    with sqlite3.connect(evidence[1].paths.effects) as connection:
        connection.execute("DROP TABLE workflow_visual_projection_revision")
    with pytest.raises(StorageError, match="table"), evidence[1].open_concept_read():
        pytest.fail("an incomplete v7 schema opened")
