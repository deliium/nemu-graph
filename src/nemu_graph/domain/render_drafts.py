"""Immutable render-only draft contracts shared by application boundaries.

These values are IO-free: they carry exact selectors, bounded parameters,
canonical provenance and the durable job state that the render journal stores.
Pixels, prompts, endpoints and backend payloads never appear here.
"""

from __future__ import annotations

import hashlib
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from nemu_graph.domain.project_codec import encode_json
from nemu_graph.domain.values import (
    FrozenDomainModel,
    NonBlankText,
    NonNegativeInt,
    PositiveInt,
    Sha256,
    VersionRef,
)

RENDER_SCHEMA_VERSION: Literal[1] = 1
MAX_PROMPT_BYTES = 16 * 1024
MAX_REFERENCES = 64

RenderTargetKind = Literal["panel", "concept"]
RenderSheet = Literal[
    "general",
    "turnaround",
    "expressions",
    "costume",
    "environment",
    "object",
    "style_sample",
]

RenderJobState = Literal[
    "prepared",
    "dispatching",
    "accepted",
    "queued",
    "running",
    "output_ready",
    "published",
    "stale",
    "failed",
    "cancelled",
]

STATE_ORDER: dict[str, int] = {
    "prepared": 0,
    "dispatching": 1,
    "accepted": 2,
    "queued": 3,
    "running": 4,
    "output_ready": 5,
    "published": 6,
    "stale": 6,
    "failed": 6,
    "cancelled": 6,
}
TERMINAL_STATES = frozenset({"published", "stale", "failed", "cancelled"})

Seed = Annotated[int, Field(strict=True, ge=0, le=2**64 - 1)]
DenoisePermille = Annotated[int, Field(strict=True, ge=0, le=1000)]
ReferenceRole = Literal["approved_design", "composition_guide"]


def _dimension(value: int) -> int:
    if value % 8 != 0 or not 64 <= value <= 2048:
        raise ValueError("render dimension is invalid")
    return value


RenderDimension = Annotated[int, Field(strict=True, ge=64, le=2048)]


class PanelRenderTargetV1(FrozenDomainModel):
    kind: Literal["panel"] = "panel"
    direction_id: Sha256
    structural_manifest_id: Sha256
    page_number: PositiveInt
    panel_id: UUID


class ConceptRenderSourceV1(FrozenDomainModel):
    """Exactly one verified concept source selector shape."""

    visual_revision_id: UUID | None = None
    concept_run_id: UUID | None = None
    round: NonNegativeInt | None = None
    planned_brief_package_id: Sha256 | None = None

    @model_validator(mode="after")
    def _source_is_exclusive(self) -> ConceptRenderSourceV1:
        published = self.visual_revision_id is not None
        planned = (
            self.concept_run_id is not None
            and self.round is not None
            and self.planned_brief_package_id is not None
        )
        partial = any(
            item is not None
            for item in (self.concept_run_id, self.round, self.planned_brief_package_id)
        )
        if published and partial:
            raise ValueError("concept source mixes selectors")
        if not published and not planned:
            raise ValueError("concept source is incomplete")
        if published and self.concept_run_id is not None:
            raise ValueError("concept source mixes selectors")
        return self


class ConceptRenderTargetV1(FrozenDomainModel):
    kind: Literal["concept"] = "concept"
    source: ConceptRenderSourceV1
    brief_id: UUID
    brief_version: PositiveInt
    sheet: RenderSheet


RenderTargetV1 = PanelRenderTargetV1 | ConceptRenderTargetV1


class RenderParametersV1(FrozenDomainModel):
    seed: Seed
    width: RenderDimension
    height: RenderDimension
    model: NonBlankText
    model_version: NonBlankText
    recipe_id: NonBlankText
    recipe_version: PositiveInt
    denoise_permille: DenoisePermille | None = None

    @field_validator("width", "height")
    @classmethod
    def _dimensions_are_multiples_of_eight(cls, value: int) -> int:
        return _dimension(value)


class RenderReferenceV1(FrozenDomainModel):
    """One exact asset pin: an approved design or one composition guide."""

    role: ReferenceRole = "approved_design"
    asset: VersionRef
    blob_id: UUID
    sha256: Sha256
    entry: VersionRef | None = None
    approval: VersionRef | None = None
    variant: VersionRef | None = None

    @model_validator(mode="after")
    def _role_fields_match(self) -> RenderReferenceV1:
        design_fields = (self.entry, self.approval, self.variant)
        if self.role == "approved_design":
            if any(item is None for item in design_fields):
                raise ValueError("approved-design reference is incomplete")
        elif any(item is not None for item in design_fields):
            raise ValueError("composition guide cannot carry design pins")
        return self


class ArtFrameV1(FrozenDomainModel):
    x: NonNegativeInt
    y: NonNegativeInt
    width: PositiveInt
    height: PositiveInt


class RenderProvenanceV1(FrozenDomainModel):
    target_kind: Literal["panel", "concept"]
    project_id: UUID
    chapter_id: UUID | None = None
    visual_revision_id: UUID | None = None
    direction_id: Sha256 | None = None
    page_sha256: Sha256 | None = None
    seed_sha256: Sha256 | None = None
    continuity_id: Sha256 | None = None
    structural_manifest_id: Sha256 | None = None
    layout_sha256: Sha256 | None = None
    planned_brief_package_id: Sha256 | None = None
    concept_run_id: UUID | None = None
    round: NonNegativeInt | None = None
    brief_sha256: Sha256 | None = None
    brief_id: UUID | None = None
    brief_version: PositiveInt | None = None
    sheet: RenderSheet | None = None
    source_sha256: Sha256
    prompt_sha256: Sha256
    logical_target: NonBlankText
    panel_art_frame: ArtFrameV1 | None = None
    composition_id: Sha256 | None = None
    composition_guide_sha256: Sha256 | None = None
    composition_plan_sha256: Sha256 | None = None
    assembler_version: PositiveInt = 1
    projection_version: PositiveInt = 1

    @model_validator(mode="after")
    def _kind_matches_fields(self) -> RenderProvenanceV1:
        if self.target_kind == "panel":
            required = (
                self.direction_id,
                self.page_sha256,
                self.seed_sha256,
                self.structural_manifest_id,
                self.layout_sha256,
                self.panel_art_frame,
            )
            if any(item is None for item in required):
                raise ValueError("panel provenance is incomplete")
        else:
            if self.brief_sha256 is None:
                raise ValueError("concept provenance is incomplete")
        return self


class PreparedRenderInputV1(FrozenDomainModel):
    """Transient, in-memory renderer input; never persisted or logged."""

    schema_version: Literal[1] = RENDER_SCHEMA_VERSION
    target: RenderTargetV1
    parameters: RenderParametersV1
    positive: NonBlankText
    negative: str
    references: tuple[RenderReferenceV1, ...] = Field(default=(), max_length=MAX_REFERENCES)
    provenance: RenderProvenanceV1

    @model_validator(mode="after")
    def _bounded_and_ordered(self) -> PreparedRenderInputV1:
        total = len(self.positive.encode("utf-8")) + len(self.negative.encode("utf-8"))
        if total > MAX_PROMPT_BYTES:
            raise ValueError("render prompt exceeds its bound")
        keys = tuple((item.role, item.asset.id, item.asset.version) for item in self.references)
        if keys != tuple(sorted(set(keys))):
            raise ValueError("render references must be distinct and ordered")
        return self

    def prompt_sha256(self) -> str:
        return _digest(
            {
                "schema_version": self.schema_version,
                "positive": self.positive,
                "negative": self.negative,
            }
        )


class RenderSelectorV1(FrozenDomainModel):
    """Explicit, user-supplied selectors and scalar parameters."""

    schema_version: Literal[1] = RENDER_SCHEMA_VERSION
    target: RenderTargetV1
    recipe_id: NonBlankText
    model: NonBlankText
    model_version: NonBlankText
    seed: Seed
    width: RenderDimension
    height: RenderDimension

    @field_validator("width", "height")
    @classmethod
    def _dimensions_are_multiples_of_eight(cls, value: int) -> int:
        return _dimension(value)


class RenderJobV1(FrozenDomainModel):
    """One durable project-side draft; terminal rows are sealed."""

    schema_version: Literal[1] = RENDER_SCHEMA_VERSION
    draft_id: UUID
    prompt_id: UUID
    parent_draft_id: UUID | None = None
    project_id: UUID
    target_kind: Literal["panel", "concept"]
    target_key: NonBlankText
    parameters: RenderParametersV1
    references: tuple[RenderReferenceV1, ...] = Field(default=(), max_length=MAX_REFERENCES)
    selector_fingerprint: Sha256
    request_fingerprint: Sha256
    provenance: RenderProvenanceV1
    expected_head: UUID | None = None
    endpoint_digest: Sha256
    workflow_sha256: Sha256 | None = None
    state: RenderJobState
    revision: NonNegativeInt
    cancel_requested: bool = False
    cancel_acknowledged: bool = False
    cancellation_outcome: NonBlankText | None = None
    last_code: NonBlankText | None = None
    manifest_id: Sha256 | None = None
    media_sha256: Sha256 | None = None

    @model_validator(mode="after")
    def _state_is_consistent(self) -> RenderJobV1:
        if self.state in {"dispatching", "accepted", "queued", "running", "output_ready"} and (
            self.workflow_sha256 is None
        ):
            raise ValueError("claimed render job requires a workflow digest")
        if self.state == "published" and (self.manifest_id is None or self.media_sha256 is None):
            raise ValueError("published render job requires a manifest")
        if self.state == "cancelled" and self.cancel_requested is not True:
            raise ValueError("cancelled render job requires cancellation intent")
        if self.cancel_acknowledged and not self.cancel_requested:
            raise ValueError("cancel acknowledgement requires intent")
        return self


class RenderManifestV1(FrozenDomainModel):
    """Immutable public evidence for one published render draft."""

    schema_version: Literal[1] = RENDER_SCHEMA_VERSION
    project_id: UUID
    draft_id: UUID
    parent_draft_id: UUID | None = None
    target_kind: Literal["panel", "concept"]
    target_key: NonBlankText
    selector_fingerprint: Sha256
    request_fingerprint: Sha256
    prompt_id: UUID
    source_sha256: Sha256
    prompt_sha256: Sha256
    workflow_sha256: Sha256
    recipe_id: NonBlankText
    recipe_version: PositiveInt
    model: NonBlankText
    model_version: NonBlankText
    seed: Seed
    width: RenderDimension
    height: RenderDimension
    denoise_permille: DenoisePermille | None = None
    references: tuple[RenderReferenceV1, ...] = Field(default=(), max_length=MAX_REFERENCES)
    composition_id: Sha256 | None = None
    composition_guide_sha256: Sha256 | None = None
    composition_plan_sha256: Sha256 | None = None
    png_sha256: Sha256
    response_sha256: Sha256
    media_id: Sha256
    size_bytes: PositiveInt
    media_type: Literal["image/png"] = "image/png"
    expected_head: UUID | None = None
    panel_art_frame: ArtFrameV1 | None = None
    brief_id: UUID | None = None
    brief_version: PositiveInt | None = None
    sheet: RenderSheet | None = None

    @model_validator(mode="after")
    def _media_id_matches(self) -> RenderManifestV1:
        if self.media_id != self.png_sha256:
            raise ValueError("render media id must match its digest")
        if self.target_kind == "panel" and self.panel_art_frame is None:
            raise ValueError("panel manifest requires a placement frame")
        return self


_LATE_MANIFEST_FIELDS = (
    "denoise_permille",
    "composition_id",
    "composition_guide_sha256",
    "composition_plan_sha256",
)


def canonical_bytes(model: FrozenDomainModel) -> bytes:
    """Canonical UTF-8 JSON for one render-domain value.

    Later optional manifest fields are omitted while they are null so manifests
    published before composition support remain byte-for-byte verifiable.
    """

    if isinstance(model, RenderManifestV1):
        payload = model.model_dump(mode="json")
        for key in _LATE_MANIFEST_FIELDS:
            if payload.get(key) is None:
                payload.pop(key, None)
        import json

        text = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        return (text + "\n").encode("utf-8")
    return encode_json(model)


def _digest(payload: object) -> str:
    import json

    text = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256((text + "\n").encode("utf-8")).hexdigest()


def value_digest(model: FrozenDomainModel) -> str:
    return hashlib.sha256(canonical_bytes(model)).hexdigest()


def selector_fingerprint(
    *,
    target: RenderTargetV1,
    recipe_id: str,
    model: str,
    model_version: str,
    seed: int,
    width: int,
    height: int,
    parent_draft_id: UUID | None,
    denoise_permille: int | None = None,
) -> str:
    payload: dict[str, object] = {
        "schema_version": RENDER_SCHEMA_VERSION,
        "target": target.model_dump(mode="json"),
        "recipe_id": recipe_id,
        "model": model,
        "model_version": model_version,
        "seed": seed,
        "width": width,
        "height": height,
        "parent_draft_id": None if parent_draft_id is None else str(parent_draft_id),
    }
    if denoise_permille is not None:
        payload["denoise_permille"] = denoise_permille
    return _digest(payload)


def target_key(target: RenderTargetV1) -> str:
    if isinstance(target, PanelRenderTargetV1):
        return f"panel:{target.direction_id}:{target.page_number}:{target.panel_id}"
    return f"concept:{target.brief_id}@{target.brief_version}:{target.sheet}"


def state_rank(state: str) -> int:
    return STATE_ORDER[state]


__all__ = [
    "ArtFrameV1",
    "ConceptRenderSourceV1",
    "ConceptRenderTargetV1",
    "DenoisePermille",
    "MAX_PROMPT_BYTES",
    "MAX_REFERENCES",
    "PanelRenderTargetV1",
    "PreparedRenderInputV1",
    "RENDER_SCHEMA_VERSION",
    "RenderDimension",
    "RenderJobState",
    "RenderJobV1",
    "RenderManifestV1",
    "RenderParametersV1",
    "RenderProvenanceV1",
    "ReferenceRole",
    "RenderReferenceV1",
    "RenderSelectorV1",
    "RenderSheet",
    "RenderTargetKind",
    "RenderTargetV1",
    "Seed",
    "TERMINAL_STATES",
    "canonical_bytes",
    "selector_fingerprint",
    "state_rank",
    "target_key",
    "value_digest",
]
