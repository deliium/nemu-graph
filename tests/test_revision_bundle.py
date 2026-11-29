"""Revision bundle and review decision contract tests."""

from __future__ import annotations

from uuid import UUID

import pytest
from pydantic import ValidationError
from support import PAGE_1, PANEL_LEFT, PROJECT_ID, REVIEWER_ID, REVISION_ID, two_page_project

from nemu_graph.domain.revision_bundle import (
    PageReviewTarget,
    PanelReviewTarget,
    ReviewDecision,
    Revision,
    validate_revision,
)

REVIEW_ID = UUID("c0000000-0000-4000-8000-000000000002")


def _review(
    *,
    review_id: UUID = REVIEW_ID,
    reviewer_id: UUID = REVIEWER_ID,
    target: PageReviewTarget | PanelReviewTarget | None = None,
    decision: str = "approve",
) -> ReviewDecision:
    return ReviewDecision(
        id=review_id,
        reviewer_id=reviewer_id,
        target=target or PageReviewTarget(kind="page", page_id=PAGE_1),
        decision=decision,  # type: ignore[arg-type]
    )


def _revision(**overrides: object) -> Revision:
    values: dict[str, object] = {
        "schema_version": 2,
        "project_id": PROJECT_ID,
        "revision_id": REVISION_ID,
        "parent_revision_id": None,
        "storyboard_sha256": "a" * 64,
        "assets_sha256": "b" * 64,
        "editor_map_sha256": "c" * 64,
        "origin": "artist",
        "reviews": (),
    }
    values.update(overrides)
    return Revision.model_validate(values)


def test_revision_and_review_targets_are_validated() -> None:
    project = two_page_project()
    revision = _revision(reviews=(_review(),))

    validate_revision(project, revision)
    assert revision.reviews[0].target.kind == "page"


def test_unresolved_review_targets_are_rejected() -> None:
    project = two_page_project()
    revision = _revision(
        reviews=(_review(target=PanelReviewTarget(kind="panel", panel_id=UUID(int=0))),)
    )

    with pytest.raises(ValueError):
        validate_revision(project, revision)

    page_target = _review(target=PageReviewTarget(kind="page", page_id=UUID(int=0)))
    with pytest.raises(ValueError):
        validate_revision(project, _revision(reviews=(page_target,)))


def test_panel_targets_resolve() -> None:
    project = two_page_project()
    revision = _revision(
        reviews=(_review(target=PanelReviewTarget(kind="panel", panel_id=PANEL_LEFT)),)
    )

    validate_revision(project, revision)


def test_self_parent_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _revision(parent_revision_id=REVISION_ID)


def test_generated_revisions_carry_no_reviews() -> None:
    with pytest.raises(ValidationError):
        _revision(origin="generated", reviews=(_review(),))


def test_duplicate_decisions_and_reviewer_target_pairs_are_rejected() -> None:
    with pytest.raises(ValidationError):
        _revision(reviews=(_review(), _review()))

    second = _review(review_id=UUID("c0000000-0000-4000-8000-000000000003"))
    with pytest.raises(ValidationError):
        _revision(reviews=(_review(), second))


def test_schema_version_requires_an_exact_integer() -> None:
    for version in [True, 2.0, 1, 3, "2", None]:
        with pytest.raises(ValidationError):
            _revision(schema_version=version)
