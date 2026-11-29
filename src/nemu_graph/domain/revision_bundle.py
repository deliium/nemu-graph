"""Revision bundle, review, and read-result contracts (IO-free)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from nemu_graph.domain.assets import AssetManifest
from nemu_graph.domain.editor_map import EditorMap
from nemu_graph.domain.project import Project
from nemu_graph.domain.revisions import RevisionManifest
from nemu_graph.domain.values import (
    DomainModel,
    NonBlankText,
    RevisionOrigin,
    Sha256,
)


class PageReviewTarget(DomainModel):
    kind: Literal["page"]
    page_id: UUID


class PanelReviewTarget(DomainModel):
    kind: Literal["panel"]
    panel_id: UUID


ReviewTarget = Annotated[
    PageReviewTarget | PanelReviewTarget,
    Field(discriminator="kind"),
]


class ReviewDecision(DomainModel):
    id: UUID
    reviewer_id: UUID
    target: ReviewTarget
    decision: Literal["approve", "request_changes"]
    note: NonBlankText | None = None


class Revision(DomainModel):
    """Schema v2 manifest binding a creative document to both sidecars."""

    schema_version: Literal[2]
    project_id: UUID
    revision_id: UUID
    parent_revision_id: UUID | None
    storyboard_sha256: Sha256
    assets_sha256: Sha256
    editor_map_sha256: Sha256
    origin: RevisionOrigin
    reviews: tuple[ReviewDecision, ...] = ()

    @field_validator("schema_version", mode="before")
    @classmethod
    def _version_is_exact_integer(cls, value: object) -> object:
        if type(value) is not int or value != 2:
            raise ValueError("schema_version: unsupported")
        return value

    @model_validator(mode="after")
    def _revision_is_consistent(self) -> Revision:
        if self.parent_revision_id == self.revision_id:
            raise ValueError("parent_revision_id: self_parent")
        if self.origin == "generated" and self.reviews:
            raise ValueError("reviews: generated")
        decision_ids: set[UUID] = set()
        reviewer_targets: set[tuple[UUID, str, UUID]] = set()
        for review in self.reviews:
            if review.id in decision_ids:
                raise ValueError("reviews: duplicate_id")
            decision_ids.add(review.id)
            key = (review.reviewer_id, *_target_key(review.target))
            if key in reviewer_targets:
                raise ValueError("reviews: duplicate_reviewer_target")
            reviewer_targets.add(key)
        return self


@dataclass(frozen=True, slots=True)
class ProjectRevision:
    """A fully validated v2 read result, independent of storage details."""

    manifest: RevisionManifest | Revision
    project: Project
    assets: AssetManifest
    editor_map: EditorMap


def _target_key(target: PageReviewTarget | PanelReviewTarget) -> tuple[str, UUID]:
    if isinstance(target, PageReviewTarget):
        return ("page", target.page_id)
    return ("panel", target.panel_id)


def validate_revision(project: Project, revision: Revision) -> None:
    """Resolve review targets inside the reviewed creative snapshot."""

    if revision.project_id != project.id:
        raise ValueError("revision project id does not match")
    page_ids = {page.id for chapter in project.chapters for page in chapter.pages}
    panel_ids = {
        panel.id for chapter in project.chapters for page in chapter.pages for panel in page.panels
    }
    for review in revision.reviews:
        kind, identifier = _target_key(review.target)
        catalog = page_ids if kind == "page" else panel_ids
        if identifier not in catalog:
            raise ValueError("review target: unresolved")
