"""Immutable asset-manifest metadata and model-level reference validation."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import PurePosixPath
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from nemu_graph.domain.project import Project
from nemu_graph.domain.revisions import ArtifactRef
from nemu_graph.domain.values import (
    CreativeProvenance,
    DomainModel,
    NonBlankText,
    NonNegativeInt,
    PositiveInt,
    Sha256,
    SourceProvenance,
    VersionRef,
    WorkspacePath,
)
from nemu_graph.domain.visual_bible import (
    AppearanceVariant,
    Character,
    Location,
    SourceRecord,
    VisualBible,
    VisualBibleEntry,
)

_BLOB_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_BLOB_DIRECTORY = ".nemu/assets"

JsonScalar = str | bool | Annotated[int, Field(strict=True)] | float | None


class CatalogBlobRef(DomainModel):
    """An immutable reference/concept blob under ``.nemu/assets``."""

    blob_id: UUID
    path: WorkspacePath
    sha256: Sha256

    @model_validator(mode="after")
    def _path_is_canonical(self) -> CatalogBlobRef:
        pure = PurePosixPath(self.path)
        if pure.parent.as_posix() != _BLOB_DIRECTORY:
            raise ValueError("blob.path: directory")
        prefix = str(self.blob_id)
        name = pure.name
        if not name.startswith(prefix):
            raise ValueError("blob.path: id_mismatch")
        if name[len(prefix) :] not in _BLOB_SUFFIXES:
            raise ValueError("blob.path: suffix")
        return self


class VisualPrompt(DomainModel):
    positive: NonBlankText
    negative: str | None = None


class GenerationProvenance(DomainModel):
    """Renderer inputs and scalar parameters; never pixels, prompts, or SDK types."""

    prompt: VisualPrompt
    renderer: NonBlankText
    renderer_version: NonBlankText
    width_px: PositiveInt
    height_px: PositiveInt
    seed: NonNegativeInt | None = None
    parameters: dict[str, JsonScalar] = Field(default_factory=dict)
    references: tuple[VersionRef, ...] = ()
    visual_bible: tuple[VersionRef, ...] = ()


class _AssetRecord(DomainModel):
    id: UUID
    version: PositiveInt
    source: SourceProvenance


class ReferenceAsset(_AssetRecord):
    source: CreativeProvenance
    blob: CatalogBlobRef
    label: NonBlankText


class ConceptAsset(_AssetRecord):
    blob: CatalogBlobRef
    brief: VersionRef
    origin: Literal["artist", "generated"]
    generation: GenerationProvenance | None = None

    @model_validator(mode="after")
    def _origin_matches_provenance(self) -> ConceptAsset:
        if self.origin == "generated" and self.generation is None:
            raise ValueError("generation: generated_required")
        if self.origin == "artist" and self.generation is not None:
            raise ValueError("generation: artist_forbidden")
        if self.source.is_concept and (
            self.source.kind != "concept_generated" or self.origin != "generated"
        ):
            raise ValueError("concept.source: invalid_concept_provenance")
        return self


class RenderArtifact(_AssetRecord):
    source: CreativeProvenance
    panel_id: UUID
    artifact: ArtifactRef
    generation: GenerationProvenance

    @field_validator("artifact")
    @classmethod
    def _kind_is_render(cls, value: ArtifactRef) -> ArtifactRef:
        if value.kind != "render":
            raise ValueError("artifact: kind")
        return value


class PageArtifact(_AssetRecord):
    source: CreativeProvenance
    page_id: UUID
    artifact: ArtifactRef
    input_renders: tuple[VersionRef, ...] = ()
    composer: NonBlankText
    composer_version: NonBlankText

    @field_validator("artifact")
    @classmethod
    def _kind_is_layered_or_export(cls, value: ArtifactRef) -> ArtifactRef:
        if value.kind not in {"layered", "export"}:
            raise ValueError("artifact: kind")
        return value

    @model_validator(mode="after")
    def _inputs_are_unique(self) -> PageArtifact:
        keys = {(ref.id, ref.version) for ref in self.input_renders}
        if len(keys) != len(self.input_renders):
            raise ValueError("input_renders: duplicate")
        return self


class _Keyed(Protocol):
    id: UUID
    version: int


class AssetManifest(DomainModel):
    """Sidecar metadata binding creative records to immutable artifacts."""

    schema_version: Literal[1]
    project_id: UUID
    revision_id: UUID
    sources: tuple[SourceRecord, ...] = ()
    references: tuple[ReferenceAsset, ...] = ()
    concepts: tuple[ConceptAsset, ...] = ()
    renders: tuple[RenderArtifact, ...] = ()
    pages: tuple[PageArtifact, ...] = ()
    visual_bible: VisualBible = Field(default_factory=VisualBible)

    @field_validator("schema_version", mode="before")
    @classmethod
    def _version_is_exact_integer(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("schema_version: unsupported")
        return value

    @model_validator(mode="after")
    def _records_are_unique(self) -> AssetManifest:
        _index(self.references, "references")
        _index(self.concepts, "concepts")
        _index(self.renders, "renders")
        _index(self.pages, "pages")

        source_keys = {(source.source_id, source.sha256) for source in self.sources}
        if len(source_keys) != len(self.sources):
            raise ValueError("sources: duplicate")

        _check_blob_bindings(self.references, self.concepts)
        _check_artifact_bindings(self.renders, self.pages)
        return self


def _index[KeyedT: _Keyed](records: Sequence[KeyedT], kind: str) -> dict[tuple[UUID, int], KeyedT]:
    indexed: dict[tuple[UUID, int], KeyedT] = {}
    for record in records:
        key = (record.id, record.version)
        if key in indexed:
            raise ValueError(f"{kind}: duplicate_version")
        indexed[key] = record
    return indexed


def _check_blob_bindings(
    references: Sequence[ReferenceAsset],
    concepts: Sequence[ConceptAsset],
) -> None:
    by_id: dict[UUID, CatalogBlobRef] = {}
    by_path: dict[str, CatalogBlobRef] = {}
    blobs = [record.blob for record in references] + [record.blob for record in concepts]
    for blob in blobs:
        existing = by_id.get(blob.blob_id)
        if existing is not None and existing != blob:
            raise ValueError("blobs: rebound_id")
        existing = by_path.get(blob.path)
        if existing is not None and existing != blob:
            raise ValueError("blobs: rebound_path")
        by_id[blob.blob_id] = blob
        by_path[blob.path] = blob


def _check_artifact_bindings(
    renders: Sequence[RenderArtifact],
    pages: Sequence[PageArtifact],
) -> None:
    by_id: dict[UUID, ArtifactRef] = {}
    by_path: dict[str, ArtifactRef] = {}
    artifacts = [record.artifact for record in renders] + [record.artifact for record in pages]
    for artifact in artifacts:
        existing = by_id.get(artifact.artifact_id)
        if existing is not None and existing != artifact:
            raise ValueError("artifacts: rebound_id")
        existing = by_path.get(artifact.path)
        if existing is not None and existing != artifact:
            raise ValueError("artifacts: rebound_path")
        by_id[artifact.artifact_id] = artifact
        by_path[artifact.path] = artifact


def _validate_source(
    source: SourceProvenance,
    sources: Sequence[SourceRecord],
    expected_kind: str | None = None,
) -> None:
    if source.kind != "authored" or source.source_id is None:
        return
    for record in sources:
        if record.source_id == source.source_id and record.sha256 == source.source_sha256:
            if expected_kind is not None and record.kind != expected_kind:
                raise ValueError("source: kind")
            return
    raise ValueError("source: unresolved")


def _latest_by_id[KeyedT: _Keyed](
    records: Iterable[KeyedT],
    identifier: UUID,
) -> KeyedT | None:
    best: KeyedT | None = None
    for record in records:
        if record.id != identifier:
            continue
        if best is None or record.version > best.version:
            best = record
    return best


def _version_key(ref: VersionRef) -> tuple[UUID, int]:
    return (ref.id, ref.version)


def _require_ref(
    index: Mapping[tuple[UUID, int], object],
    ref: VersionRef,
    label: str,
) -> None:
    if _version_key(ref) not in index:
        raise ValueError(f"{label}: unresolved")


def _validate_generation(
    generation: GenerationProvenance,
    references: Mapping[tuple[UUID, int], ReferenceAsset],
    entries: Sequence[VisualBibleEntry],
) -> None:
    for ref in generation.references:
        _require_ref(references, ref, "generation.references")
    entry_keys = {(entry.id, entry.version) for entry in entries}
    for ref in generation.visual_bible:
        if _version_key(ref) not in entry_keys:
            raise ValueError("generation.visual_bible: unresolved")


def validate_asset_links(
    project: Project,
    manifest: AssetManifest,
    *,
    parent_assets: AssetManifest | None = None,
    check_new_targets: bool = False,
) -> None:
    """Resolve every catalog, provenance, generation, and creative reference."""

    if manifest.project_id != project.id:
        raise ValueError("asset manifest project id does not match")

    visual_bible = manifest.visual_bible
    sources = manifest.sources
    for character in visual_bible.characters:
        _validate_source(character.source, sources, "character")
    for location in visual_bible.locations:
        _validate_source(location.source, sources, "location")
    for prop in visual_bible.props:
        _validate_source(prop.source, sources)
    for brief in visual_bible.briefs:
        _validate_source(brief.source, sources, "brief")
    for appearance in visual_bible.appearances:
        _validate_source(appearance.source, sources)
    for variant in visual_bible.variants:
        _validate_source(variant.source, sources)
    for approval in visual_bible.approvals:
        _validate_source(approval.source, sources)
    for entry in visual_bible.entries:
        _validate_source(entry.source, sources)

    characters = _index(visual_bible.characters, "characters")
    appearances = _index(visual_bible.appearances, "appearances")
    locations = _index(visual_bible.locations, "locations")
    props = _index(visual_bible.props, "props")
    briefs = _index(visual_bible.briefs, "briefs")
    variants = _index(visual_bible.variants, "variants")
    approvals = _index(visual_bible.approvals, "approvals")
    reference_index = _index(manifest.references, "references")
    concept_index = _index(manifest.concepts, "concepts")
    render_index = _index(manifest.renders, "renders")

    for appearance in visual_bible.appearances:
        _require_ref(characters, appearance.character, "appearance.character")
    subject_index: dict[str, Mapping[tuple[UUID, int], object]] = {
        "character": characters,
        "appearance": appearances,
        "location": locations,
        "prop": props,
    }
    for brief in visual_bible.briefs:
        if brief.subject is not None:
            _require_ref(subject_index[brief.subject.kind], brief.subject.ref, "brief.subject")
    for variant in visual_bible.variants:
        _require_ref(briefs, variant.brief, "variant.brief")
    for concept in manifest.concepts:
        linked_brief = briefs.get(_version_key(concept.brief))
        if linked_brief is None:
            raise ValueError("concept.brief: unresolved")
        if linked_brief.design is not None:
            expected_source = "authored" if concept.origin == "artist" else "concept_generated"
            if concept.source.kind != expected_source:
                raise ValueError("concept.source: origin_mismatch")
        elif concept.source.is_concept:
            raise ValueError("concept.source: legacy_brief")
    for approval in visual_bible.approvals:
        _require_ref(variants, approval.variant, "approval.variant")
    for entry in visual_bible.entries:
        if entry.approval is not None:
            _require_ref(approvals, entry.approval, "entry.approval")

    for variant in visual_bible.variants:
        for asset_ref in variant.concept_assets:
            asset = concept_index.get(_version_key(asset_ref))
            if asset is None:
                raise ValueError("variant.concept_assets: unresolved")
            if asset.brief != variant.brief:
                raise ValueError("variant.concept_assets: brief_mismatch")

    for reference in manifest.references:
        _validate_source(reference.source, sources)
    for concept in manifest.concepts:
        _validate_source(concept.source, sources)
        if concept.generation is not None:
            _validate_generation(concept.generation, reference_index, visual_bible.entries)
    for render in manifest.renders:
        _validate_source(render.source, sources)
        _validate_generation(render.generation, reference_index, visual_bible.entries)
    for page in manifest.pages:
        _validate_source(page.source, sources)
        for input_ref in page.input_renders:
            _require_ref(render_index, input_ref, "page.input_renders")

    _validate_creative_refs(project, characters, appearances, locations)

    if not check_new_targets:
        return

    parent_render_keys = (
        set() if parent_assets is None else {(r.id, r.version) for r in parent_assets.renders}
    )
    parent_page_keys = (
        set() if parent_assets is None else {(p.id, p.version) for p in parent_assets.pages}
    )
    panel_pages = {
        panel.id: page.id
        for chapter in project.chapters
        for page in chapter.pages
        for panel in page.panels
    }
    project_pages = {page.id for chapter in project.chapters for page in chapter.pages}

    for render in manifest.renders:
        if (render.id, render.version) in parent_render_keys:
            continue
        if render.panel_id not in panel_pages:
            raise ValueError("render.panel_id: unresolved")

    for page in manifest.pages:
        if (page.id, page.version) in parent_page_keys:
            continue
        if page.page_id not in project_pages:
            raise ValueError("page.page_id: unresolved")
        for input_ref in page.input_renders:
            render = render_index[_version_key(input_ref)]
            if panel_pages.get(render.panel_id) != page.page_id:
                raise ValueError("page.input_renders: wrong_page")


def _validate_creative_refs(
    project: Project,
    characters: Mapping[tuple[UUID, int], Character],
    appearances: Mapping[tuple[UUID, int], AppearanceVariant],
    locations: Mapping[tuple[UUID, int], Location],
) -> None:
    character_values = characters.values()
    appearance_values = appearances.values()
    location_values = locations.values()

    for chapter in project.chapters:
        for scene in chapter.scenes:
            if scene.location_id is not None:
                if _latest_by_id(location_values, scene.location_id) is None:
                    raise ValueError("scene.location_id: unresolved")
            for beat in scene.beats:
                state = beat.spatial_state
                if state is None:
                    continue
                if state.location_id is not None:
                    if _latest_by_id(location_values, state.location_id) is None:
                        raise ValueError("spatial_state.location_id: unresolved")
                for placement in state.placements:
                    if _latest_by_id(character_values, placement.character_id) is None:
                        raise ValueError("placement.character_id: unresolved")
                    if placement.appearance_variant_id is not None:
                        variant = _latest_by_id(
                            appearance_values,
                            placement.appearance_variant_id,
                        )
                        if variant is None:
                            raise ValueError("placement.appearance_variant_id: unresolved")
                        if variant.character.id != placement.character_id:
                            raise ValueError("placement.appearance_variant_id: lineage")
        for page in chapter.pages:
            for panel in page.panels:
                for line in panel.dialogue:
                    if line.speaker_id is not None:
                        if _latest_by_id(character_values, line.speaker_id) is None:
                            raise ValueError("dialogue.speaker_id: unresolved")


__all__ = [
    "AssetManifest",
    "CatalogBlobRef",
    "ConceptAsset",
    "GenerationProvenance",
    "JsonScalar",
    "PageArtifact",
    "ReferenceAsset",
    "RenderArtifact",
    "VisualPrompt",
    "validate_asset_links",
]
