"""Application-facing storage ports.

Protocols are structural and synchronous; concrete adapters live in
``nemu_graph.repositories`` and never leak connections or staging paths.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from nemu_graph.domain.revisions import (
    ArtifactKind,
    ArtifactRef,
    ProjectDescriptor,
    RevisionManifest,
)
from nemu_graph.domain.storyboard import Storyboard
from nemu_graph.generation.models import LLMRequest, LLMResult, RenderRequest, RenderResult


class ArtifactStore(Protocol):
    def put(self, kind: ArtifactKind, suffix: str, data: bytes) -> ArtifactRef: ...

    def read(self, ref: ArtifactRef) -> bytes: ...


class RevisionTransaction(Protocol):
    """A scoped compare-and-swap publication of one logical revision."""

    def commit(
        self,
        revision_id: UUID,
        storyboard: Storyboard,
        artifacts: Sequence[ArtifactRef],
    ) -> RevisionManifest: ...


class ProjectStore(Protocol):
    def descriptor(self) -> ProjectDescriptor: ...

    def head_revision_id(self) -> UUID | None: ...

    def load_revision(self, revision_id: UUID) -> tuple[RevisionManifest, Storyboard]: ...

    def revision_transaction(self, expected_head: UUID | None) -> RevisionTransaction: ...


class LLMProvider(Protocol):
    def generate(self, request: LLMRequest) -> LLMResult: ...


class RenderBackend(Protocol):
    def render(self, request: RenderRequest) -> RenderResult: ...
