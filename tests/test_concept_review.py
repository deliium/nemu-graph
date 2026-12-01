"""Explicit human approval, exact replay, and creative-head protection."""

from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

import pytest
from test_concept_planning import evidence as evidence
from test_concept_storage import _publish

from nemu_graph.domain.concepts import (
    ConceptReviewCommandV1,
    approval_revision_id,
    concept_review_id,
)
from nemu_graph.domain.values import VersionRef
from nemu_graph.errors import (
    ConceptAncestryUnverifiedError,
    InvalidDataError,
    StorageError,
    WorkflowConflictError,
    WorkflowInterruptedError,
)
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.services.concept_review import (
    ConceptReviewService,
    _approval_child,
    brief_subject,
    current_entry,
)


def _review(evidence, session):
    workspace = evidence[0]
    files = FilesystemArtifactStore(workspace)
    projects = SQLiteProjectStore.open(workspace, files)
    return ConceptReviewService(projects, session.concept_store, files, files)


def _command(request, published, projects, action="approve"):
    base = projects.load_project_revision(request.revision_id)
    return ConceptReviewCommandV1(
        decision_id=uuid4(),
        review_id=concept_review_id(request.run_id, 0, published.package_id),
        expected_head=request.revision_id,
        expected_entry=current_entry(base.assets, brief_subject(published.package)),
        candidate=published.package.review_set()[0].ref,
        action=action,
        reviewer_id=uuid4(),
        note="Please shorten the sleeve" if action == "revise" else None,
    )


def test_approval_is_explicit_and_replay_leaves_canonical_history_intact(evidence) -> None:
    workspace, repo, projects, *_ = evidence
    request, published, *_ = _publish(evidence)
    command = _command(request, published, projects)
    base = projects.load_project_revision(request.revision_id)
    files = FilesystemArtifactStore(workspace)
    working = workspace.root / "krita" / "working.kra"
    working.write_bytes(b"artist working file")
    with repo.open(initialize=False) as session:
        service = _review(evidence, session)
        intent = service.reserve(request.run_id, 0, "interrupt", command)
        assert projects.head_revision_id() == request.revision_id
        selection = service._selection(intent)
        candidate = _approval_child(base, selection, command)
        transaction = SQLiteProjectStore.open(workspace, files).project_revision_transaction(
            command.expected_head, files
        )
        with pytest.raises(InvalidDataError):
            transaction.commit(
                approval_revision_id(command.decision_id),
                base.project,
                candidate.assets,
                candidate.editor,
                origin="artist",
            )
        result = service.apply(intent)
        child = projects.load_project_revision(result.revision_id)
        assert child.project == base.project
        assert child.editor_map.pages == base.editor_map.pages
        assert child.assets.visual_bible.approvals[-1].id == command.decision_id
        assert result.entry == current_entry(child.assets, brief_subject(published.package))
        assert service.verify_descendant(command.expected_head, result.revision_id)
        assert service.apply(intent) == result
        assert service.reserve(request.run_id, 0, "interrupt", command).result == result
        with pytest.raises(WorkflowConflictError):
            service.reserve(request.run_id, 0, "old interrupt", command)
        with pytest.raises(WorkflowConflictError):
            service.reserve(
                request.run_id, 0, "interrupt", command.model_copy(update={"note": "try again"})
            )
    assert working.read_bytes() == b"artist working file"
    assert projects.load_project_revision(request.revision_id) == base


def test_approval_recovers_when_effect_acknowledgment_fails(evidence, monkeypatch) -> None:
    _, repo, projects, *_ = evidence
    request, published, *_ = _publish(evidence)
    command = _command(request, published, projects)
    revision_id = approval_revision_id(command.decision_id)
    with repo.open(initialize=False) as session:
        service = _review(evidence, session)
        intent = service.reserve(request.run_id, 0, "interrupt", command)

        def fail(*args, **kwargs):
            raise StorageError("test acknowledgement failure")

        with monkeypatch.context() as patch:
            patch.setattr(session.concept_store, "finish_decision", fail)
            with pytest.raises(WorkflowInterruptedError):
                service.apply(intent)
        assert projects.head_revision_id() == revision_id
        with pytest.raises(ConceptAncestryUnverifiedError):
            service.verify_descendant(request.revision_id, revision_id)
        assert service.apply(intent).revision_id == revision_id
        assert service.verify_descendant(request.revision_id, revision_id)


def test_reject_and_revise_leave_head_unchanged(evidence) -> None:
    _, repo, projects, *_ = evidence
    request, published, *_ = _publish(evidence)
    other, other_package, *_ = _publish(evidence, replace(request, run_id=uuid4()))
    with repo.open(initialize=False) as session:
        service = _review(evidence, session)
        for run, artifact, action in (
            (request, published, "reject"),
            (other, other_package, "revise"),
        ):
            command = _command(run, artifact, projects, action)
            wrong = command.model_copy(update={"candidate": VersionRef(id=uuid4(), version=1)})
            with pytest.raises(WorkflowConflictError):
                service.reserve(run.run_id, 0, "interrupt", wrong)
            assert session.concept_store.get_decision(command.decision_id) is None
            intent = service.reserve(run.run_id, 0, "interrupt", command)
            result = service.apply(intent)
            assert result.outcome == "applied"
            assert result.revision_id is None
            assert projects.head_revision_id() == request.revision_id
            stored = session.concept_store.get_decision(command.decision_id)
            assert (stored.rejection is not None) == (action == "reject")


def test_creative_cas_does_not_publish_a_second_contender(evidence) -> None:
    _, repo, projects, *_ = evidence
    request, published, *_ = _publish(evidence)
    contender, contender_package, *_ = _publish(evidence, replace(request, run_id=uuid4()))
    with repo.open(initialize=False) as session:
        service = _review(evidence, session)
        first = service.reserve(request.run_id, 0, "first", _command(request, published, projects))
        second = service.reserve(
            contender.run_id, 0, "second", _command(contender, contender_package, projects)
        )
        winner = service.apply(first)
        assert service.apply(second).outcome == "conflict"
        assert service.apply(second).outcome == "conflict"
        assert projects.head_revision_id() == winner.revision_id
