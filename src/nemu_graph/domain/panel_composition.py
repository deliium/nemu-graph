"""Immutable, content-addressed composition plans for one manga panel.

A composition plan is a derived artifact. It pins the exact Direction page and
panel, the Structural Nemu manifest and layout, and the guide raster it was
approved with. It never mutates creative revisions, direction artifacts, render
drafts, or page exports. Every correction creates a new plan; old plans and
approvals stay readable.
"""

from __future__ import annotations

import hashlib
from typing import Annotated, Literal
from uuid import UUID, uuid5

from pydantic import Field, field_validator, model_validator

from nemu_graph.domain.panel_direction import CameraAngle, ShotScale
from nemu_graph.domain.project_codec import encode_json
from nemu_graph.domain.render_drafts import ArtFrameV1
from nemu_graph.domain.values import (
    FrozenDomainModel,
    NonBlankText,
    PositiveInt,
    Sha256,
)

PANEL_COMPOSITION_SCHEMA_VERSION = 1
MAX_COMPOSITION_ELEMENTS = 64
MAX_COMPOSITION_RELATIONS = 128
MAX_UNKNOWN_ELEMENTS = 32
MAX_COMPOSITION_BYTES = 256 * 1024

ElementType = Literal[
    "character",
    "vehicle",
    "animal",
    "building",
    "road",
    "sidewalk",
    "curb",
    "door",
    "window",
    "street_furniture",
    "prop",
    "environment",
    "other",
]
ElementRole = Literal[
    "primary_subject",
    "secondary_subject",
    "prop",
    "environment",
    "background",
]
Depth = Literal["foreground", "middle", "background"]
Grounding = Literal["direction", "continuity", "story_plan", "artist", "llm_inferred"]
Confidence = Literal["confirmed", "inferred"]
SubjectAxis = Literal["toward", "away", "ltr", "rtl", "three_quarter_front", "diagonal"]
Orientation = Literal["portrait", "landscape", "square"]
CompositionOrigin = Literal["fixture", "artist", "llm_proposed"]
GuideKind = Literal["derived_line", "artist_sketch"]
RelationPredicate = Literal[
    "at",
    "in_front_of",
    "behind",
    "left_of",
    "right_of",
    "above",
    "below",
    "touching",
    "facing",
    "part_of",
]

Permille = Annotated[int, Field(strict=True, ge=0, le=1000)]
_ElementKey = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class CompositionBBoxV1(FrozenDomainModel):
    """Integer permille rectangle inside the panel art frame; origin top-left."""

    x0: Permille
    y0: Permille
    x1: Permille
    y1: Permille

    @model_validator(mode="after")
    def _box_is_ordered(self) -> CompositionBBoxV1:
        if self.x0 >= self.x1:
            raise ValueError("composition bbox x order is invalid")
        if self.y0 >= self.y1:
            raise ValueError("composition bbox y order is invalid")
        return self


class CompositionFramingV1(FrozenDomainModel):
    """Coarse camera framing, independent of the render raster."""

    horizon_permille: Permille = 500
    frame_fill_permille: Permille = 500
    subject_axis: SubjectAxis = "three_quarter_front"
    orientation: Orientation = "portrait"


class CompositionElementV1(FrozenDomainModel):
    """One confirmed or inferred scene object.

    ``bbox`` may be null. Unknown geometry is a valid, explicitly represented
    state and is never replaced with a guessed rectangle.
    """

    key: _ElementKey
    label: NonBlankText
    type: ElementType
    role: ElementRole
    depth: Depth
    bbox: CompositionBBoxV1 | None = None
    grounding: Grounding = "artist"
    confidence: Confidence = "confirmed"

    @model_validator(mode="after")
    def _confidence_matches_grounding(self) -> CompositionElementV1:
        if self.confidence == "confirmed" and self.grounding == "llm_inferred":
            raise ValueError("composition: inferred grounding cannot be confirmed")
        if self.confidence == "inferred" and self.grounding not in {"llm_inferred", "artist"}:
            raise ValueError("composition: inferred element has a confirmed source")
        if self.confidence == "inferred" and self.role == "primary_subject":
            raise ValueError("composition: inferred element cannot be primary")
        return self


class CompositionRelationV1(FrozenDomainModel):
    """One explicit spatial relationship between two named elements."""

    subject: _ElementKey
    predicate: RelationPredicate
    object: _ElementKey

    @model_validator(mode="after")
    def _relation_is_not_self_referential(self) -> CompositionRelationV1:
        if self.subject == self.object:
            raise ValueError("composition: relation cannot reference itself")
        return self


class CompositionGuideV1(FrozenDomainModel):
    """Exact identity of the deterministic or artist-supplied guide raster."""

    kind: GuideKind
    width: PositiveInt
    height: PositiveInt
    sha256: Sha256

    @model_validator(mode="after")
    def _dimensions_are_bounded(self) -> CompositionGuideV1:
        for value in (self.width, self.height):
            if value % 8 != 0 or not 64 <= value <= 2048:
                raise ValueError("composition: guide dimension is invalid")
        return self


class PanelCompositionV1(FrozenDomainModel):
    """One immutable composition proposal bound to exact published sources."""

    schema_version: Literal[1] = 1
    project_id: UUID
    chapter_id: UUID
    direction_id: Sha256
    page_number: PositiveInt
    page_sha256: Sha256
    seed_sha256: Sha256
    structural_manifest_id: Sha256
    layout_sha256: Sha256
    panel_id: UUID
    panel_art_frame: ArtFrameV1
    origin: CompositionOrigin
    action: NonBlankText
    shot_scale: ShotScale
    camera_angle: CameraAngle
    framing: CompositionFramingV1
    elements: tuple[CompositionElementV1, ...] = Field(
        min_length=1, max_length=MAX_COMPOSITION_ELEMENTS
    )
    relations: tuple[CompositionRelationV1, ...] = Field(
        default=(), max_length=MAX_COMPOSITION_RELATIONS
    )
    unknown_elements: tuple[NonBlankText, ...] = Field(default=(), max_length=MAX_UNKNOWN_ELEMENTS)
    guide: CompositionGuideV1

    @field_validator("schema_version", mode="before")
    @classmethod
    def _version_is_exact_integer(cls, value: object) -> object:
        if type(value) is not int or value != PANEL_COMPOSITION_SCHEMA_VERSION:
            raise ValueError("composition: schema_version")
        return value

    @model_validator(mode="after")
    def _composition_is_consistent(self) -> PanelCompositionV1:
        keys = [element.key for element in self.elements]
        if len(set(keys)) != len(keys):
            raise ValueError("composition: duplicate element key")
        known = set(keys)
        parents: dict[str, str] = {}
        for relation in self.relations:
            if relation.subject not in known or relation.object not in known:
                raise ValueError("composition: relation target is missing")
            if relation.predicate == "part_of":
                if relation.subject in parents and parents[relation.subject] != relation.object:
                    raise ValueError("composition: element has more than one parent")
                parents[relation.subject] = relation.object
        if len(set(self.unknown_elements)) != len(self.unknown_elements):
            raise ValueError("composition: duplicate unknown element")
        return self

    def element(self, key: str) -> CompositionElementV1:
        for element in self.elements:
            if element.key == key:
                return element
        raise KeyError("composition element")


class CompositionApprovalV1(FrozenDomainModel):
    """One explicit human confirmation of an exact composition and guide."""

    schema_version: Literal[1] = 1
    decision_id: UUID
    composition_id: Sha256
    guide_sha256: Sha256
    action: Literal["approve"] = "approve"
    reviewer_id: UUID
    note: NonBlankText | None = None


def encode_composition(composition: PanelCompositionV1) -> bytes:
    """Canonical UTF-8 JSON with one trailing newline."""

    return encode_json(composition)


def decode_composition(data: bytes) -> PanelCompositionV1:
    """Decode one canonical composition document without accepting extras."""

    try:
        return PanelCompositionV1.model_validate_json(data)
    except ValueError:
        raise ValueError("composition is invalid") from None


def composition_digest(composition: PanelCompositionV1) -> str:
    """SHA-256 of the canonical plan bytes; the plan's content address."""

    return hashlib.sha256(encode_composition(composition)).hexdigest()


def composition_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def composition_reference_id(composition_id: str) -> UUID:
    """Stable opaque UUID used to address the guide in render references."""

    return uuid5(UUID("6f9619ff-8b86-d011-b42d-00cf4fc964ff"), f"nemu-composition:{composition_id}")


def encode_approval(approval: CompositionApprovalV1) -> bytes:
    return encode_json(approval)


def decode_approval(data: bytes) -> CompositionApprovalV1:
    try:
        return CompositionApprovalV1.model_validate_json(data)
    except ValueError:
        raise ValueError("composition approval is invalid") from None


def approval_digest(approval: CompositionApprovalV1) -> str:
    return _sha256_hex(approval.decision_id.hex + approval.composition_id)


__all__ = [
    "CompositionApprovalV1",
    "CompositionBBoxV1",
    "CompositionElementV1",
    "CompositionFramingV1",
    "CompositionGuideV1",
    "CompositionOrigin",
    "CompositionRelationV1",
    "Confidence",
    "Depth",
    "ElementRole",
    "ElementType",
    "Grounding",
    "MAX_COMPOSITION_BYTES",
    "MAX_COMPOSITION_ELEMENTS",
    "MAX_COMPOSITION_RELATIONS",
    "MAX_UNKNOWN_ELEMENTS",
    "Orientation",
    "PANEL_COMPOSITION_SCHEMA_VERSION",
    "PanelCompositionV1",
    "Permille",
    "RelationPredicate",
    "SubjectAxis",
    "approval_digest",
    "composition_digest",
    "composition_reference_id",
    "composition_sha256",
    "decode_approval",
    "decode_composition",
    "encode_approval",
    "encode_composition",
]
