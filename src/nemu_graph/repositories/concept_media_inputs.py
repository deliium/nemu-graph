"""Exclusive publication of the v1-07 artist-media input for API snapshots."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from uuid import UUID

from nemu_graph.errors import StorageError, WorkflowConflictError
from nemu_graph.repositories.workspace import Workspace, owned_path, publish_exclusive


@dataclass(frozen=True, slots=True)
class PublishedConceptMediaInput:
    relative: str
    sha256: str
    reused: bool


def publish_concept_media_input(
    workspace: Workspace,
    command_id: UUID,
    data: bytes,
) -> PublishedConceptMediaInput:
    """Publish one command-scoped media input without replacing existing bytes."""

    relative = f"visual_bible/inputs/{command_id}-media.json"
    path = owned_path(workspace.root, relative)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise StorageError("concept media input directory could not be created") from None
    digest = hashlib.sha256(data).hexdigest()
    try:
        publish_exclusive(path, data)
        return PublishedConceptMediaInput(relative=relative, sha256=digest, reused=False)
    except FileExistsError:
        try:
            existing = path.read_bytes()
        except OSError:
            raise StorageError("concept media input could not be read") from None
        if existing != data:
            raise WorkflowConflictError(
                "concept media input conflicts with existing bytes"
            ) from None
        return PublishedConceptMediaInput(relative=relative, sha256=digest, reused=True)
    except OSError:
        raise StorageError("concept media input could not be published") from None


__all__ = ["PublishedConceptMediaInput", "publish_concept_media_input"]
