"""Versioned, IO-free Structural Nemu contracts.

Structural Nemu owns deterministic page geometry, lettering reservations, and
the immutable chapter export manifest. It is a derived product: it never writes
creative revisions, editor maps, prompts, or rendered artwork.
"""

from __future__ import annotations

import hashlib
import json
from typing import Literal
from uuid import UUID, uuid5

from pydantic import ConfigDict, Field, model_validator

from nemu_graph.domain.panel_direction import (
    BlockingLane,
    CameraAngle,
    EyelineLook,
    PanelEmphasis,
    RegionPreference,
    Role,
    ShotScale,
    TextKind,
)
from nemu_graph.domain.project_codec import (
    decode_json_object,
    encode_json,
    validated_for_write,
)
from nemu_graph.domain.values import (
    FrozenDomainModel,
    NonBlankText,
    NonNegativeInt,
    PositiveInt,
    Sha256,
    StrictInt,
)

STRUCTURAL_NEMU_SCHEMA_VERSION = 1
STRUCTURAL_ENGINE_VERSION = 1
STRUCTURAL_SVG_VERSION = 1
STRUCTURAL_READING_DIRECTION = "rtl"
STRUCTURAL_MAX_PANELS = 8
STRUCTURAL_MIN_PANEL_WIDTH = 216
STRUCTURAL_MIN_PANEL_HEIGHT = 192
STRUCTURAL_MIN_ART = 96
STRUCTURAL_INSET = 12
STRUCTURAL_NOTE_HEIGHT = 40
STRUCTURAL_GUTTER_GAP = 8
STRUCTURAL_FONT_SIZE = 24
STRUCTURAL_CELL_BUDGET = 24
STRUCTURAL_LINE_PITCH = 32
STRUCTURAL_TEXT_PADDING = 12
STRUCTURAL_MAX_FINDINGS = 32

StructuralPreset = Literal["manga", "compact"]
ReadingDirection = Literal["rtl"]
DiagnosticSeverity = Literal["advisory", "blocking"]
CapacityUnit = Literal["panels", "cells", "width_px", "height_px"]
TextAnchor = Literal["left", "right"]

DIAGNOSTIC_CODES = frozenset(
    {
        "invalid_panel_count",
        "invalid_text_character",
        "reading_order",
        "panel_overlap",
        "gutter_too_small",
        "panel_clipped",
        "panel_too_small",
        "text_coverage",
        "text_unfit",
        "region_clipped",
        "region_overlap",
        "art_too_small",
        "page_overfull",
        "fallback_template_used",
    }
)
BLOCKING_DIAGNOSTIC_CODES = frozenset(
    code for code in DIAGNOSTIC_CODES if code != "fallback_template_used"
)
FIT_DIAGNOSTIC_CODES = frozenset(
    {
        "invalid_panel_count",
        "page_overfull",
        "panel_too_small",
        "text_unfit",
        "art_too_small",
    }
)

_FROZEN = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)

_PRESETS: dict[str, dict[str, int]] = {
    "manga": {
        "width": 1200,
        "height": 1800,
        "bleed": 24,
        "margin": 96,
        "gutter": 32,
    },
    "compact": {
        "width": 960,
        "height": 1440,
        "bleed": 16,
        "margin": 72,
        "gutter": 24,
    },
}


class RectPx(FrozenDomainModel):
    """Half-open integer rectangle ``[x, x+width) x [y, y+height)``."""

    model_config = _FROZEN

    x: StrictInt
    y: StrictInt
    width: StrictInt
    height: StrictInt

    @model_validator(mode="after")
    def _box_is_positive(self) -> RectPx:
        if self.width <= 0 or self.height <= 0:
            raise ValueError("rect: non_positive")
        return self

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    @property
    def area(self) -> int:
        return self.width * self.height

    def inset(self, amount: int) -> RectPx:
        return RectPx(
            x=self.x + amount,
            y=self.y + amount,
            width=self.width - 2 * amount,
            height=self.height - 2 * amount,
        )

    def intersects(self, other: RectPx) -> bool:
        return (
            self.x < other.right
            and other.x < self.right
            and self.y < other.bottom
            and other.y < self.bottom
        )

    def contains(self, other: RectPx) -> bool:
        return (
            self.x <= other.x
            and self.y <= other.y
            and other.right <= self.right
            and other.bottom <= self.bottom
        )


class NormalizedEdgesV1(FrozenDomainModel):
    """Exact, unreduced integer ratios of a rectangle inside a frame."""

    model_config = _FROZEN

    x0_num: NonNegativeInt
    x1_num: NonNegativeInt
    x_den: PositiveInt
    y0_num: NonNegativeInt
    y1_num: NonNegativeInt
    y_den: PositiveInt

    @model_validator(mode="after")
    def _edges_are_ordered(self) -> NormalizedEdgesV1:
        if self.x0_num >= self.x1_num:
            raise ValueError("normalized: x_order")
        if self.y0_num >= self.y1_num:
            raise ValueError("normalized: y_order")
        if self.x1_num > self.x_den or self.y1_num > self.y_den:
            raise ValueError("normalized: outside_frame")
        return self


class StructuralGeometryV1(FrozenDomainModel):
    """Exact integer trim, bleed, safe and gutter contract for one preset."""

    model_config = _FROZEN

    trim: RectPx
    bleed: RectPx
    safe: RectPx
    gutter_px: PositiveInt


def preset_geometry(preset: StructuralPreset) -> StructuralGeometryV1:
    """Return the normative integer frame for one supported preset."""

    values = _PRESETS.get(preset)
    if values is None:
        raise ValueError("preset: unsupported")
    width = values["width"]
    height = values["height"]
    bleed = values["bleed"]
    margin = values["margin"]
    return StructuralGeometryV1(
        trim=RectPx(x=0, y=0, width=width, height=height),
        bleed=RectPx(x=-bleed, y=-bleed, width=width + 2 * bleed, height=height + 2 * bleed),
        safe=RectPx(
            x=margin,
            y=margin,
            width=width - 2 * margin,
            height=height - 2 * margin,
        ),
        gutter_px=values["gutter"],
    )


def normalized_edges(rect: RectPx, frame: RectPx) -> NormalizedEdgesV1:
    """Derive exact normalized edges of ``rect`` inside ``frame``."""

    return NormalizedEdgesV1(
        x0_num=rect.x - frame.x,
        x1_num=rect.right - frame.x,
        x_den=frame.width,
        y0_num=rect.y - frame.y,
        y1_num=rect.bottom - frame.y,
        y_den=frame.height,
    )


def structural_page_id(chapter_id: UUID, page_number: int) -> UUID:
    """Stable derived page identity for one RTL page slot."""

    if page_number < 1:
        raise ValueError("page number is invalid")
    return uuid5(chapter_id, f"nemu:structural-page:v1:{page_number}")


def structural_text_id(page_id: UUID, event_id: int) -> UUID:
    """Stable derived lettering identity for one source event."""

    if event_id < 1:
        raise ValueError("event id is invalid")
    return uuid5(page_id, f"nemu:structural-text:v1:{event_id}")


def xml_text_is_allowed(text: str) -> bool:
    """Return whether every scalar is legal in XML 1.0 content."""

    for character in text:
        value = ord(character)
        if value in (0x09, 0x0A, 0x0D):
            continue
        if 0x20 <= value <= 0xD7FF:
            continue
        if 0xE000 <= value <= 0xFFFD:
            continue
        if 0x10000 <= value <= 0x10FFFF:
            continue
        return False
    return True


class ProjectedTextV1(FrozenDomainModel):
    """One verbatim source line with its exact published join identity."""

    model_config = _FROZEN

    text_id: UUID
    event_id: PositiveInt
    kind: TextKind
    text: NonBlankText
    sha256: Sha256
    region_ordinal: PositiveInt
    preference: RegionPreference


class ProjectedBlockingV1(FrozenDomainModel):
    """One opaque subject's semantic lane and depth."""

    model_config = _FROZEN

    subject_key: NonBlankText
    lane: BlockingLane
    depth: Literal["foreground", "middle", "background"]


class ProjectedEyelineV1(FrozenDomainModel):
    """One opaque subject's semantic gaze direction."""

    model_config = _FROZEN

    subject_key: NonBlankText
    look: EyelineLook
    target_subject_key: NonBlankText | None = None


class ProjectedPanelV1(FrozenDomainModel):
    """One ordered RTL panel, independent of pixels."""

    model_config = _FROZEN

    panel_id: UUID
    beat_ids: tuple[NonBlankText, ...] = Field(min_length=1)
    role: Role
    shot_scale: ShotScale
    camera_angle: CameraAngle
    emphasis: PanelEmphasis
    location_present: bool
    blocking: tuple[ProjectedBlockingV1, ...] = ()
    eyelines: tuple[ProjectedEyelineV1, ...] = ()
    texts: tuple[ProjectedTextV1, ...] = ()


class TemplateCandidateV1(FrozenDomainModel):
    """One enumerated RTL template geometry and its deterministic score."""

    model_config = _FROZEN

    template_id: NonBlankText
    slots: tuple[RectPx, ...] = Field(min_length=1)
    score: NonNegativeInt
    safe: bool = False


class StructuralPageInputV1(FrozenDomainModel):
    """Projected, source-independent geometry input for exactly one page."""

    model_config = _FROZEN

    schema_version: Literal[1] = 1
    project_id: UUID
    chapter_id: UUID
    page_id: UUID
    page_number: PositiveInt
    page_count: PositiveInt
    preset: StructuralPreset
    panels: tuple[ProjectedPanelV1, ...] = ()

    @model_validator(mode="after")
    def _page_is_consistent(self) -> StructuralPageInputV1:
        if self.page_number > self.page_count:
            raise ValueError("page: page_number")
        ids = [panel.panel_id for panel in self.panels]
        if len(set(ids)) != len(ids):
            raise ValueError("page: duplicate_panel")
        return self


class StructuralSourcePageV1(FrozenDomainModel):
    """Exact upstream page and seed digests for one chapter member."""

    model_config = _FROZEN

    page_number: PositiveInt
    page_id: UUID
    source_page_sha256: Sha256
    source_seed_sha256: Sha256


class StructuralChapterInputV1(FrozenDomainModel):
    """Verified chapter-level provenance and its ordered projected pages."""

    model_config = _FROZEN

    schema_version: Literal[1] = 1
    project_id: UUID
    chapter_id: UUID
    base_revision_id: UUID
    direction_id: Sha256
    story_plan_id: Sha256
    preset: StructuralPreset
    source_pages: tuple[StructuralSourcePageV1, ...] = Field(min_length=1)
    pages: tuple[StructuralPageInputV1, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _chapter_is_consistent(self) -> StructuralChapterInputV1:
        if [page.page_number for page in self.pages] != list(range(1, len(self.pages) + 1)):
            raise ValueError("chapter: page_order")
        if [page.page_number for page in self.source_pages] != list(
            range(1, len(self.source_pages) + 1)
        ):
            raise ValueError("chapter: source_order")
        if len(self.pages) != len(self.source_pages):
            raise ValueError("chapter: source_count")
        for page, source in zip(self.pages, self.source_pages, strict=True):
            if page.page_id != source.page_id:
                raise ValueError("chapter: source_page")
            if page.page_count != len(self.pages):
                raise ValueError("chapter: page_count")
            if page.project_id != self.project_id or page.chapter_id != self.chapter_id:
                raise ValueError("chapter: page_scope")
            if page.preset != self.preset:
                raise ValueError("chapter: page_preset")
        return self


class LetteringLineV1(FrozenDomainModel):
    """One display line and its exact half-open source slices."""

    model_config = _FROZEN

    source_start: NonNegativeInt
    source_end: NonNegativeInt
    break_end: NonNegativeInt
    display_text: str
    cell_count: NonNegativeInt

    @model_validator(mode="after")
    def _line_is_ordered(self) -> LetteringLineV1:
        if self.source_end < self.source_start:
            raise ValueError("line: source_order")
        if self.break_end < self.source_end:
            raise ValueError("line: break_order")
        return self


class TextReservationV1(FrozenDomainModel):
    """One allocated source line rendered inside its reserved box."""

    model_config = _FROZEN

    text_id: UUID
    event_id: PositiveInt
    kind: TextKind
    text: NonBlankText
    sha256: Sha256
    box: RectPx
    normalized: NormalizedEdgesV1
    anchor: TextAnchor
    lines: tuple[LetteringLineV1, ...] = Field(min_length=1)


class PanelLayoutV1(FrozenDomainModel):
    """One accepted panel with all child reservations in typed order."""

    model_config = _FROZEN

    panel_id: UUID
    beat_ids: tuple[NonBlankText, ...] = Field(min_length=1)
    z_index: NonNegativeInt
    rect: RectPx
    normalized: NormalizedEdgesV1
    role: Role
    shot_scale: ShotScale
    camera_angle: CameraAngle
    location_present: bool
    blocking: tuple[ProjectedBlockingV1, ...] = ()
    eyelines: tuple[ProjectedEyelineV1, ...] = ()
    note: RectPx
    note_normalized: NormalizedEdgesV1
    art: RectPx
    art_normalized: NormalizedEdgesV1
    texts: tuple[TextReservationV1, ...] = ()


class LayoutDiagnosticV1(FrozenDomainModel):
    """One fixed, safe page finding with optional capacity evidence."""

    model_config = _FROZEN

    code: NonBlankText
    severity: DiagnosticSeverity
    page_number: PositiveInt
    message: NonBlankText
    remedy: NonBlankText
    panel_id: UUID | None = None
    event_id: PositiveInt | None = None
    template_id: NonBlankText | None = None
    capacity_unit: CapacityUnit | None = None
    required: NonNegativeInt | None = None
    available: NonNegativeInt | None = None

    @model_validator(mode="after")
    def _diagnostic_is_supported(self) -> LayoutDiagnosticV1:
        if self.code not in DIAGNOSTIC_CODES:
            raise ValueError("diagnostic: unknown_code")
        if self.severity == "advisory" and self.code != "fallback_template_used":
            raise ValueError("diagnostic: blocking_required")
        if self.code == "fallback_template_used" and self.severity != "advisory":
            raise ValueError("diagnostic: advisory_required")
        capacity = (self.capacity_unit, self.required, self.available)
        if any(item is None for item in capacity) and not all(item is None for item in capacity):
            raise ValueError("diagnostic: capacity_pairing")
        return self


class StructuralPageLayoutV1(FrozenDomainModel):
    """Accepted deterministic geometry for exactly one structural page."""

    model_config = _FROZEN

    schema_version: Literal[1] = 1
    engine_version: Literal[1] = 1
    svg_version: Literal[1] = 1
    project_id: UUID
    chapter_id: UUID
    page_id: UUID
    page_number: PositiveInt
    page_count: PositiveInt
    preset: StructuralPreset
    geometry: StructuralGeometryV1
    template_id: NonBlankText
    reading_order: tuple[UUID, ...] = Field(min_length=1)
    panels: tuple[PanelLayoutV1, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _layout_is_consistent(self) -> StructuralPageLayoutV1:
        if self.page_number > self.page_count:
            raise ValueError("layout: page_number")
        if self.geometry != preset_geometry(self.preset):
            raise ValueError("layout: geometry")
        ids = [panel.panel_id for panel in self.panels]
        if self.reading_order != tuple(ids):
            raise ValueError("layout: reading_order")
        if [panel.z_index for panel in self.panels] != list(range(len(self.panels))):
            raise ValueError("layout: z_index")
        return self


class StructuralPageResultV1(FrozenDomainModel):
    """Frozen accepted/advisory or blocking/no-geometry union."""

    model_config = _FROZEN

    layout: StructuralPageLayoutV1 | None = None
    findings: tuple[LayoutDiagnosticV1, ...] = ()
    omitted_count: NonNegativeInt = 0

    @model_validator(mode="after")
    def _result_is_consistent(self) -> StructuralPageResultV1:
        blocking = [item for item in self.findings if item.severity == "blocking"]
        if self.layout is None:
            if not blocking:
                raise ValueError("result: blocking_required")
        elif blocking:
            raise ValueError("result: blocking_with_layout")
        return self

    @property
    def ok(self) -> bool:
        return self.layout is not None


class StructuralPageBlobRefV1(FrozenDomainModel):
    """The three content digests that address one published page."""

    model_config = _FROZEN

    input_sha256: Sha256
    layout_sha256: Sha256
    svg_sha256: Sha256


class CachedStructuralPageV1(FrozenDomainModel):
    """A verified cache hit with its decoded typed layout."""

    model_config = _FROZEN

    input_sha256: Sha256
    layout_sha256: Sha256
    svg_sha256: Sha256
    layout: StructuralPageLayoutV1


class StructuralPageRefV1(FrozenDomainModel):
    """One ordered manifest reference to a published page member."""

    model_config = _FROZEN

    page_number: PositiveInt
    page_id: UUID
    source_page_sha256: Sha256
    source_seed_sha256: Sha256
    input_sha256: Sha256
    layout_sha256: Sha256
    svg_sha256: Sha256


class StructuralManifestV1(FrozenDomainModel):
    """Immutable chapter export; its canonical digest is the manifest ID."""

    model_config = _FROZEN

    schema_version: Literal[1] = 1
    engine_version: Literal[1] = 1
    svg_version: Literal[1] = 1
    project_id: UUID
    chapter_id: UUID
    base_revision_id: UUID
    direction_id: Sha256
    story_plan_id: Sha256
    preset: StructuralPreset
    reading_direction: ReadingDirection = "rtl"
    geometry: StructuralGeometryV1
    input_sha256: Sha256
    pages: tuple[StructuralPageRefV1, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _manifest_is_consistent(self) -> StructuralManifestV1:
        if [page.page_number for page in self.pages] != list(range(1, len(self.pages) + 1)):
            raise ValueError("manifest: page_order")
        if len({page.page_id for page in self.pages}) != len(self.pages):
            raise ValueError("manifest: duplicate_page")
        if self.geometry != preset_geometry(self.preset):
            raise ValueError("manifest: geometry")
        return self


def page_input_fingerprint(page: StructuralPageInputV1) -> str:
    """Lowercase SHA-256 of the canonical projected page input."""

    payload = {
        "schema_version": STRUCTURAL_NEMU_SCHEMA_VERSION,
        "engine_version": STRUCTURAL_ENGINE_VERSION,
        "svg_version": STRUCTURAL_SVG_VERSION,
        "page": page.model_dump(mode="json"),
    }
    return hashlib.sha256(_canonical_bytes(payload)).hexdigest()


def chapter_input_fingerprint(manifest: StructuralManifestV1) -> str:
    """Chapter fingerprint excluding its own digest and page output digests."""

    payload = manifest.model_dump(mode="json")
    payload.pop("input_sha256", None)
    for page in payload["pages"]:
        page.pop("layout_sha256", None)
        page.pop("svg_sha256", None)
    return hashlib.sha256(_canonical_bytes(payload)).hexdigest()


def encode_structural_manifest(manifest: StructuralManifestV1) -> bytes:
    validated = validated_for_write(manifest)
    if not isinstance(validated, StructuralManifestV1):
        raise ValueError("manifest validation produced another type")
    return encode_json(validated)


def decode_structural_manifest(data: bytes) -> StructuralManifestV1:
    payload = decode_json_object(data)
    if payload.get("schema_version") != STRUCTURAL_NEMU_SCHEMA_VERSION:
        raise ValueError("schema_version: unsupported")
    try:
        return StructuralManifestV1.model_validate(payload)
    except Exception:
        raise ValueError("structural manifest is invalid") from None


def structural_manifest_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode_structural_layout(layout: StructuralPageLayoutV1) -> bytes:
    validated = validated_for_write(layout)
    if not isinstance(validated, StructuralPageLayoutV1):
        raise ValueError("layout validation produced another type")
    return encode_json(validated)


def decode_structural_layout(data: bytes) -> StructuralPageLayoutV1:
    payload = decode_json_object(data)
    if payload.get("schema_version") != STRUCTURAL_NEMU_SCHEMA_VERSION:
        raise ValueError("schema_version: unsupported")
    try:
        return StructuralPageLayoutV1.model_validate(payload)
    except Exception:
        raise ValueError("structural layout is invalid") from None


class StructuralExportResult(FrozenDomainModel):
    """Public result of one successful chapter export."""

    model_config = _FROZEN

    manifest_id: Sha256
    manifest_path: NonBlankText
    manifest: StructuralManifestV1


def _canonical_bytes(payload: dict[str, object]) -> bytes:
    text = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return (text + "\n").encode("utf-8")


__all__ = [
    "BLOCKING_DIAGNOSTIC_CODES",
    "CachedStructuralPageV1",
    "CapacityUnit",
    "DIAGNOSTIC_CODES",
    "DiagnosticSeverity",
    "FIT_DIAGNOSTIC_CODES",
    "LayoutDiagnosticV1",
    "LetteringLineV1",
    "NormalizedEdgesV1",
    "PanelLayoutV1",
    "ProjectedBlockingV1",
    "ProjectedEyelineV1",
    "ProjectedPanelV1",
    "ProjectedTextV1",
    "RectPx",
    "STRUCTURAL_CELL_BUDGET",
    "STRUCTURAL_ENGINE_VERSION",
    "STRUCTURAL_FONT_SIZE",
    "STRUCTURAL_GUTTER_GAP",
    "STRUCTURAL_INSET",
    "STRUCTURAL_LINE_PITCH",
    "STRUCTURAL_MAX_FINDINGS",
    "STRUCTURAL_MAX_PANELS",
    "STRUCTURAL_MIN_ART",
    "STRUCTURAL_MIN_PANEL_HEIGHT",
    "STRUCTURAL_MIN_PANEL_WIDTH",
    "STRUCTURAL_NEMU_SCHEMA_VERSION",
    "STRUCTURAL_NOTE_HEIGHT",
    "STRUCTURAL_READING_DIRECTION",
    "STRUCTURAL_SVG_VERSION",
    "STRUCTURAL_TEXT_PADDING",
    "StructuralChapterInputV1",
    "StructuralExportResult",
    "StructuralGeometryV1",
    "StructuralManifestV1",
    "StructuralPageBlobRefV1",
    "StructuralPageInputV1",
    "StructuralPageLayoutV1",
    "StructuralPageRefV1",
    "StructuralPageResultV1",
    "StructuralPreset",
    "StructuralSourcePageV1",
    "TemplateCandidateV1",
    "TextAnchor",
    "TextReservationV1",
    "chapter_input_fingerprint",
    "decode_structural_layout",
    "decode_structural_manifest",
    "encode_structural_layout",
    "encode_structural_manifest",
    "normalized_edges",
    "page_input_fingerprint",
    "preset_geometry",
    "structural_manifest_digest",
    "structural_page_id",
    "structural_text_id",
    "xml_text_is_allowed",
]
