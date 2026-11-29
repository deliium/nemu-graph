"""Asset-manifest reference, provenance, and artifact safety tests."""

from __future__ import annotations

import math
import shutil
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError
from support import (
    APPEARANCE_ID,
    BEAT_ID,
    BRIEF_ID,
    CHARACTER_ID,
    CONCEPT_ID,
    LOCATION_ID,
    PAGE_1,
    PAGE_2,
    PAGE_ARTIFACT_ID,
    PANEL_LEFT,
    REFERENCE_ID,
    RENDER_ID,
    SCENE_ID,
    asset_manifest,
    catalog_blob,
    chapter,
    concept_asset,
    descriptor,
    generation,
    page,
    page_artifact,
    panel,
    project,
    render_artifact,
    sha256,
    source,
    two_page_project,
    visual_bible_catalog,
)

from nemu_graph.domain.assets import (
    CatalogBlobRef,
    ConceptAsset,
    GenerationProvenance,
    PageArtifact,
    RenderArtifact,
    validate_asset_links,
)
from nemu_graph.domain.project import CharacterPlacement, NarrativeBeat, Scene, SpatialState
from nemu_graph.domain.project_codec import validated_for_write
from nemu_graph.domain.revisions import ArtifactRef
from nemu_graph.domain.values import SourceProvenance, VersionRef
from nemu_graph.domain.visual_bible import (
    AppearanceVariant,
    Character,
    SourceRecord,
)
from nemu_graph.errors import InvalidDataError
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.workspace import Workspace

OTHER_CHARACTER = UUID("80000000-0000-4000-8000-000000000099")


def _workspace(tmp_path: Path) -> Workspace:
    workspace = Workspace(tmp_path / "project")
    workspace.initialize(descriptor())
    return workspace


def test_complete_manifest_links_resolve() -> None:
    project = two_page_project()
    manifest = asset_manifest(project)

    validate_asset_links(project, manifest, check_new_targets=True)


def test_unsafe_blob_paths_are_rejected() -> None:
    for path in [
        "../blob.png",
        "/tmp/blob.png",
        "renders/blob.png",
        f".nemu/assets/{REFERENCE_ID}.gif",
        f".nemu/assets/{CONCEPT_ID}.png",
    ]:
        with pytest.raises(ValidationError):
            CatalogBlobRef(blob_id=REFERENCE_ID, path=path, sha256="a" * 64)


def test_duplicate_versions_and_rebound_physical_ids_are_rejected() -> None:
    project = two_page_project()
    with pytest.raises(ValidationError):
        asset_manifest(project, renders=(render_artifact(), render_artifact()))

    rebound = render_artifact().model_copy(
        update={
            "artifact": ArtifactRef(
                artifact_id=RENDER_ID,
                kind="render",
                path=f"renders/{RENDER_ID}.png",
                sha256="b" * 64,
            )
        }
    )
    with pytest.raises(ValidationError):
        asset_manifest(project, renders=(render_artifact(), rebound))


def test_dangling_input_render_is_rejected() -> None:
    project = two_page_project()
    dangling = page_artifact().model_copy(
        update={"input_renders": (VersionRef(id=UUID(int=0), version=1),)}
    )
    manifest = asset_manifest(project, pages=(dangling,))

    with pytest.raises(ValueError):
        validate_asset_links(project, manifest)


def test_dangling_concept_asset_pin_is_rejected() -> None:
    project = two_page_project()
    manifest = asset_manifest(project, concepts=())

    with pytest.raises(ValueError):
        validate_asset_links(project, manifest)


def test_appearance_must_belong_to_the_placed_character() -> None:
    other = Character(
        id=OTHER_CHARACTER,
        version=1,
        source=source(),
        name="Other",
        description="Someone else.",
    )
    catalog = visual_bible_catalog()
    appearance = AppearanceVariant(
        id=APPEARANCE_ID,
        version=1,
        source=source(),
        character=VersionRef(id=OTHER_CHARACTER, version=1),
        label="Other uniform",
        description="Wrong character.",
    )
    catalog = catalog.model_copy(
        update={"characters": (*catalog.characters, other), "appearances": (appearance,)}
    )
    beat = NarrativeBeat(
        id=BEAT_ID,
        source=source(),
        intent="Staging",
        spatial_state=SpatialState(
            location_id=LOCATION_ID,
            placements=(
                CharacterPlacement(
                    character_id=CHARACTER_ID,
                    appearance_variant_id=APPEARANCE_ID,
                    position="left",
                ),
            ),
        ),
    )
    scene = Scene(id=SCENE_ID, source=source(), intent="Scene", beats=(beat,))
    built = project(chapter(page(panel(beat_id=BEAT_ID)), scenes=(scene,)))
    manifest = asset_manifest(built, visual_bible=catalog)

    with pytest.raises(ValueError):
        validate_asset_links(built, manifest)


def test_concept_asset_brief_pin_must_match_variant() -> None:
    project = two_page_project()
    wrong = concept_asset().model_copy(update={"brief": VersionRef(id=BRIEF_ID, version=2)})
    manifest = asset_manifest(project, concepts=(wrong,))

    with pytest.raises(ValueError):
        validate_asset_links(project, manifest)


def test_unreferenced_concept_asset_brief_must_resolve() -> None:
    project = two_page_project()
    extra_id = UUID("a0000000-0000-4000-8000-000000000077")
    extra = concept_asset().model_copy(
        update={
            "id": extra_id,
            "brief": VersionRef(id=BRIEF_ID, version=2),
        }
    )
    manifest = asset_manifest(project, concepts=(concept_asset(), extra))

    with pytest.raises(ValueError):
        validate_asset_links(project, manifest)


def test_concept_origin_and_generation_must_agree() -> None:
    with pytest.raises(ValidationError):
        ConceptAsset(
            id=CONCEPT_ID,
            version=1,
            source=source(),
            blob=catalog_blob(),
            brief=VersionRef(id=BRIEF_ID, version=1),
            origin="generated",
            generation=None,
        )
    with pytest.raises(ValidationError):
        ConceptAsset(
            id=CONCEPT_ID,
            version=1,
            source=source(),
            blob=catalog_blob(),
            brief=VersionRef(id=BRIEF_ID, version=1),
            origin="artist",
            generation=generation(),
        )


def test_wrong_artifact_kinds_are_rejected() -> None:
    with pytest.raises(ValidationError):
        RenderArtifact(
            id=RENDER_ID,
            version=1,
            source=source(),
            panel_id=PANEL_LEFT,
            artifact=ArtifactRef(
                artifact_id=RENDER_ID,
                kind="layered",
                path=f"pages/layered/{RENDER_ID}.ora",
                sha256="a" * 64,
            ),
            generation=generation(),
        )
    with pytest.raises(ValidationError):
        PageArtifact(
            id=PAGE_ARTIFACT_ID,
            version=1,
            source=source(),
            page_id=PAGE_1,
            artifact=ArtifactRef(
                artifact_id=PAGE_ARTIFACT_ID,
                kind="render",
                path=f"renders/{PAGE_ARTIFACT_ID}.png",
                sha256="a" * 64,
            ),
            composer="x",
            composer_version="1",
        )


def test_input_render_must_belong_to_the_page() -> None:
    project = two_page_project()
    manifest = asset_manifest(project, pages=(page_artifact(PAGE_2),))

    with pytest.raises(ValueError):
        validate_asset_links(project, manifest, check_new_targets=True)


def test_inherited_targets_need_not_be_in_the_new_creative_graph() -> None:
    project = two_page_project()
    parent = asset_manifest(project)
    child = asset_manifest(
        project.model_copy(update={"chapters": ()}),
        renders=parent.renders,
        pages=parent.pages,
        references=parent.references,
        concepts=parent.concepts,
        visual_bible=parent.visual_bible,
    )

    validate_asset_links(
        project.model_copy(update={"chapters": ()}),
        child,
        parent_assets=parent,
        check_new_targets=True,
    )


def test_non_finite_and_coerced_parameters_are_rejected() -> None:
    with pytest.raises(ValidationError):
        GenerationProvenance(
            prompt=generation().prompt,
            renderer="r",
            renderer_version="1",
            width_px=1,
            height_px=1,
            parameters={"bad": math.inf},
        )
    with pytest.raises(ValidationError):
        GenerationProvenance(
            prompt=generation().prompt,
            renderer="r",
            renderer_version="1",
            width_px="1",  # type: ignore[arg-type]
            height_px=1,
        )

    manifest = asset_manifest(two_page_project())
    manifest.concepts[0].generation.parameters["bad"] = math.inf  # type: ignore[union-attr]
    with pytest.raises(ValueError):
        validated_for_write(manifest)


def test_authored_provenance_must_resolve_to_a_source_record() -> None:
    project = two_page_project()
    raw = b"# Aoi\n"
    provenance = SourceProvenance(
        kind="authored",
        source_id=CHARACTER_ID,
        source_sha256=sha256(raw),
        anchor="/",
    )
    character = Character(
        id=CHARACTER_ID,
        version=1,
        source=provenance,
        name="Aoi",
        description="Rain-soaked.",
    )
    catalog = visual_bible_catalog().model_copy(update={"characters": (character,)})
    without_source = asset_manifest(project, visual_bible=catalog)
    with pytest.raises(ValueError):
        validate_asset_links(project, without_source)

    source_record = SourceRecord(
        source_id=CHARACTER_ID,
        sha256=sha256(raw),
        path="visual-bible/character.md",
        kind="character",
    )
    with_source = asset_manifest(project, sources=(source_record,), visual_bible=catalog)
    validate_asset_links(project, with_source)


def test_catalog_and_generated_blob_reads_are_digest_checked(tmp_path: Path) -> None:
    store = FilesystemArtifactStore(_workspace(tmp_path))
    blob = store.put_catalog_blob(b"reference-bytes", ".png")
    artifact = store.put("render", ".png", b"render-bytes")

    assert store.read_catalog_blob(blob) == b"reference-bytes"
    assert store.read(artifact) == b"render-bytes"
    store.verify_catalog_blob(blob)
    store.verify(artifact)

    with pytest.raises(InvalidDataError):
        store.read_catalog_blob(blob.model_copy(update={"sha256": "b" * 64}))
    with pytest.raises(InvalidDataError):
        store.verify_catalog_blob(blob.model_copy(update={"sha256": "b" * 64}))
    with pytest.raises(InvalidDataError):
        store.verify(artifact.model_copy(update={"sha256": "b" * 64}))


def test_static_symlink_and_krita_paths_are_rejected(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    store = FilesystemArtifactStore(workspace)
    outside = tmp_path / "outside"
    outside.mkdir()
    assets = workspace.root / ".nemu" / "assets"
    assets.mkdir()
    shutil.rmtree(assets)
    assets.symlink_to(outside, target_is_directory=True)

    with pytest.raises(InvalidDataError):
        store.put_catalog_blob(b"data", ".png")

    bad = ArtifactRef(
        artifact_id=RENDER_ID,
        kind="render",
        path=f"krita/{RENDER_ID}.png",
        sha256="a" * 64,
    )
    with pytest.raises(InvalidDataError):
        store.read(bad)
    assert list(outside.iterdir()) == []


def test_manifest_identity_must_match_project() -> None:
    project = two_page_project()
    manifest = asset_manifest(project).model_copy(
        update={"project_id": UUID("99999999-9999-4999-8999-999999999999")}
    )

    with pytest.raises(ValueError):
        validate_asset_links(project, manifest)
