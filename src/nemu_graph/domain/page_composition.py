"""Versioned, IO-free contracts for layered page composition and export.

These values describe an immutable derived export over one published structural
page. They never carry file paths, image bytes, prompts, or mutable creative
data. Pixels only appear in the transient composition input and output.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Literal
from uuid import UUID, uuid5

from pydantic import Field, model_validator

from nemu_graph.domain.panel_direction import DesignSlotKind, TextKind
from nemu_graph.domain.render_drafts import ArtFrameV1
from nemu_graph.domain.structural_nemu import (
    LetteringLineV1,
    RectPx,
    StructuralGeometryV1,
    StructuralPageLayoutV1,
    StructuralPreset,
    TextAnchor,
)
from nemu_graph.domain.values import (
    FrozenDomainModel,
    NonBlankText,
    NonNegativeInt,
    PositiveInt,
    Sha256,
    VersionRef,
    WorkspacePath,
)

PAGE_EXPORT_SCHEMA_VERSION = 1
PAGE_EXPORT_RECIPE_VERSION = 1
PAGE_EXPORT_MAX_FINDINGS = 32
PAGE_EXPORT_MAX_SELECTIONS_PER_PAGE = 8
PAGE_EXPORT_MAX_DRAFTS_PER_PAGE = 8
PAGE_EXPORT_MAX_OVERLAYS_PER_PAGE = 8
PAGE_EXPORT_INPUT_LIMIT = 256 * 1024
PAGE_EXPORT_FONT_LIMIT = 32 * 1024 * 1024
PAGE_EXPORT_OVERLAY_LIMIT = 16 * 1024 * 1024
PAGE_EXPORT_PAGE_BUDGET = 64 * 1024 * 1024
PAGE_EXPORT_MANIFEST_LIMIT = 128 * 1024
PAGE_EXPORT_MEDIA_LIMIT = 32 * 1024 * 1024
PAGE_EXPORT_MAX_PIXELS = 4_194_304

PageLayerRole = Literal[
    "author_overlays",
    "sfx",
    "balloons_and_captions",
    "panel_borders",
    "structural_guides",
    "generated_drafts",
    "paper",
]
LayerKind = Literal["group", "layer"]
LayerOwner = Literal["generated", "artist"]

LAYER_ROLE_ORDER: tuple[str, ...] = (
    "author_overlays",
    "sfx",
    "balloons_and_captions",
    "panel_borders",
    "structural_guides",
    "generated_drafts",
    "paper",
)
LAYER_ROLE_NAMES = {
    "author_overlays": "Author Overlays",
    "sfx": "SFX",
    "balloons_and_captions": "Balloons and Captions",
    "panel_borders": "Panel Borders",
    "structural_guides": "Structural Guides",
    "generated_drafts": "Generated Drafts",
    "paper": "Paper",
}
PAGE_EXPORT_FINDING_CODES = frozenset(
    {
        "invalid_request",
        "invalid_selector",
        "invalid_page",
        "invalid_panel",
        "duplicate_selection",
        "limit_exceeded",
        "font_required",
        "font_invalid",
        "glyph_missing",
        "text_unfit",
        "invalid_layer_png",
        "invalid_layer_dimensions",
        "layer_limit",
        "draft_not_published",
        "draft_mismatch",
        "overlay_mismatch",
        "reference_mismatch",
        "unsupported_layer",
        "internal_layer",
    }
)
PAGE_EXPORT_MEMBER_KINDS = ("ora", "png", "pdf", "layers", "text")
PAGE_EXPORT_MEDIA_TYPES = {
    "ora": "image/openraster",
    "png": "image/png",
    "pdf": "application/pdf",
    "layers": "application/json",
    "text": "application/json",
}


def page_export_layer_id(
    page_id: UUID,
    role: str,
    kind: LayerKind,
    subject: str,
) -> UUID:
    """Stable logical layer/group identity scoped to one structural page."""

    return uuid5(page_id, f"nemu:page-export:v1:{role}:{kind}:{subject}")


class PageExportFindingV1(FrozenDomainModel):
    """One bounded, fixed-code diagnostic produced by the export path."""

    code: NonBlankText
    message: NonBlankText
    page_number: PositiveInt | None = None
    panel_id: UUID | None = None
    text_id: UUID | None = None
    overlay_id: UUID | None = None
    role: PageLayerRole | None = None

    @model_validator(mode="after")
    def _code_is_supported(self) -> PageExportFindingV1:
        if self.code not in PAGE_EXPORT_FINDING_CODES:
            raise ValueError("finding: unknown_code")
        return self


class PageExportFontV1(FrozenDomainModel):
    """One explicitly selected font file and face index."""

    path: WorkspacePath
    sha256: Sha256
    index: NonNegativeInt = 0


class PageExportDraftSelectionRequestV1(FrozenDomainModel):
    """One explicit panel-to-draft selection inside the request document."""

    panel_id: UUID
    draft_id: UUID


class PageExportOverlayRequestV1(FrozenDomainModel):
    """One explicit user-owned PNG snapshot selection."""

    overlay_id: UUID
    panel_id: UUID | None = None
    path: WorkspacePath
    sha256: Sha256


class PageExportPageRequestV1(FrozenDomainModel):
    """Optional selections for exactly one page; order is explicit."""

    page_id: UUID
    drafts: tuple[PageExportDraftSelectionRequestV1, ...] = Field(
        default=(), max_length=PAGE_EXPORT_MAX_DRAFTS_PER_PAGE
    )
    overlays: tuple[PageExportOverlayRequestV1, ...] = Field(
        default=(), max_length=PAGE_EXPORT_MAX_OVERLAYS_PER_PAGE
    )

    @model_validator(mode="after")
    def _selectors_are_distinct(self) -> PageExportPageRequestV1:
        panels = [item.panel_id for item in self.drafts]
        if len(set(panels)) != len(panels):
            raise ValueError("request: duplicate_draft_panel")
        overlays = [item.overlay_id for item in self.overlays]
        if len(set(overlays)) != len(overlays):
            raise ValueError("request: duplicate_overlay")
        return self


class PageExportRequestV1(FrozenDomainModel):
    """The one bounded inputs document accepted by ``nemu page-export``."""

    schema_version: Literal[1] = 1
    font: PageExportFontV1 | None = None
    pages: tuple[PageExportPageRequestV1, ...] = ()

    @model_validator(mode="after")
    def _pages_and_overlays_are_distinct(self) -> PageExportRequestV1:
        page_ids = [item.page_id for item in self.pages]
        if len(set(page_ids)) != len(page_ids):
            raise ValueError("request: duplicate_page")
        overlays = [overlay.overlay_id for page in self.pages for overlay in page.overlays]
        if len(set(overlays)) != len(overlays):
            raise ValueError("request: duplicate_overlay")
        return self


class PageApprovedAssetV1(FrozenDomainModel):
    """One exact approved media pin that remains outside page geometry."""

    asset: VersionRef
    blob_id: UUID
    sha256: Sha256


class PageApprovedReferenceV1(FrozenDomainModel):
    """Applicable approved design provenance for one selected panel."""

    panel_id: UUID
    kind: DesignSlotKind
    subject_id: UUID | None = None
    entry: VersionRef
    approval: VersionRef
    variant: VersionRef
    digest: Sha256
    assets: tuple[PageApprovedAssetV1, ...] = Field(default=(), max_length=64)


class PageDraftMediaV1(FrozenDomainModel):
    """Verified identity of one published generated draft bound to a panel."""

    panel_id: UUID
    draft_id: UUID
    manifest_id: Sha256
    media_id: Sha256
    width: PositiveInt
    height: PositiveInt
    frame: ArtFrameV1


class PageOverlayMediaV1(FrozenDomainModel):
    """Verified identity of one selected author-owned PNG snapshot."""

    overlay_id: UUID
    panel_id: UUID | None = None
    sha256: Sha256
    width: PositiveInt
    height: PositiveInt
    owner: Literal["artist"] = "artist"


class PageTextItemV1(FrozenDomainModel):
    """One exact source line with its verified reservation and display slices."""

    panel_id: UUID
    text_id: UUID
    event_id: PositiveInt
    kind: TextKind
    text: NonBlankText
    sha256: Sha256
    anchor: TextAnchor
    lines: tuple[LetteringLineV1, ...] = Field(min_length=1)


class PageTextSourceV1(FrozenDomainModel):
    """Canonical JSON exchange of dialogue, caption, and SFX source text."""

    schema_version: Literal[1] = 1
    page_id: UUID
    page_number: PositiveInt
    structural_manifest_id: Sha256
    layout_sha256: Sha256
    base_revision_id: UUID
    visual_revision_id: UUID
    story_plan_id: Sha256
    reading_order: tuple[UUID, ...] = Field(min_length=1)
    items: tuple[PageTextItemV1, ...] = ()

    @model_validator(mode="after")
    def _reading_order_is_exact(self) -> PageTextSourceV1:
        if any(item.panel_id not in self.reading_order for item in self.items):
            raise ValueError("text_source: outside_page")
        order = [panel for panel in self.reading_order if panel in {i.panel_id for i in self.items}]
        positions = [order.index(item.panel_id) for item in self.items]
        if positions != sorted(positions):
            raise ValueError("text_source: panel_order")
        return self


class PageCompositionInputV1(FrozenDomainModel):
    """Validated, read-only input for composing exactly one structural page."""

    schema_version: Literal[1] = 1
    page_id: UUID
    page_number: PositiveInt
    page_count: PositiveInt
    preset: StructuralPreset
    geometry: StructuralGeometryV1
    base_revision_id: UUID
    visual_revision_id: UUID
    structural_manifest_id: Sha256
    layout_sha256: Sha256
    story_plan_id: Sha256
    direction_id: Sha256
    layout: StructuralPageLayoutV1
    text: PageTextSourceV1
    references: tuple[PageApprovedReferenceV1, ...] = ()
    drafts: tuple[PageDraftMediaV1, ...] = ()
    overlays: tuple[PageOverlayMediaV1, ...] = ()
    font_sha256: Sha256 | None = None
    font_index: NonNegativeInt | None = None

    @model_validator(mode="after")
    def _composition_input_is_bound(self) -> PageCompositionInputV1:
        if self.layout.page_id != self.page_id or self.layout.page_number != self.page_number:
            raise ValueError("composition: page_binding")
        if self.text.page_id != self.page_id or self.text.layout_sha256 != self.layout_sha256:
            raise ValueError("composition: text_binding")
        frames = self.layout.reading_order
        panels = {item.panel_id for item in self.layout.panels}
        for draft in self.drafts:
            if draft.panel_id not in panels:
                raise ValueError("composition: draft_panel")
        for overlay in self.overlays:
            if overlay.panel_id is not None and overlay.panel_id not in panels:
                raise ValueError("composition: overlay_panel")
        if tuple(item.panel_id for item in self.drafts) and not all(
            panel in frames for panel in (item.panel_id for item in self.drafts)
        ):
            raise ValueError("composition: draft_order")
        return self


@dataclass(frozen=True, slots=True)
class PageCompositionAssets:
    """Transient verified bytes consumed by raster composition only."""

    font_bytes: bytes | None = None
    draft_png: tuple[tuple[UUID, bytes], ...] = ()
    overlay_png: tuple[tuple[UUID, bytes], ...] = ()


@dataclass(frozen=True, slots=True)
class ComposedLayerV1:
    """One ordered group or raster leaf with its integer page origin."""

    layer_id: UUID
    parent_id: UUID | None
    kind: LayerKind
    role: PageLayerRole
    owner: LayerOwner
    name: str
    visible: bool
    x: int = 0
    y: int = 0
    png: bytes | None = None
    panel_id: UUID | None = None
    text_id: UUID | None = None
    overlay_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class ComposedPageV1:
    """One authoritative page raster tree plus its opaque RGB composite."""

    page_id: UUID
    page_number: int
    width: int
    height: int
    layers: tuple[ComposedLayerV1, ...]
    composite_rgb: bytes


class PageLayerMapRowV1(FrozenDomainModel):
    """One stack entry mapped back to its stable sidecar identity."""

    id: UUID
    parent_id: UUID | None
    kind: LayerKind
    role: PageLayerRole
    owner: LayerOwner
    panel_id: UUID | None = None
    text_id: UUID | None = None
    overlay_id: UUID | None = None
    name: NonBlankText
    src: WorkspacePath | None = None


class PageLayerMapV1(FrozenDomainModel):
    """Sidecar map from page/panel/role/revision to ORA layer names and IDs."""

    schema_version: Literal[1] = 1
    page_id: UUID
    page_number: PositiveInt
    structural_manifest_id: Sha256
    layout_sha256: Sha256
    base_revision_id: UUID
    visual_revision_id: UUID
    ora_sha256: Sha256
    reading_order: tuple[UUID, ...] = Field(min_length=1)
    rows: tuple[PageLayerMapRowV1, ...] = Field(min_length=1)


class PageExportMemberV1(FrozenDomainModel):
    """One immutable output member and its exact published bytes."""

    kind: Literal["ora", "png", "pdf", "layers", "text"]
    sha256: Sha256
    size_bytes: PositiveInt
    media_type: NonBlankText

    @model_validator(mode="after")
    def _media_type_matches(self) -> PageExportMemberV1:
        if self.media_type != PAGE_EXPORT_MEDIA_TYPES[self.kind]:
            raise ValueError("member: media_type")
        return self


class PageExportDraftV1(FrozenDomainModel):
    """Manifest record of one selected generated draft."""

    panel_id: UUID
    draft_id: UUID
    manifest_id: Sha256
    media_id: Sha256
    sha256: Sha256


class PageExportOverlayV1(FrozenDomainModel):
    """Manifest record of one selected author-owned snapshot."""

    overlay_id: UUID
    panel_id: UUID | None = None
    sha256: Sha256
    owner: Literal["artist"] = "artist"


class PageExportFontRecordV1(FrozenDomainModel):
    """Manifest record of the pinned font actually used by a page."""

    sha256: Sha256
    index: NonNegativeInt


class PageExportPageV1(FrozenDomainModel):
    """Manifest record for one fully published page."""

    page_id: UUID
    page_number: PositiveInt
    layout_sha256: Sha256
    reading_order: tuple[UUID, ...] = Field(min_length=1)
    font: PageExportFontRecordV1 | None = None
    references: tuple[PageApprovedReferenceV1, ...] = ()
    drafts: tuple[PageExportDraftV1, ...] = ()
    overlays: tuple[PageExportOverlayV1, ...] = ()
    members: tuple[PageExportMemberV1, ...] = Field(min_length=5)


class PageExportToolchainV1(FrozenDomainModel):
    """Exact encoder build that produced the deterministic member bytes."""

    pillow: NonBlankText
    freetype: NonBlankText
    fonttools: NonBlankText
    zlib: NonBlankText


class PageExportManifestV1(FrozenDomainModel):
    """Immutable per-export manifest; its canonical digest is the export ID."""

    schema_version: Literal[1] = 1
    recipe_version: PositiveInt = 1
    toolchain: PageExportToolchainV1
    project_id: UUID
    chapter_id: UUID
    base_revision_id: UUID
    visual_revision_id: UUID
    structural_manifest_id: Sha256
    direction_id: Sha256
    preset: StructuralPreset
    page_count: PositiveInt
    pages: tuple[PageExportPageV1, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _manifest_is_consistent(self) -> PageExportManifestV1:
        if len(self.pages) != self.page_count:
            raise ValueError("manifest: page_count")
        if len({page.page_id for page in self.pages}) != len(self.pages):
            raise ValueError("manifest: duplicate_page")
        for page in self.pages:
            kinds = [member.kind for member in page.members]
            if len(set(kinds)) != len(kinds) or set(kinds) != set(PAGE_EXPORT_MEMBER_KINDS):
                raise ValueError("manifest: member_coverage")
        if [page.page_number for page in self.pages] != sorted(
            page.page_number for page in self.pages
        ):
            raise ValueError("manifest: page_order")
        return self


class PageExportResultV1(FrozenDomainModel):
    """Public result of one successful page-export request."""

    export_id: Sha256
    manifest_path: NonBlankText
    page_count: PositiveInt


def canonical_manifest_bytes(manifest: PageExportManifestV1) -> bytes:
    """Canonical UTF-8 bytes whose SHA-256 is the manifest ID."""

    from nemu_graph.domain.project_codec import encode_json

    return encode_json(manifest)


def manifest_id(manifest: PageExportManifestV1) -> str:
    return hashlib.sha256(canonical_manifest_bytes(manifest)).hexdigest()


def finding(
    code: str,
    message: str,
    *,
    page_number: int | None = None,
    panel_id: UUID | None = None,
    text_id: UUID | None = None,
    overlay_id: UUID | None = None,
    role: str | None = None,
) -> PageExportFindingV1:
    return PageExportFindingV1(
        code=code,
        message=message,
        page_number=page_number,
        panel_id=panel_id,
        text_id=text_id,
        overlay_id=overlay_id,
        role=role,  # type: ignore[arg-type]
    )


def bounded_findings(
    findings: list[PageExportFindingV1],
) -> tuple[tuple[PageExportFindingV1, ...], int]:
    """Deterministically keep at most the supported number of findings."""

    ordered = sorted(
        findings,
        key=lambda item: (
            item.page_number or 0,
            item.code,
            str(item.panel_id or ""),
            str(item.text_id or ""),
            str(item.overlay_id or ""),
        ),
    )
    kept = tuple(ordered[:PAGE_EXPORT_MAX_FINDINGS])
    return kept, max(0, len(ordered) - len(kept))


def layout_rect(page: StructuralPageLayoutV1) -> RectPx:
    return page.geometry.trim


__all__ = [
    "ComposedLayerV1",
    "ComposedPageV1",
    "LAYER_ROLE_NAMES",
    "LAYER_ROLE_ORDER",
    "LayerKind",
    "LayerOwner",
    "PAGE_EXPORT_FINDING_CODES",
    "PAGE_EXPORT_FONT_LIMIT",
    "PAGE_EXPORT_INPUT_LIMIT",
    "PAGE_EXPORT_MAX_FINDINGS",
    "PAGE_EXPORT_MAX_OVERLAYS_PER_PAGE",
    "PAGE_EXPORT_MAX_PIXELS",
    "PAGE_EXPORT_MAX_SELECTIONS_PER_PAGE",
    "PAGE_EXPORT_MANIFEST_LIMIT",
    "PAGE_EXPORT_MEDIA_LIMIT",
    "PAGE_EXPORT_MEMBER_KINDS",
    "PAGE_EXPORT_MEDIA_TYPES",
    "PAGE_EXPORT_OVERLAY_LIMIT",
    "PAGE_EXPORT_PAGE_BUDGET",
    "PAGE_EXPORT_RECIPE_VERSION",
    "PAGE_EXPORT_SCHEMA_VERSION",
    "PageApprovedAssetV1",
    "PageApprovedReferenceV1",
    "PageCompositionAssets",
    "PageCompositionInputV1",
    "PageDraftMediaV1",
    "PageExportDraftSelectionRequestV1",
    "PageExportDraftV1",
    "PageExportFindingV1",
    "PageExportFontRecordV1",
    "PageExportFontV1",
    "PageExportManifestV1",
    "PageExportMemberV1",
    "PageExportOverlayRequestV1",
    "PageExportOverlayV1",
    "PageExportPageRequestV1",
    "PageExportPageV1",
    "PageExportRequestV1",
    "PageExportResultV1",
    "PageExportToolchainV1",
    "PageLayerMapRowV1",
    "PageLayerMapV1",
    "PageLayerRole",
    "PageOverlayMediaV1",
    "PageTextItemV1",
    "PageTextSourceV1",
    "bounded_findings",
    "canonical_manifest_bytes",
    "finding",
    "layout_rect",
    "manifest_id",
    "page_export_layer_id",
]
