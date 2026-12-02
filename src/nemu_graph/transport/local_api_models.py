"""Typed request/response models for the authenticated local editor API."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from nemu_graph.domain.editor_map import LayerBinding
from nemu_graph.domain.values import NonBlankText, Sha256

API_VERSION = 1


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ErrorBodyV1(_Model):
    code: NonBlankText


class ErrorEnvelopeV1(_Model):
    error: ErrorBodyV1


class CapabilitiesV1(_Model):
    api_version: Literal[1] = 1
    core_version: str
    storyboard_schema_versions: tuple[int, ...]
    artifact_kinds: tuple[str, ...]
    layered_media_types: tuple[str, ...]
    extensions: dict[str, int] = Field(default_factory=dict)


class ProjectSummaryV1(_Model):
    project_id: UUID
    title: NonBlankText
    head_revision_id: UUID | None


class ProjectListV1(_Model):
    projects: tuple[ProjectSummaryV1, ...]


class ArtifactLocatorV1(_Model):
    artifact_id: UUID
    media_type: NonBlankText
    sha256: Sha256
    size_bytes: int


class WorkingRefV1(_Model):
    path: NonBlankText
    artist_revision_id: UUID
    layer_count: int


class PanelViewV1(_Model):
    project_id: UUID
    chapter_id: UUID
    page_id: UUID
    panel_id: UUID
    structural_panel_id: UUID | None
    intent: NonBlankText
    reading_order: int
    geometry: dict[str, int] | None
    camera: dict[str, object] | None
    dialogue_ids: tuple[UUID, ...]
    sfx_ids: tuple[UUID, ...]
    bound: bool


class PanelListV1(_Model):
    panels: tuple[PanelViewV1, ...]


class PageViewV1(_Model):
    project_id: UUID
    chapter_id: UUID
    page_id: UUID
    page_number: int
    requested_revision_id: UUID
    structural_base_revision_id: UUID
    current_head_revision_id: UUID
    compatible: bool
    reading_order: tuple[UUID, ...]
    canvas: dict[str, int] | None
    bound: bool
    structural_manifest_id: str | None
    structural_page_id: UUID | None
    layout_sha256: str | None
    bindings_digest: str | None
    initial_export_id: str | None
    working: WorkingRefV1 | None


class PageListV1(_Model):
    pages: tuple[PageViewV1, ...]
    next_cursor: int | None


class VisualBibleSheetV1(_Model):
    kind: NonBlankText
    asset_id: UUID
    asset_version: int
    blob_id: UUID | None = None
    sha256: Sha256 | None = None
    size_bytes: int | None = None
    media_type: Literal["image/png"] | None = None
    tag_id: UUID | None = None


class VisualBibleEntryV1(_Model):
    entry_id: UUID
    version: int
    subject_kind: NonBlankText
    subject_id: UUID | None
    subject_version: int | None
    status: Literal["draft", "approved", "retired"]
    approval_id: UUID | None
    approval_version: int | None
    label: NonBlankText
    sheets: tuple[VisualBibleSheetV1, ...] = ()


class VisualBibleV1(_Model):
    revision_id: UUID
    entries: tuple[VisualBibleEntryV1, ...]


class ConceptSheetV1(_Model):
    kind: NonBlankText
    asset_id: UUID
    asset_version: int
    blob_id: UUID
    sha256: Sha256
    size_bytes: int
    media_type: Literal["image/png"]
    tag_id: UUID


class ConceptCandidateV1(_Model):
    alternative_key: UUID
    candidate_id: UUID
    candidate_version: int
    variant_id: UUID
    variant_version: int
    label: NonBlankText
    description: NonBlankText
    sheets: tuple[ConceptSheetV1, ...]


class ConceptRoundV1(_Model):
    project_id: UUID
    chapter_id: UUID
    run_id: UUID
    round: int
    review_id: UUID
    interrupt_id: str | None
    expected_head: UUID
    expected_entry_id: UUID | None
    expected_entry_version: int | None
    gate: Literal["active", "closed", "unavailable"]
    candidates: tuple[ConceptCandidateV1, ...]
    constraints: tuple[str, ...] = ()
    advisory_notes: tuple[str, ...] = ()


class ConceptRunSummaryV1(_Model):
    run_id: UUID
    chapter_id: UUID
    round: int
    status: NonBlankText
    gate: Literal["active", "closed", "unavailable"]


class ConceptRunListV1(_Model):
    runs: tuple[ConceptRunSummaryV1, ...]


class ReviewRunSummaryV1(_Model):
    run_id: UUID
    chapter_id: UUID
    status: NonBlankText
    target_kind: NonBlankText
    round: int
    review_id: UUID | None
    candidate_id: UUID | None


class ReviewRunListV1(_Model):
    runs: tuple[ReviewRunSummaryV1, ...]


class ReviewRunDetailV1(_Model):
    run_id: UUID
    chapter_id: UUID
    status: NonBlankText
    target_kind: NonBlankText
    round: int
    review_id: UUID | None
    interrupt_id: str | None
    candidate_id: UUID | None
    candidate_digest: Sha256 | None
    gate: Literal["active", "closed", "unavailable"]
    preview_members: tuple[dict[str, str], ...] = ()


# --- Commands -------------------------------------------------------------


class PanelRenderCommandV1(_Model):
    kind: Literal["panel_render"]
    command_id: UUID
    expected_head: UUID
    chapter_id: UUID
    page_id: UUID
    panel_id: UUID
    preset_id: NonBlankText | None = None
    seed: int | None = None
    parent_draft_id: UUID | None = None


class DraftSelectionV1(_Model):
    panel_id: UUID
    draft_id: UUID


class PageExportCommandV1(_Model):
    kind: Literal["page_export"]
    command_id: UUID
    expected_head: UUID
    chapter_id: UUID
    page_id: UUID
    drafts: tuple[DraftSelectionV1, ...] = ()


class PageSyncCommandV1(_Model):
    kind: Literal["page_sync"]
    command_id: UUID
    expected_head: UUID
    page_id: UUID
    previous_artist_save_id: UUID | None
    artist_save_id: UUID
    path: NonBlankText
    layers: tuple[LayerBinding, ...] = ()


class ConceptDecisionCommandV1(_Model):
    kind: Literal["concept_decision"]
    command_id: UUID
    run_id: UUID
    interrupt_id: NonBlankText
    review_id: UUID
    expected_head: UUID
    expected_entry: dict[str, object] | None = None
    candidate_id: UUID
    candidate_version: int
    action: Literal["approve", "reject", "revise"]
    note: NonBlankText | None = None

    @model_validator(mode="after")
    def _revise_requires_note(self) -> ConceptDecisionCommandV1:
        if self.action == "revise" and self.note is None:
            raise ValueError("note: revise_requires_note")
        return self


class ReviewDecisionCommandV1(_Model):
    kind: Literal["review_decision"]
    command_id: UUID
    run_id: UUID
    interrupt_id: NonBlankText
    round: int
    expected_creative_head: UUID
    expected_incremental_revision_id: UUID | None = None
    candidate_id: UUID
    candidate_digest: Sha256
    action: Literal["approve", "reject", "revise"]
    edit: dict[str, object] | None = None


class ConceptSnapshotSheetV1(_Model):
    alternative_key: UUID
    sheet_kind: NonBlankText
    asset_id: UUID
    asset_version: int
    snapshot_id: UUID | None = None


class ConceptSnapshotCommandV1(_Model):
    kind: Literal["concept_snapshot"]
    command_id: UUID
    expected_head: UUID
    chapter_id: UUID
    run_id: UUID
    round: int
    snapshot_id: UUID
    sheets: tuple[ConceptSnapshotSheetV1, ...] = ()


CommandV1 = Annotated[
    PanelRenderCommandV1
    | PageExportCommandV1
    | PageSyncCommandV1
    | ConceptDecisionCommandV1
    | ReviewDecisionCommandV1
    | ConceptSnapshotCommandV1,
    Field(discriminator="kind"),
]


class CommandBodyV1(_Model):
    command: CommandV1


class JobPhaseV1(_Model):
    command_id: UUID
    kind: NonBlankText
    phase: Literal[
        "reserved",
        "running",
        "needs_recovery",
        "succeeded",
        "failed",
        "conflict",
    ]
    stage: NonBlankText | None = None
    progress: float | None = None
    retryable: bool = False
    result: dict[str, object] | None = None
    error_code: str | None = None
    poll_after_ms: int = 750


class JobListV1(_Model):
    jobs: tuple[JobPhaseV1, ...]
    next_cursor: str | None = None


class SnapshotReceiptV1(_Model):
    snapshot_id: UUID
    sha256: Sha256
    size_bytes: int
    media_type: Literal["image/png"]
    disposition: Literal["staged", "reused", "registered"]


class ExportMemberDescriptorV1(_Model):
    kind: Literal["ora", "layers", "text", "png", "pdf"]
    media_type: NonBlankText
    sha256: Sha256
    size_bytes: int


class ExportPageV1(_Model):
    page_id: UUID
    page_number: int
    members: tuple[ExportMemberDescriptorV1, ...]
    drafts: tuple[dict[str, str], ...] = ()


class ExportManifestV1(_Model):
    export_id: Sha256
    structural_manifest_id: Sha256
    base_revision_id: UUID
    visual_revision_id: UUID
    pages: tuple[ExportPageV1, ...]


__all__ = [
    "API_VERSION",
    "CapabilitiesV1",
    "CommandBodyV1",
    "CommandV1",
    "ConceptCandidateV1",
    "ConceptDecisionCommandV1",
    "ConceptRoundV1",
    "ConceptRunListV1",
    "ConceptRunSummaryV1",
    "ConceptSheetV1",
    "ConceptSnapshotCommandV1",
    "ErrorBodyV1",
    "ErrorEnvelopeV1",
    "ExportManifestV1",
    "ExportMemberDescriptorV1",
    "ExportPageV1",
    "JobListV1",
    "JobPhaseV1",
    "PageExportCommandV1",
    "PageListV1",
    "PageSyncCommandV1",
    "PageViewV1",
    "PanelListV1",
    "PanelRenderCommandV1",
    "PanelViewV1",
    "ProjectListV1",
    "ProjectSummaryV1",
    "ReviewDecisionCommandV1",
    "ReviewRunDetailV1",
    "ReviewRunListV1",
    "ReviewRunSummaryV1",
    "SnapshotReceiptV1",
    "VisualBibleEntryV1",
    "VisualBibleSheetV1",
    "VisualBibleV1",
    "WorkingRefV1",
]
