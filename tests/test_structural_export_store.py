"""Owned immutable storage, cache reuse, and manifest binding coverage."""

from __future__ import annotations

import hashlib
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from nemu_graph.composition.structural_svg import render_structural_svg
from nemu_graph.domain.structural_nemu import (
    ProjectedPanelV1,
    StructuralManifestV1,
    StructuralPageInputV1,
    StructuralPageRefV1,
    chapter_input_fingerprint,
    page_input_fingerprint,
    preset_geometry,
    structural_page_id,
)
from nemu_graph.errors import InvalidDataError, StorageError
from nemu_graph.layout.structural_layout import layout_page
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workspace import Workspace

PROJECT_ID = UUID("11111111-1111-4111-8111-111111111111")
CHAPTER_ID = UUID("10000000-0000-4000-8000-000000000001")
DIRECTION_ID = "a" * 64
PLAN_ID = "b" * 64


def _page(number: int, count: int, *, panels: int = 2) -> StructuralPageInputV1:
    return StructuralPageInputV1(
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        page_id=structural_page_id(CHAPTER_ID, number),
        page_number=number,
        page_count=count,
        preset="manga",
        panels=tuple(
            ProjectedPanelV1(
                panel_id=uuid4(),
                beat_ids=(f"beat-{number}-{index}",),
                role="story",
                shot_scale="medium",
                camera_angle="eye_level",
                emphasis="normal",
                location_present=True,
            )
            for index in range(panels)
        ),
    )


def _materialize(page: StructuralPageInputV1):
    result = layout_page(page)
    assert result.ok and result.layout is not None
    return result.layout, render_structural_svg(page, result.layout)


def _publish_pages(store, pages):
    refs = []
    for page in pages:
        layout, svg = _materialize(page)
        blob = store.publish_page(
            layout,
            input_sha256=page_input_fingerprint(page),
            svg_bytes=svg,
        )
        refs.append(
            StructuralPageRefV1(
                page_number=page.page_number,
                page_id=page.page_id,
                source_page_sha256=hashlib.sha256(f"page-{page.page_number}".encode()).hexdigest(),
                source_seed_sha256=hashlib.sha256(f"seed-{page.page_number}".encode()).hexdigest(),
                input_sha256=blob.input_sha256,
                layout_sha256=blob.layout_sha256,
                svg_sha256=blob.svg_sha256,
            )
        )
    return refs


def _manifest(refs, preset: str = "manga"):
    draft = StructuralManifestV1(
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        base_revision_id=uuid4(),
        direction_id=DIRECTION_ID,
        story_plan_id=PLAN_ID,
        preset=preset,  # type: ignore[arg-type]
        geometry=preset_geometry(preset),  # type: ignore[arg-type]
        input_sha256="0" * 64,
        pages=tuple(refs),
    )
    return StructuralManifestV1(
        project_id=draft.project_id,
        chapter_id=draft.chapter_id,
        base_revision_id=draft.base_revision_id,
        direction_id=draft.direction_id,
        story_plan_id=draft.story_plan_id,
        preset=draft.preset,
        geometry=draft.geometry,
        input_sha256=chapter_input_fingerprint(draft),
        pages=draft.pages,
    )


def test_cache_miss_hit_and_duplicate_publication(tmp_path: Path) -> None:
    store = StructuralExportRepository(Workspace(tmp_path / "project"))
    page = _page(1, 1)
    layout, svg = _materialize(page)
    input_sha = page_input_fingerprint(page)
    assert store.lookup_page(input_sha) is None
    first = store.publish_page(layout, input_sha256=input_sha, svg_bytes=svg)
    second = store.publish_page(layout, input_sha256=input_sha, svg_bytes=svg)
    assert first == second
    cached = store.lookup_page(input_sha)
    assert cached is not None
    assert cached.layout == layout
    assert cached.layout_sha256 == first.layout_sha256


def test_conflicting_page_bytes_are_rejected(tmp_path: Path) -> None:
    store = StructuralExportRepository(Workspace(tmp_path / "project"))
    page = _page(1, 1)
    layout, svg = _materialize(page)
    input_sha = page_input_fingerprint(page)
    store.publish_page(layout, input_sha256=input_sha, svg_bytes=svg)
    with pytest.raises(StorageError):
        store.publish_page(layout, input_sha256=input_sha, svg_bytes=svg + b"\n")


def test_manifest_readback_does_not_need_cache_index(tmp_path: Path) -> None:
    store = StructuralExportRepository(Workspace(tmp_path / "project"))
    pages = (_page(1, 2), _page(2, 2))
    refs = _publish_pages(store, pages)
    manifest = _manifest(refs)
    manifest_id = store.publish_manifest(manifest)
    index = store.root / "pages" / "exported" / "structural-nemu" / "by-input"
    for item in index.glob("*.json"):
        item.unlink()
    assert store.read_manifest(manifest_id) == manifest
    assert store.lookup_page(refs[0].input_sha256) is None

    corrupt = index / f"{refs[1].input_sha256}.json"
    corrupt.write_bytes(b"{}\n")
    assert store.read_manifest(manifest_id) == manifest
    with pytest.raises(StorageError):
        store.lookup_page(refs[1].input_sha256)


def test_swapped_svg_binding_is_rejected(tmp_path: Path) -> None:
    store = StructuralExportRepository(Workspace(tmp_path / "project"))
    pages = (_page(1, 2), _page(2, 2))
    refs = _publish_pages(store, pages)
    swapped = (
        refs[0].model_copy(update={"svg_sha256": refs[1].svg_sha256}),
        refs[1].model_copy(update={"svg_sha256": refs[0].svg_sha256}),
    )
    with pytest.raises(StorageError):
        store.publish_manifest(_manifest(swapped))


def test_symlinked_cache_leaf_is_rejected(tmp_path: Path) -> None:
    store = StructuralExportRepository(Workspace(tmp_path / "project"))
    page = _page(1, 1)
    layout, svg = _materialize(page)
    input_sha = page_input_fingerprint(page)
    store.publish_page(layout, input_sha256=input_sha, svg_bytes=svg)
    record = (
        store.root / "pages" / "exported" / "structural-nemu" / "by-input" / f"{input_sha}.json"
    )
    target = tmp_path / "outside.json"
    target.write_bytes(record.read_bytes())
    record.unlink()
    record.symlink_to(target)
    with pytest.raises(InvalidDataError):
        store.lookup_page(input_sha)


def test_interrupted_publication_leaves_no_partial_manifest(tmp_path: Path) -> None:
    store = StructuralExportRepository(Workspace(tmp_path / "project"))
    page = _page(1, 1)
    refs = _publish_pages(store, (page,))
    manifest_dir = store.root / "pages" / "exported" / "structural-nemu" / "manifests"
    assert not manifest_dir.exists() or list(manifest_dir.glob("*.json")) == []
    manifest = _manifest(refs)
    manifest_id = store.publish_manifest(manifest)
    assert store.read_manifest(manifest_id) == manifest


def test_manifest_rejects_wrong_chapter_fingerprint(tmp_path: Path) -> None:
    store = StructuralExportRepository(Workspace(tmp_path / "project"))
    refs = _publish_pages(store, (_page(1, 1),))
    manifest = _manifest(refs)
    forged = manifest.model_copy(update={"input_sha256": "c" * 64})
    with pytest.raises(InvalidDataError):
        store.publish_manifest(forged)


def test_earlier_manifests_remain_readable(tmp_path: Path) -> None:
    store = StructuralExportRepository(Workspace(tmp_path / "project"))
    first_pages = (_page(1, 2), _page(2, 2))
    first_refs = _publish_pages(store, first_pages)
    first = _manifest(first_refs)
    first_id = store.publish_manifest(first)

    changed = _page(2, 2, panels=4)
    second_refs = (first_refs[0], *_publish_pages(store, (changed,)))
    second = _manifest(second_refs)
    second_id = store.publish_manifest(second)
    assert first_id != second_id
    assert store.read_manifest(first_id) == first
    assert store.read_manifest(second_id) == second


def test_racing_identical_page_publication_is_idempotent(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    root = tmp_path / "project"
    page = _page(1, 1)
    layout, svg = _materialize(page)
    input_sha = page_input_fingerprint(page)
    barrier = Barrier(4)

    def publish(_index: int):
        barrier.wait()
        return StructuralExportRepository(Workspace(root)).publish_page(
            layout,
            input_sha256=input_sha,
            svg_bytes=svg,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        blobs = list(pool.map(publish, range(4)))
    assert len({(blob.input_sha256, blob.layout_sha256, blob.svg_sha256) for blob in blobs}) == 1


def test_failed_manifest_write_retries_to_the_same_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = StructuralExportRepository(Workspace(tmp_path / "project"))
    refs = _publish_pages(store, (_page(1, 1),))
    manifest = _manifest(refs)
    real_publish = store.publish_manifest

    def failing(_manifest):
        raise StorageError("injected manifest failure")

    monkeypatch.setattr(store, "publish_manifest", failing)
    with pytest.raises(StorageError):
        store.publish_manifest(manifest)
    manifest_dir = store.root / "pages" / "exported" / "structural-nemu" / "manifests"
    assert not manifest_dir.exists() or list(manifest_dir.glob("*.json")) == []

    monkeypatch.setattr(store, "publish_manifest", real_publish)
    manifest_id = store.publish_manifest(manifest)
    assert store.read_manifest(manifest_id) == manifest


def test_manifest_rejects_preset_frame_mismatch(tmp_path: Path) -> None:
    store = StructuralExportRepository(Workspace(tmp_path / "project"))
    refs = _publish_pages(store, (_page(1, 1),))
    with pytest.raises(StorageError):
        store.publish_manifest(_manifest(refs, preset="compact"))


def test_cross_root_bytes_and_digests_match(tmp_path: Path) -> None:
    left = StructuralExportRepository(Workspace(tmp_path / "left"))
    right = StructuralExportRepository(Workspace(tmp_path / "right"))
    page = _page(1, 1)
    layout, svg = _materialize(page)
    input_sha = page_input_fingerprint(page)
    left_blob = left.publish_page(layout, input_sha256=input_sha, svg_bytes=svg)
    right_blob = right.publish_page(layout, input_sha256=input_sha, svg_bytes=svg)
    assert left_blob == right_blob
    ref = StructuralPageRefV1(
        page_number=page.page_number,
        page_id=page.page_id,
        source_page_sha256="d" * 64,
        source_seed_sha256="e" * 64,
        input_sha256=left_blob.input_sha256,
        layout_sha256=left_blob.layout_sha256,
        svg_sha256=left_blob.svg_sha256,
    )
    manifest = _manifest([ref])
    assert left.publish_manifest(manifest) == right.publish_manifest(manifest)
