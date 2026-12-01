"""Snapshot artist sheets and assemble immutable, reviewable alternatives."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from nemu_graph.domain.assets import (
    AssetManifest,
    CatalogBlobRef,
    ConceptAsset,
    GenerationProvenance,
    VisualPrompt,
)
from nemu_graph.domain.concept_png import concept_png_dimensions
from nemu_graph.domain.concepts import (
    ArtistMediaManifestV1,
    ArtistMediaSnapshotV1,
    CandidatePackageV1,
    ConceptAlternativeV1,
    ConceptArtistRoundV1,
    ConceptPlanningSeedV1,
    ConceptReferenceV1,
    ConceptSheetSnapshotV1,
    ConceptStagedSheetV1,
    DesignCandidate,
    PlannedAlternativeV1,
    PlannedBriefV1,
    concept_digest,
    concept_id,
    decode_concept,
    encode_concept,
    version_key,
)
from nemu_graph.domain.project_codec import encode_json
from nemu_graph.domain.values import FrozenDomainModel, Sha256, SourceProvenance, VersionRef
from nemu_graph.domain.visual_bible import ConceptBrief, DesignSheetV1, DesignVariant, SheetKind
from nemu_graph.errors import InvalidDataError, NemuError, StorageError
from nemu_graph.generation.models import (
    CONCEPT_FIXTURE_DIMENSIONS,
    CONCEPT_FIXTURE_RECIPE,
    CONCEPT_FIXTURE_VERSION,
    ConceptGenerationRequestV1,
    ConceptReferencePackageV1,
    RenderRequest,
    concept_reference_key,
)
from nemu_graph.generation.stages import canonical_json_bytes
from nemu_graph.services.ports import ConceptBlobStore, ConceptMediaCache, RenderBackend

_LOGGER = logging.getLogger("nemu_graph.services.concept_media")


def snapshot_artist_media(
    document: bytes,
    sheet_kinds: tuple[SheetKind, ...],
    *,
    read_sheet: Callable[[str], bytes],
    blobs: ConceptBlobStore,
) -> ArtistMediaSnapshotV1:
    try:
        original = decode_concept(document, ArtistMediaManifestV1)
        rounds = tuple(
            item.model_copy(
                update={
                    "alternatives": tuple(
                        alternative.model_copy(
                            update={
                                "sheets": tuple(
                                    sorted(alternative.sheets, key=lambda sheet: sheet.kind)
                                )
                            }
                        )
                        for alternative in sorted(item.alternatives, key=lambda choice: choice.key)
                    )
                }
            )
            for item in original.rounds
        )
        normalized = ArtistMediaManifestV1(rounds=rounds)
    except ValueError:
        raise InvalidDataError("artist media manifest is invalid") from None

    metadata = []
    snapshots = []
    for item in normalized.rounds:
        alternatives = []
        for choice in item.alternatives:
            alternatives.append(
                ConceptAlternativeV1(
                    key=choice.key, label=choice.label, description=choice.description
                )
            )
            for sheet in choice.sheets:
                if sheet.kind not in sheet_kinds:
                    raise InvalidDataError("artist media contains an unrequested sheet")
                data = read_sheet(sheet.path)
                try:
                    width, height = concept_png_dimensions(data)
                except ValueError:
                    raise InvalidDataError("artist sheet PNG is invalid") from None
                if concept_digest(data) != sheet.sha256:
                    raise InvalidDataError("artist sheet digest does not match")
                blob = blobs.stage_concept_blob(data, sheet.sha256)
                snapshots.append(
                    ConceptSheetSnapshotV1(
                        round=item.round,
                        alternative_key=choice.key,
                        kind=sheet.kind,
                        blob=blob,
                        width=width,
                        height=height,
                        size_bytes=len(data),
                    )
                )
        metadata.append(ConceptArtistRoundV1(round=item.round, alternatives=tuple(alternatives)))
    return ArtistMediaSnapshotV1(
        manifest_sha256=concept_digest(encode_concept(normalized)),
        rounds=tuple(metadata),
        sheets=tuple(snapshots),
    )


def concept_reference_package(seed: ConceptPlanningSeedV1) -> ConceptReferencePackageV1:
    items = [
        ConceptReferenceV1(
            role="artist_reference", asset=pin.asset, blob_id=pin.blob_id, sha256=pin.sha256
        )
        for pin in seed.artist_references
    ]
    for approved in seed.approved_references:
        items.extend(
            ConceptReferenceV1(
                role="approved_design",
                asset=pin.asset,
                blob_id=pin.blob_id,
                sha256=pin.sha256,
                entry=approved.applicable_entry,
                approval=approved.approval,
            )
            for pin in approved.media
        )
    unique: dict[tuple[str, UUID, int], ConceptReferenceV1] = {}
    for item in items:
        key = concept_reference_key(item)
        if key in unique and unique[key] != item:
            raise InvalidDataError("concept references have inconsistent pins")
        unique[key] = item
    try:
        return ConceptReferencePackageV1(items=tuple(unique[key] for key in sorted(unique)))
    except ValueError:
        raise InvalidDataError("concept reference package exceeds its limit") from None


def verify_concept_references(
    references: ConceptReferencePackageV1,
    manifest: AssetManifest,
    blobs: ConceptBlobStore,
) -> None:
    """Verify exact input records and bytes in a previously pinned revision."""
    artist = {(item.id, item.version): item.blob for item in manifest.references}
    generated = {(item.id, item.version): item.blob for item in manifest.concepts}
    bible = manifest.visual_bible
    entries = {(item.id, item.version): item for item in bible.entries}
    approvals = {(item.id, item.version): item for item in bible.approvals}
    variants = {(item.id, item.version): item for item in bible.variants}
    for pin in references.items:
        if pin.role == "artist_reference":
            blob = artist.get(version_key(pin.asset))
        else:
            assert pin.entry is not None and pin.approval is not None
            entry = entries.get(version_key(pin.entry))
            approval = approvals.get(version_key(pin.approval))
            variant = None if approval is None else variants.get(version_key(approval.variant))
            if (
                entry is None
                or entry.status != "approved"
                or entry.approval != pin.approval
                or approval is None
                or approval.decision != "approved"
                or variant is None
                or pin.asset not in variant.concept_assets
            ):
                raise StorageError("concept approval reference does not match its catalog")
            blob = generated.get(version_key(pin.asset))
        if blob is None or (blob.blob_id, blob.sha256) != (pin.blob_id, pin.sha256):
            raise StorageError("concept reference does not match its catalog")
        try:
            blobs.verify_catalog_blob(blob)
        except NemuError:
            raise StorageError("concept reference could not be verified") from None


@dataclass(frozen=True, slots=True)
class FixtureConceptMedia:
    # Composition injects the offline adapter explicitly.
    renderer: RenderBackend
    cache: ConceptMediaCache
    references: ConceptReferencePackageV1


class _AssetIdentity(FrozenDomainModel):
    brief: VersionRef
    key: UUID
    sheet: SheetKind
    input_sha256: Sha256


class _VariantIdentity(FrozenDomainModel):
    brief: VersionRef
    key: UUID
    round: int
    predecessor: VersionRef | None
    alternative_sha256: Sha256
    assets: tuple[VersionRef, ...]


@dataclass(frozen=True, slots=True)
class _StagedMedia:
    blob: CatalogBlobRef
    width: int
    height: int
    size_bytes: int
    request: ConceptGenerationRequestV1 | None = None

    @property
    def input_sha256(self) -> str:
        return (
            self.blob.sha256 if self.request is None else concept_digest(encode_json(self.request))
        )


def _fixture_request(
    brief: ConceptBrief,
    choice: PlannedAlternativeV1,
    sheet: SheetKind,
    references: ConceptReferencePackageV1,
) -> ConceptGenerationRequestV1:
    design = brief.design
    if design is None:
        raise StorageError("concept brief is not structured")
    guide = choice.style_guide
    guidance = [choice.label, choice.description]
    if choice.advice is not None:
        guidance.append(choice.advice)
    if guide is not None:
        guidance.extend((guide.ink[0], guide.contrast[0], guide.screentone[0], guide.mood[0]))
    width, height = CONCEPT_FIXTURE_DIMENSIONS
    request = ConceptGenerationRequestV1(
        brief=VersionRef(id=brief.id, version=brief.version),
        brief_sha256=concept_digest(encode_json(brief)),
        alternative_key=choice.key,
        track=design.track,
        sheet=sheet,
        guidance=tuple(guidance),
        references=references,
        width=width,
        height=height,
        seed=0,
        backend_recipe=CONCEPT_FIXTURE_RECIPE,
        backend_version=CONCEPT_FIXTURE_VERSION,
    )
    digest = concept_digest(canonical_json_bytes(request.model_dump(mode="json", exclude={"seed"})))
    return request.model_copy(update={"seed": int(digest[:8], 16)})


def _fixture_media(
    request: ConceptGenerationRequestV1,
    binding: FixtureConceptMedia,
    blobs: ConceptBlobStore,
) -> _StagedMedia:
    key = concept_digest(b"nemu-graph/concept-media/v1\n" + encode_json(request))
    blob = binding.cache.get(key)
    if blob is None:
        data = binding.renderer.render(
            RenderRequest(
                prompt=f"fixture concept: {request.sheet}",
                width=request.width,
                height=request.height,
                seed=request.seed,
                concept=request,
            )
        ).png
        try:
            if concept_png_dimensions(data) != (request.width, request.height):
                raise ValueError("fixture PNG dimensions")
        except ValueError:
            raise StorageError("fixture concept PNG is invalid") from None
        blob = blobs.stage_concept_blob(data, concept_digest(data))
        stored = binding.cache.put(key, blob)
        if stored != blob:
            raise StorageError("fixture media cache does not match the output")
        event = "concept_media_staged"
    else:
        data = blobs.read_concept_blob(blob)
        event = "concept_media_reused"
    media = _checked_media(data, blob, request.width, request.height)
    _LOGGER.debug(
        "concept fixture sheet verified", extra={"event": event, "blob_id": str(blob.blob_id)}
    )
    return _StagedMedia(blob, media.width, media.height, media.size_bytes, request)


def _checked_media(
    data: bytes,
    blob: CatalogBlobRef,
    width: int,
    height: int,
) -> _StagedMedia:
    try:
        if concept_png_dimensions(data) != (width, height) or concept_digest(data) != blob.sha256:
            raise ValueError("concept media identity is inconsistent")
    except ValueError:
        raise StorageError("concept sheet could not be verified") from None
    return _StagedMedia(blob, width, height, len(data))


def _artist_sheet(
    snapshot: ConceptSheetSnapshotV1,
    blobs: ConceptBlobStore,
) -> _StagedMedia:
    media = _checked_media(
        blobs.read_concept_blob(snapshot.blob), snapshot.blob, snapshot.width, snapshot.height
    )
    if media.size_bytes != snapshot.size_bytes:
        raise StorageError("artist sheet size does not match its snapshot")
    return media


def _asset(
    media: _StagedMedia,
    brief: VersionRef,
    key: UUID,
    kind: SheetKind,
) -> tuple[ConceptAsset, ConceptStagedSheetV1]:
    request = media.request
    digest = media.input_sha256
    identity = _AssetIdentity(brief=brief, key=key, sheet=kind, input_sha256=digest)
    provenance = None
    if request is not None:
        pins = request.references.items
        entries = {version_key(pin.entry): pin.entry for pin in pins if pin.entry is not None}
        provenance = GenerationProvenance(
            prompt=VisualPrompt(positive=f"fixture concept: {kind}"),
            renderer=request.backend_recipe,
            renderer_version=request.backend_version,
            width_px=request.width,
            height_px=request.height,
            seed=request.seed,
            parameters=request.options,
            references=tuple(pin.asset for pin in pins if pin.role == "artist_reference"),
            visual_bible=tuple(entries[key] for key in sorted(entries)),
        )
    asset = ConceptAsset(
        id=concept_id("concept-asset", identity),
        version=1,
        brief=brief,
        blob=media.blob,
        origin="artist" if request is None else "generated",
        source=(
            SourceProvenance(kind="authored")
            if request is None
            else SourceProvenance(kind="concept_generated", source_sha256=digest)
        ),
        generation=provenance,
    )
    details = ConceptStagedSheetV1(
        asset=VersionRef(id=asset.id, version=asset.version),
        kind=kind,
        width=media.width,
        height=media.height,
        size_bytes=media.size_bytes,
        request_sha256=None if request is None else digest,
        references=() if request is None else request.references.items,
    )
    return asset, details


def stage_candidates(
    planned: PlannedBriefV1,
    binding: ArtistMediaSnapshotV1 | FixtureConceptMedia,
    round: int,
    *,
    blobs: ConceptBlobStore,
    predecessor: VersionRef | None = None,
) -> CandidatePackageV1:
    design = planned.brief.design
    if design is None or not 0 <= round <= 2 or (predecessor is None) != (round == 0):
        raise StorageError("concept media review scope is invalid")
    if isinstance(binding, ArtistMediaSnapshotV1):
        if round >= len(binding.rounds):
            raise InvalidDataError("artist media round is not registered")
        choices = tuple(item.key for item in binding.rounds[round].alternatives)
        if choices != tuple(item.key for item in planned.alternatives):
            raise StorageError("planned artist keys do not match the media snapshot")
        snapshots = {
            (item.alternative_key, item.kind): item
            for item in binding.sheets
            if item.round == round
        }
    else:
        snapshots = {}
    assets = []
    metadata = []
    variants = []
    candidates = []
    brief_ref = VersionRef(id=planned.brief.id, version=planned.brief.version)
    for choice in planned.alternatives:
        sheets = []
        request_digests = []
        for kind in design.sheet_kinds:
            snapshot = snapshots.get((choice.key, kind))
            if isinstance(binding, FixtureConceptMedia):
                request = _fixture_request(planned.brief, choice, kind, binding.references)
                media = _fixture_media(request, binding, blobs)
                request_digests.append(media.input_sha256)
            elif snapshot is not None:
                media = _artist_sheet(snapshot, blobs)
            else:
                continue
            asset, details = _asset(media, brief_ref, choice.key, kind)
            assets.append(asset)
            metadata.append(details)
            sheets.append(DesignSheetV1(kind=kind, asset=details.asset))
        refs = tuple(sheet.asset for sheet in sheets)
        identity = _VariantIdentity(
            brief=brief_ref,
            key=choice.key,
            round=round,
            predecessor=predecessor,
            alternative_sha256=concept_digest(encode_json(choice)),
            assets=refs,
        )
        variant = DesignVariant(
            id=concept_id("concept-variant", identity),
            version=1,
            brief=brief_ref,
            label=choice.label,
            concept_assets=refs,
            sheets=tuple(sheets),
            style_guide=choice.style_guide,
            source=(
                SourceProvenance(
                    kind="concept_generated",
                    source_sha256=concept_digest(canonical_json_bytes(request_digests)),
                )
                if request_digests
                else SourceProvenance(kind="authored")
            ),
        )
        variants.append(variant)
        candidates.append(
            DesignCandidate(
                ref=VersionRef(id=concept_id("concept-candidate", identity), version=1),
                brief=brief_ref,
                variant=VersionRef(id=variant.id, version=variant.version),
                revises_candidate=predecessor,
                round=round,
                alternative_key=choice.key,
            )
        )
    return CandidatePackageV1(
        round=round,
        brief=planned.brief,
        candidates=tuple(sorted(candidates, key=lambda item: version_key(item.ref))),
        variants=tuple(sorted(variants, key=lambda item: (item.id, item.version))),
        assets=tuple(sorted(assets, key=lambda item: (item.id, item.version))),
        alternatives=tuple(sorted(planned.alternatives, key=lambda item: item.key)),
        media=tuple(sorted(metadata, key=lambda item: version_key(item.asset))),
    )
