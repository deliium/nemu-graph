"""Application-facing storage ports.

Protocols are structural and synchronous; concrete adapters live in
``nemu_graph.repositories`` and never leak connections or staging paths.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from nemu_graph.domain.assets import AssetManifest, CatalogBlobRef
from nemu_graph.domain.concepts import ConceptApprovalPublication
from nemu_graph.domain.editor_map import EditorMap
from nemu_graph.domain.execution import ExecutionControl
from nemu_graph.domain.incremental_review import (
    AcceptedRevisionV1,
    AttemptRecordV1,
    CandidateManifestV1,
    DecisionRecordV1,
    GenerationRequirementV1,
    ReviewRunRecordV1,
    RevisionDecisionV1,
    RevisionReviewStartV1,
    RoundRecordV1,
    StageReceiptV1,
)
from nemu_graph.domain.project import Project
from nemu_graph.domain.render_drafts import (
    PreparedRenderInputV1,
    RenderJobV1,
    RenderManifestV1,
    RenderParametersV1,
    RenderProvenanceV1,
    RenderReferenceV1,
)
from nemu_graph.domain.render_recipes import RenderRecipeV1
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


@dataclass(frozen=True, slots=True)
class RenderOutputRef:
    filename: str
    subfolder: str
    type: str = "output"


@dataclass(frozen=True, slots=True)
class RenderPreflight:
    """Transient bound workflow after reference names are resolved."""

    bound_workflow: dict[str, dict[str, object]]
    workflow_sha256: str
    endpoint_digest: str


@dataclass(frozen=True, slots=True)
class RenderSubmission:
    accepted: bool
    uncertain: bool = False


@dataclass(frozen=True, slots=True)
class RenderObservation:
    state: str
    progress: int | None = None
    output: RenderOutputRef | None = None


class RenderJobBackend(Protocol):
    """Durable, job-aware renderer capability used by the coordinator."""

    async def preflight(
        self,
        prepared: PreparedRenderInputV1,
        recipe: RenderRecipeV1,
        prompt_id: UUID,
    ) -> RenderPreflight: ...

    async def submit(
        self,
        preflight: RenderPreflight,
        prompt_id: UUID,
        draft_id: UUID,
    ) -> RenderSubmission: ...

    async def observe(self, prompt_id: UUID) -> RenderObservation: ...

    async def fetch_output(self, prompt_id: UUID, output: RenderOutputRef) -> bytes: ...

    async def cancel(self, prompt_id: UUID) -> bool: ...


class RenderJobStore(Protocol):
    """Durable project-side draft ledger with compare-and-swap transitions."""

    def get(self, draft_id: UUID) -> RenderJobV1 | None: ...

    def reserve(
        self,
        *,
        draft_id: UUID,
        prompt_id: UUID,
        parent_draft_id: UUID | None,
        selector_fingerprint: str,
        request_fingerprint: str,
        provenance: RenderProvenanceV1,
        parameters: RenderParametersV1,
        references: tuple[RenderReferenceV1, ...],
        endpoint_digest: str,
    ) -> tuple[RenderJobV1, bool]: ...

    def claim_dispatch(
        self,
        draft_id: UUID,
        *,
        expected_revision: int,
        workflow_sha256: str,
    ) -> RenderJobV1 | None: ...

    def record_observation(
        self,
        draft_id: UUID,
        *,
        expected_revision: int,
        state: str,
        last_code: str | None = None,
    ) -> RenderJobV1: ...

    def request_cancel(self, draft_id: UUID) -> RenderJobV1: ...

    def acknowledge_cancel(self, draft_id: UUID, *, outcome: str) -> RenderJobV1: ...

    def publish(
        self,
        draft_id: UUID,
        *,
        expected_revision: int,
        manifest_id: str,
        media_sha256: str,
        expected_head: UUID | None,
    ) -> RenderJobV1: ...


class RenderArtifactStore(Protocol):
    def stage_candidate(self, job: RenderJobV1, output_bytes: bytes) -> RenderManifestV1: ...

    def verify_candidate(self, job: RenderJobV1) -> RenderManifestV1: ...

    def read_published_manifest(self, job: RenderJobV1) -> RenderManifestV1: ...

    def read_published_media(self, job: RenderJobV1, media_id: str) -> bytes: ...


class RevisionReviewStore(Protocol):
    """Durable review ledger and verified candidate boundary."""

    def schema_version(self) -> int | None: ...

    def has_progress(self) -> bool: ...

    def register_run(self, start: RevisionReviewStartV1) -> ReviewRunRecordV1: ...

    def set_policy(self, run_id: UUID, policy: str) -> str: ...

    def get_policy(self, run_id: UUID) -> str | None: ...

    def store_baseline(self, run_id: UUID, data: bytes) -> str: ...

    def get_baseline(self, run_id: UUID) -> bytes: ...

    def get_run(self, run_id: UUID) -> ReviewRunRecordV1 | None: ...

    def require_run(self, run_id: UUID) -> ReviewRunRecordV1: ...

    def start_round(
        self,
        *,
        run_id: UUID,
        round: int,
        review_id: UUID,
        candidate_id: UUID,
        candidate_digest: str,
        materialization_parent: UUID | None,
        accepted_parent: UUID | None,
    ) -> RoundRecordV1: ...

    def get_round(self, run_id: UUID, round: int) -> RoundRecordV1 | None: ...

    def close_round(self, run_id: UUID, round: int, status: str) -> None: ...

    def journal_decision(
        self,
        run_id: UUID,
        interrupt_id: str | None,
        decision: RevisionDecisionV1,
    ) -> DecisionRecordV1: ...

    def get_decision(self, decision_id: UUID) -> DecisionRecordV1 | None: ...

    def record_outcome(self, decision_id: UUID, outcome: str) -> DecisionRecordV1: ...

    def set_status(self, run_id: UUID, status: str, *, error_code: str | None = None) -> None: ...

    def set_interrupt(self, run_id: UUID, interrupt_id: str | None, kind: str | None) -> None: ...

    def find_round_decision(self, run_id: UUID, round: int) -> DecisionRecordV1 | None: ...

    def accept(
        self, decision: DecisionRecordV1, manifest: CandidateManifestV1
    ) -> AcceptedRevisionV1: ...

    def reject(self, decision: DecisionRecordV1) -> None: ...

    def accepted(self, chapter_id: UUID) -> AcceptedRevisionV1 | None: ...

    def put_candidate(
        self, manifest: CandidateManifestV1, members: Mapping[str, bytes]
    ) -> tuple[CandidateManifestV1, str]: ...

    def get_candidate(self, candidate_id: UUID) -> tuple[CandidateManifestV1, bytes] | None: ...

    def read_member(self, candidate_id: UUID, member_id: str) -> bytes: ...

    def record_stage(self, receipt: StageReceiptV1) -> None: ...

    def stages(self, run_id: UUID, round: int | None = None) -> tuple[StageReceiptV1, ...]: ...

    def reserve_attempt(
        self,
        *,
        run_id: UUID,
        round: int,
        effect_key: str,
        stage: str,
        node_scope: str,
    ) -> AttemptRecordV1: ...

    def complete_attempt(
        self,
        *,
        run_id: UUID,
        round: int,
        effect_key: str,
        ordinal: int,
        state: str,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        latency_ms: int | None = None,
        error_code: str | None = None,
    ) -> AttemptRecordV1: ...

    def attempts(self, run_id: UUID) -> tuple[AttemptRecordV1, ...]: ...

    def record_requirement(self, requirement: GenerationRequirementV1) -> None: ...

    def get_requirement(self, requirement_id: UUID) -> GenerationRequirementV1 | None: ...

    def store_render_media(self, digest: str, data: bytes) -> None: ...

    def read_render_media(self, digest: str) -> bytes: ...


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
