"""Offline renderer, immutable artist snapshots, and exact sheet identities."""

from __future__ import annotations

from uuid import uuid4

import pytest
from support import CHARACTER_ID, fixture_workspace

from nemu_graph.domain.concept_png import MAX_CONCEPT_PNG_BYTES, concept_png_dimensions
from nemu_graph.domain.concepts import (
    ArtistAlternativeInputV1,
    ArtistMediaManifestV1,
    ArtistRoundInputV1,
    ArtistSheetInputV1,
    ConceptReferenceV1,
    PlannedAlternativeV1,
    PlannedBriefV1,
    concept_digest,
    encode_concept,
)
from nemu_graph.domain.values import SourceProvenance, VersionRef
from nemu_graph.domain.visual_bible import (
    TRACK_SHEETS,
    BriefDesignV1,
    ConceptBrief,
    StyleGuide,
    SubjectRef,
)
from nemu_graph.errors import InvalidDataError, StorageError
from nemu_graph.generation.models import (
    CONCEPT_FIXTURE_DIMENSIONS,
    ConceptReferencePackageV1,
    RenderRequest,
)
from nemu_graph.integrations.fixtures import FixtureConceptRenderBackend
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.services.concept_media import (
    FixtureConceptMedia,
    snapshot_artist_media,
    stage_candidates,
)


class _Cache:
    def __init__(self) -> None:
        self.items = {}
        self.interrupt_next_write = False

    def get(self, key):
        return self.items.get(key)

    def put(self, key, ref):
        if self.interrupt_next_write:
            self.interrupt_next_write = False
            raise StorageError("fixture cache failure")
        return self.items.setdefault(key, ref)


class _RecordingRenderer(FixtureConceptRenderBackend):
    def __init__(self) -> None:
        self.requests = []

    def render(self, request):
        self.requests.append(request)
        return super().render(request)


def _planned(track="character"):
    subject = (
        None
        if track == "style"
        else SubjectRef(kind=track, ref=VersionRef(id=CHARACTER_ID, version=1))
    )
    style = StyleGuide(ink=("Thin",), screentone=("Coarse",), contrast=("High",), mood=("Quiet",))
    brief = ConceptBrief(
        id=uuid4(),
        version=1,
        source=SourceProvenance(kind="concept_planned", source_sha256="1" * 64),
        kind="style" if subject is None else "concept",
        subject=subject,
        design=BriefDesignV1(track=track, sheet_kinds=TRACK_SHEETS[track], planner_digest="2" * 64),
        title="Concept study",
        description="Choose a silhouette",
    )
    return PlannedBriefV1(
        brief=brief,
        alternatives=tuple(
            PlannedAlternativeV1(
                key=key,
                label=f"Study {index}",
                description="Silhouette",
                style_guide=style if track == "style" else None,
            )
            for index, key in enumerate(sorted((uuid4(), uuid4())))
        ),
    )


@pytest.mark.parametrize("track", TRACK_SHEETS)
def test_every_track_stages_distinct_sheets_with_exact_dimensions(track, tmp_path) -> None:
    blobs = FilesystemArtifactStore(fixture_workspace(tmp_path))
    planned = _planned(track)
    renderer = _RecordingRenderer()
    cache = _Cache()
    binding = FixtureConceptMedia(renderer, cache, ConceptReferencePackageV1())

    first = stage_candidates(planned, binding, 0, blobs=blobs)
    assert len(first.review_set()) == 2
    assert len({item.blob.sha256 for item in first.assets}) == 2 * len(TRACK_SHEETS[track])
    assert {sheet.kind for variant in first.variants for sheet in variant.sheets} == set(
        TRACK_SHEETS[track]
    )
    assert all(
        concept_png_dimensions(blobs.read_concept_blob(item.blob)) == CONCEPT_FIXTURE_DIMENSIONS
        for item in first.assets
    )
    assert stage_candidates(planned, binding, 0, blobs=blobs) == first
    assert len(renderer.requests) == len(first.assets)
    assert RenderRequest("ordinary panel", 1, 1, 0).concept is None


def test_fixture_retries_cache_failure_and_verifies_cached_bytes(tmp_path) -> None:
    workspace = fixture_workspace(tmp_path)
    blobs = FilesystemArtifactStore(workspace)
    planned = _planned("location")
    renderer = _RecordingRenderer()
    cache = _Cache()
    cache.interrupt_next_write = True
    binding = FixtureConceptMedia(renderer, cache, ConceptReferencePackageV1())
    with pytest.raises(StorageError, match="fixture cache failure"):
        stage_candidates(planned, binding, 0, blobs=blobs)
    published = stage_candidates(planned, binding, 0, blobs=blobs)
    assert renderer.requests[0] == renderer.requests[1]
    (workspace.root / published.assets[0].blob.path).write_bytes(b"corrupt")
    with pytest.raises(StorageError, match="verified"):
        stage_candidates(planned, binding, 0, blobs=blobs)


def test_reference_pins_change_fixture_request_and_seed(tmp_path) -> None:
    blobs = FilesystemArtifactStore(fixture_workspace(tmp_path))
    planned = _planned("location")
    cache = _Cache()
    renderer = _RecordingRenderer()
    baseline = stage_candidates(
        planned, FixtureConceptMedia(renderer, cache, ConceptReferencePackageV1()), 0, blobs=blobs
    )
    pin = ConceptReferenceV1(
        role="artist_reference",
        asset=VersionRef(id=uuid4(), version=1),
        blob_id=uuid4(),
        sha256="3" * 64,
    )
    pinned = stage_candidates(
        planned,
        FixtureConceptMedia(renderer, cache, ConceptReferencePackageV1(items=(pin,))),
        0,
        blobs=blobs,
    )
    assert {item.request_sha256 for item in baseline.media}.isdisjoint(
        {item.request_sha256 for item in pinned.media}
    )
    assert renderer.requests[0].seed != renderer.requests[2].seed
    assert all(item.references == (pin,) for item in pinned.media)


def test_artist_import_snapshots_by_key_leaves_drafts_inspectable(tmp_path) -> None:
    workspace = fixture_workspace(tmp_path)
    blobs = FilesystemArtifactStore(workspace)
    planned = _planned("location")
    produced = stage_candidates(
        planned,
        FixtureConceptMedia(FixtureConceptRenderBackend(), _Cache(), ConceptReferencePackageV1()),
        0,
        blobs=blobs,
    )
    original = blobs.read_concept_blob(produced.assets[0].blob)
    path = workspace.root / "visual-bible" / "sheet.png"
    path.write_bytes(original)
    first, second = planned.alternatives
    manifest = ArtistMediaManifestV1(
        rounds=(
            ArtistRoundInputV1(
                round=0,
                alternatives=(
                    ArtistAlternativeInputV1(
                        key=second.key, label=second.label, description=second.description
                    ),
                    ArtistAlternativeInputV1(
                        key=first.key,
                        label=first.label,
                        description=first.description,
                        sheets=(
                            ArtistSheetInputV1(
                                kind="environment",
                                path="visual-bible/sheet.png",
                                sha256=concept_digest(original),
                            ),
                        ),
                    ),
                ),
            ),
        )
    )
    snapshot = snapshot_artist_media(
        encode_concept(manifest),
        ("environment",),
        read_sheet=blobs.read_artist_concept_sheet,
        blobs=blobs,
    )
    assert path.read_bytes() == original
    path.write_bytes(b"artist changed original")
    package = stage_candidates(planned, snapshot, 0, blobs=blobs)
    assert len(package.candidates) == 2
    assert tuple(item.alternative_key for item in package.review_set()) == (first.key,)
    assert blobs.read_concept_blob(package.assets[0].blob) == original
    assert package.assets[0].origin == "artist"
    assert path.read_bytes() == b"artist changed original"
    with pytest.raises(InvalidDataError, match="PNG is invalid"):
        snapshot_artist_media(
            encode_concept(manifest),
            ("environment",),
            read_sheet=blobs.read_artist_concept_sheet,
            blobs=blobs,
        )


def test_artist_sheet_paths_must_be_owned_regular_and_bounded(tmp_path) -> None:
    workspace = fixture_workspace(tmp_path)
    blobs = FilesystemArtifactStore(workspace)
    with pytest.raises(InvalidDataError):
        blobs.read_artist_concept_sheet("../escape.png")
    path = workspace.root / "visual-bible" / "sheet.png"
    path.symlink_to(workspace.root / "project.json")
    with pytest.raises(InvalidDataError):
        blobs.read_artist_concept_sheet("visual-bible/sheet.png")
    path.unlink()
    path.mkdir()
    with pytest.raises(InvalidDataError, match="regular"):
        blobs.read_artist_concept_sheet("visual-bible/sheet.png")
    path.rmdir()
    with path.open("wb") as stream:
        stream.truncate(MAX_CONCEPT_PNG_BYTES + 1)
    with pytest.raises(InvalidDataError, match="size"):
        blobs.read_artist_concept_sheet("visual-bible/sheet.png")
