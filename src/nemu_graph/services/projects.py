"""Read-only project status use case."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from uuid import UUID

from nemu_graph.domain.project import Project
from nemu_graph.services.ports import ProjectStore

_LOGGER = logging.getLogger("nemu_graph.services.projects")


@dataclass(frozen=True, slots=True)
class ProjectStatus:
    project_id: UUID
    head_revision_id: UUID | None
    page_count: int


def inspect_project(store: ProjectStore) -> ProjectStatus:
    """Capture the head once and summarize the immutable revision it names."""

    descriptor = store.descriptor()
    head = store.head_revision_id()
    if head is None:
        page_count = 0
    else:
        _, document = store.load_revision(head)
        if isinstance(document, Project):
            page_count = sum(len(chapter.pages) for chapter in document.chapters)
        else:
            page_count = len(document.pages)

    context: dict[str, object] = {
        "event": "project_inspected",
        "operation": "inspect",
        "project_id": str(descriptor.project_id),
    }
    if head is not None:
        context["revision_id"] = str(head)
    _LOGGER.debug("project inspected", extra=context)
    return ProjectStatus(
        project_id=descriptor.project_id,
        head_revision_id=head,
        page_count=page_count,
    )
