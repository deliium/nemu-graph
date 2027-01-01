"""Immutable composition storage, content addressing, and approval records."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import composition_support as compose
import pytest

from nemu_graph.domain.panel_composition import PanelCompositionV1, composition_digest
from nemu_graph.errors import InvalidDataError, NotFoundError, StorageError
from nemu_graph.repositories.composition_plans import CompositionPlanRepository
from nemu_graph.repositories.workspace import Workspace


def _repository(tmp_path: Path) -> CompositionPlanRepository:
    return CompositionPlanRepository(Workspace(tmp_path))


def test_plan_and_guide_are_content_addressed(tmp_path: Path) -> None:
    plan, guide = compose.make_plan()
    repository = _repository(tmp_path)
    digest = repository.publish_plan(plan)
    repository.publish_guide(plan.guide, guide)
    assert digest == composition_digest(plan)
    assert (tmp_path / repository.plan_path(digest)).is_file()
    assert (tmp_path / repository.guide_path(plan.guide.sha256)).is_file()
    assert repository.read_plan(digest) == plan
    assert repository.read_guide(plan) == guide


def test_new_revision_does_not_destroy_the_old_plan(tmp_path: Path) -> None:
    plan, guide = compose.make_plan()
    repository = _repository(tmp_path)
    first = repository.publish_plan(plan)
    repository.publish_guide(plan.guide, guide)
    moved_payload = plan.model_dump(mode="python")
    moved_payload["elements"][0]["bbox"] = {"x0": 70, "y0": 260, "x1": 920, "y1": 760}
    moved = PanelCompositionV1.model_validate(moved_payload)
    second = repository.publish_plan(moved)
    assert first != second
    assert repository.read_plan(first) == plan
    assert repository.read_plan(second) == moved


def test_tampered_plan_leaf_is_rejected(tmp_path: Path) -> None:
    plan, _ = compose.make_plan()
    repository = _repository(tmp_path)
    digest = repository.publish_plan(plan)
    path = tmp_path / repository.plan_path(digest)
    path.write_bytes(path.read_bytes().replace(b'"bus"', b'"van"', 1))
    with pytest.raises(StorageError):
        repository.read_plan(digest)


def test_missing_plan_is_not_found(tmp_path: Path) -> None:
    with pytest.raises(NotFoundError):
        _repository(tmp_path).read_plan("0" * 64)


def test_guide_digest_and_dimensions_are_verified(tmp_path: Path) -> None:
    plan, guide = compose.make_plan()
    repository = _repository(tmp_path)
    with pytest.raises(InvalidDataError):
        repository.publish_guide(plan.guide, guide + b"x")
    repository.publish_guide(plan.guide, guide)
    path = tmp_path / repository.guide_path(plan.guide.sha256)
    path.write_bytes(path.read_bytes() + b"x")
    with pytest.raises(StorageError):
        repository.read_guide(plan)


def test_approvals_are_exact_and_stale_detection_is_possible(tmp_path: Path) -> None:
    plan, guide = compose.make_plan()
    repository = _repository(tmp_path)
    digest = repository.publish_plan(plan)
    repository.publish_guide(plan.guide, guide)
    approval = compose.approve(plan)
    repository.publish_approval(approval)
    approvals = repository.read_approvals(digest)
    assert approvals == (approval,)
    stale = compose.approve(plan, guide_sha256="f" * 64).model_copy(
        update={"decision_id": UUID("d0000000-0000-4000-8000-000000000002")}
    )
    repository.publish_approval(stale)
    assert len(repository.read_approvals(digest)) == 2
