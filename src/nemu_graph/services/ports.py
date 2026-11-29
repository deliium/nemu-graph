"""Application-facing storage ports.

Protocols are structural and synchronous; concrete adapters live in
``nemu_graph.repositories`` and never leak connections or staging paths.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from nemu_graph.domain.assets import AssetManifest, CatalogBlobRef
from nemu_graph.domain.editor_map import EditorMap
from nemu_graph.domain.project import Project
from nemu_graph.domain.revision_bundle import ProjectRevision, ReviewDecision, Revision
from nemu_graph.domain.revisions import (
    ArtifactKind,
    ArtifactRef,
    ProjectDescriptor,
    RevisionManifest,
)
from nemu_graph.domain.storyboard import Storyboard
from nemu_graph.domain.values import RevisionOrigin
from nemu_graph.generation.models import LLMRequest, LLMResult, RenderRequest, RenderResult


class ArtifactStore(Protocol):
    def put(self, kind: ArtifactKind, suffix: str, data: bytes) -> ArtifactRef: ...

    def read(self, ref: ArtifactRef) -> bytes: ...


class ArtifactVerifier(Protocol):
    """Streaming verification that never retains large media in memory."""

    def verify(self, ref: ArtifactRef) -> None: ...

    def verify_catalog_blob(self, ref: CatalogBlobRef) -> None: ...


class RevisionTransaction(Protocol):
    """A scoped compare-and-swap publication of one logical revision."""

    def commit(
        self,
        revision_id: UUID,
        storyboard: Storyboard,
        artifacts: Sequence[ArtifactRef],
    ) -> RevisionManifest: ...


class ProjectRevisionTransaction(Protocol):
    """A scoped compare-and-swap publication of one v2 project bundle."""

    def commit(
        self,
        revision_id: UUID,
        project: Project,
        assets: AssetManifest,
        editor_map: EditorMap,
        *,
        origin: RevisionOrigin,
        reviews: Sequence[ReviewDecision] = (),
    ) -> Revision: ...


class ProjectStore(Protocol):
    def descriptor(self) -> ProjectDescriptor: ...

    def head_revision_id(self) -> UUID | None: ...

    def load_revision(
        self,
        revision_id: UUID,
    ) -> tuple[RevisionManifest, Storyboard] | tuple[Revision, Project]: ...

    def load_project_revision(self, revision_id: UUID) -> ProjectRevision: ...

    def revision_transaction(self, expected_head: UUID | None) -> RevisionTransaction: ...

    def project_revision_transaction(
        self,
        expected_head: UUID | None,
        verifier: ArtifactVerifier,
    ) -> ProjectRevisionTransaction: ...


class LLMProvider(Protocol):
    def generate(self, request: LLMRequest) -> LLMResult: ...


class RenderBackend(Protocol):
    def render(self, request: RenderRequest) -> RenderResult: ...
