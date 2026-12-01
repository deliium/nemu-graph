"""Application-facing storage ports.

Protocols are structural and synchronous; concrete adapters live in
``nemu_graph.repositories`` and never leak connections or staging paths.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from nemu_graph.domain.assets import AssetManifest, CatalogBlobRef
from nemu_graph.domain.concepts import ConceptApprovalPublication
from nemu_graph.domain.editor_map import EditorMap
from nemu_graph.domain.execution import ExecutionControl
from nemu_graph.domain.project import Project
from nemu_graph.domain.revision_bundle import ProjectRevision, ReviewDecision, Revision
from nemu_graph.domain.revisions import (
    ArtifactKind,
    ArtifactRef,
    ProjectDescriptor,
    RevisionManifest,
)
from nemu_graph.domain.storyboard import Storyboard
from nemu_graph.domain.structural_nemu import (
    CachedStructuralPageV1,
    StructuralManifestV1,
    StructuralPageBlobRefV1,
    StructuralPageLayoutV1,
)
from nemu_graph.domain.values import RevisionOrigin
from nemu_graph.generation.models import (
    LLMRequest,
    LLMResult,
    RenderRequest,
    RenderResult,
    StructuredLLMRequest,
    StructuredLLMResult,
)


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
        concept_approval: ConceptApprovalPublication | None = None,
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


class StructuredLLMProvider(Protocol):
    """A single-attempt structured call; retries live in the gateway."""

    def generate_structured(
        self,
        request: StructuredLLMRequest,
        execution: ExecutionControl,
    ) -> StructuredLLMResult: ...


@dataclass(frozen=True, slots=True)
class ScriptSpan:
    """One deterministic, ordered span of an explicit script source."""

    span_id: str
    text: str


@dataclass(frozen=True, slots=True)
class ScriptSource:
    """A bounded explicit script file and its exact content fingerprint."""

    relative_path: str
    sha256: str
    spans: tuple[ScriptSpan, ...]


@dataclass(frozen=True, slots=True)
class MarkdownSource:
    """The exact, validated bytes of one owned Markdown chapter."""

    relative_path: str
    sha256: str
    data: bytes


@dataclass(frozen=True, slots=True)
class ContinuitySource:
    """The exact, validated bytes of one owned continuity evidence document."""

    relative_path: str
    sha256: str
    data: bytes


class RenderBackend(Protocol):
    def render(self, request: RenderRequest) -> RenderResult: ...


class ConceptMediaCache(Protocol):
    """Cache immutable fixture output by exact request content."""

    def get(self, key: str) -> CatalogBlobRef | None: ...

    def put(self, key: str, ref: CatalogBlobRef) -> CatalogBlobRef: ...


class ConceptBlobStore(Protocol):
    def stage_concept_blob(self, data: bytes, sha256: str) -> CatalogBlobRef: ...

    def read_concept_blob(self, ref: CatalogBlobRef) -> bytes: ...

    def verify_catalog_blob(self, ref: CatalogBlobRef) -> None: ...


class VisualRenderStore(Protocol):
    def stage_visual_render(self, data: bytes, request_sha256: str) -> ArtifactRef: ...

    def verify(self, ref: ArtifactRef) -> None: ...


class StructuralExportStore(Protocol):
    """Immutable, content-addressed structural page and manifest storage."""

    def lookup_page(self, input_sha256: str) -> CachedStructuralPageV1 | None: ...

    def publish_page(
        self,
        layout: StructuralPageLayoutV1,
        *,
        input_sha256: str,
        svg_bytes: bytes,
    ) -> StructuralPageBlobRefV1: ...

    def publish_manifest(self, manifest: StructuralManifestV1) -> str: ...

    def read_manifest(self, manifest_id: str) -> StructuralManifestV1: ...
