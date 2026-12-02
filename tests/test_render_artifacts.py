"""Immutable, sanitized render media and manifest publication."""

from __future__ import annotations

import hashlib
import struct
import zlib
from pathlib import Path
from uuid import UUID

import pytest
import support

from nemu_graph.domain.render_drafts import (
    ArtFrameV1,
    RenderParametersV1,
    RenderProvenanceV1,
    canonical_bytes,
    value_digest,
)
from nemu_graph.errors import InvalidDataError, PageExportLimitError, StorageError
from nemu_graph.repositories.render_artifacts import (
    FilesystemRenderArtifactStore,
    sanitize_png,
)
from nemu_graph.repositories.render_jobs import SQLiteRenderJobStore


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def _with_text(png: bytes, key: str, value: str) -> bytes:
    end = png.rindex(b"IEND") - 4
    return png[:end] + _png_chunk(b"tEXt", f"{key}\x00{value}".encode()) + png[end:]


def _with_chunk(png: bytes, kind: bytes, data: bytes) -> bytes:
    end = png.rindex(b"IEND") - 4
    return png[:end] + _png_chunk(kind, data) + png[end:]


def _provenance() -> RenderProvenanceV1:
    return RenderProvenanceV1(
        target_kind="panel",
        project_id=support.PROJECT_ID,
        chapter_id=support.CHAPTER_ID,
        direction_id="a" * 64,
        page_sha256="b" * 64,
        seed_sha256="c" * 64,
        continuity_id="d" * 64,
        structural_manifest_id="e" * 64,
        layout_sha256="f" * 64,
        panel_art_frame=ArtFrameV1(x=0, y=0, width=64, height=64),
        source_sha256="1" * 64,
        prompt_sha256="2" * 64,
        logical_target=f"panel:{'a' * 64}:1:{support.PANEL_LEFT}",
    )


def _parameters() -> RenderParametersV1:
    return RenderParametersV1(
        recipe_id="baseline-v1",
        recipe_version=1,
        model="model.safetensors",
        model_version="operator-1",
        seed=11,
        width=64,
        height=64,
    )


def _claimable(tmp_path: Path, draft_id: UUID, parent: UUID | None = None):
    workspace, _revision = support.publish_example_project(tmp_path)
    store = SQLiteRenderJobStore(workspace)
    provenance = _provenance()
    job, _ = store.reserve(
        draft_id=draft_id,
        prompt_id=UUID(f"00000000-0000-4000-8000-{draft_id.int % 10**12:012d}"),
        parent_draft_id=parent,
        selector_fingerprint="3" * 64,
        request_fingerprint="4" * 64,
        provenance=provenance,
        parameters=_parameters(),
        references=(),
        endpoint_digest="5" * 64,
    )
    job = store.claim_dispatch(draft_id, expected_revision=job.revision, workflow_sha256="6" * 64)
    return workspace, store, job


def _output_ready(tmp_path: Path, draft_id: UUID):
    workspace, store, job = _claimable(tmp_path, draft_id)
    job = store.record_observation(draft_id, expected_revision=job.revision, state="output_ready")
    return workspace, store, job


def test_staging_strips_backend_metadata_and_is_content_addressed(tmp_path: Path) -> None:
    draft_id = UUID("aaaaaaaa-0000-4000-8000-000000000001")
    workspace, _store, job = _output_ready(tmp_path, draft_id)
    artifacts = FilesystemRenderArtifactStore(workspace)
    noisy = _with_text(support.make_png(64, 64), "prompt", "source dialogue ザアア")
    manifest = artifacts.stage_candidate(job, noisy)
    assert (
        b"source dialogue"
        not in (
            workspace.root / ".nemu/renders/live/objects" / f"{manifest.png_sha256}.png"
        ).read_bytes()
    )
    assert manifest.response_sha256 != manifest.png_sha256
    assert manifest.media_id == manifest.png_sha256
    verified = artifacts.verify_candidate(job)
    assert verified == manifest


def test_same_bytes_are_shared_but_drafts_stay_distinct(tmp_path: Path) -> None:
    png = support.make_png(64, 64)
    first = UUID("aaaaaaaa-0000-4000-8000-000000000010")
    workspace, store, job = _output_ready(tmp_path, first)
    artifacts = FilesystemRenderArtifactStore(workspace)
    one = artifacts.stage_candidate(job, png)

    second = UUID("aaaaaaaa-0000-4000-8000-000000000011")
    job2, _ = store.reserve(
        draft_id=second,
        prompt_id=UUID("00000000-0000-4000-8000-000000000011"),
        parent_draft_id=None,
        selector_fingerprint="7" * 64,
        request_fingerprint="8" * 64,
        provenance=_provenance(),
        parameters=_parameters(),
        references=(),
        endpoint_digest="5" * 64,
    )
    job2 = store.claim_dispatch(second, expected_revision=job2.revision, workflow_sha256="6" * 64)
    job2 = store.record_observation(second, expected_revision=job2.revision, state="output_ready")
    two = artifacts.stage_candidate(job2, png)
    assert one.png_sha256 == two.png_sha256
    assert one.draft_id != two.draft_id


def test_dimension_mismatch_and_animation_are_rejected(tmp_path: Path) -> None:
    draft_id = UUID("aaaaaaaa-0000-4000-8000-000000000002")
    _workspace, _store, job = _output_ready(tmp_path, draft_id)
    with pytest.raises(InvalidDataError):
        sanitize_png(support.make_png(32, 64), width=64, height=64)
    animated = _with_chunk(support.make_png(64, 64), b"acTL", b"\x00" * 8)
    with pytest.raises(InvalidDataError):
        sanitize_png(animated, width=64, height=64)
    truncated = support.make_png(64, 64)[:-5]
    with pytest.raises(InvalidDataError):
        sanitize_png(truncated, width=64, height=64)
    oversize = b"\x89PNG\r\n\x1a\n" + b"x" * (33 * 1024 * 1024)
    with pytest.raises(InvalidDataError):
        sanitize_png(oversize, width=64, height=64)


def test_corrupt_pixel_data_is_rejected(tmp_path: Path) -> None:
    ihdr = struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0)
    corrupt = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(b"\x00"))
        + _png_chunk(b"IEND", b"")
    )
    with pytest.raises(InvalidDataError):
        sanitize_png(corrupt, width=64, height=64)


def test_manifest_workflow_tampering_is_detected(tmp_path: Path) -> None:
    draft_id = UUID("aaaaaaaa-0000-4000-8000-000000000003")
    workspace, _store, job = _output_ready(tmp_path, draft_id)
    artifacts = FilesystemRenderArtifactStore(workspace)
    manifest = artifacts.stage_candidate(job, support.make_png(64, 64))
    path = workspace.root / ".nemu/renders/live/drafts" / str(draft_id) / "manifest.json"
    tampered = manifest.model_copy(update={"workflow_sha256": "f" * 64})
    path.write_bytes(canonical_bytes(tampered))
    with pytest.raises(StorageError):
        artifacts.verify_candidate(job)


def test_manifest_parameter_tampering_is_detected(tmp_path: Path) -> None:
    draft_id = UUID("aaaaaaaa-0000-4000-8000-000000000007")
    workspace, _store, job = _output_ready(tmp_path, draft_id)
    artifacts = FilesystemRenderArtifactStore(workspace)
    manifest = artifacts.stage_candidate(job, support.make_png(64, 64))
    path = workspace.root / ".nemu/renders/live/drafts" / str(draft_id) / "manifest.json"
    tampered = manifest.model_copy(update={"seed": manifest.seed + 1})
    path.write_bytes(canonical_bytes(tampered))
    with pytest.raises(StorageError):
        artifacts.verify_candidate(job)


def test_orphan_png_is_not_a_candidate(tmp_path: Path) -> None:
    draft_id = UUID("aaaaaaaa-0000-4000-8000-000000000004")
    workspace, _store, job = _output_ready(tmp_path, draft_id)
    artifacts = FilesystemRenderArtifactStore(workspace)
    png = support.make_png(64, 64)
    target = workspace.root / ".nemu/renders/live/objects"
    target.mkdir(parents=True, exist_ok=True)
    (target / f"{value_digest_png(png)}.png").write_bytes(png)
    with pytest.raises(StorageError):
        artifacts.verify_candidate(job)


def value_digest_png(png: bytes) -> str:
    import hashlib

    return hashlib.sha256(png).hexdigest()


def test_published_readback_requires_the_ledger_link(tmp_path: Path) -> None:
    draft_id = UUID("aaaaaaaa-0000-4000-8000-000000000005")
    workspace, store, job = _output_ready(tmp_path, draft_id)
    artifacts = FilesystemRenderArtifactStore(workspace)
    manifest = artifacts.stage_candidate(job, support.make_png(64, 64))
    job = store.publish(
        draft_id,
        expected_revision=job.revision,
        manifest_id=value_digest(manifest),
        media_sha256=manifest.png_sha256,
        expected_head=job.expected_head,
    )
    read = artifacts.read_published_manifest(job)
    assert read.media_id == manifest.media_id
    assert artifacts.read_published_media(job, read.media_id)
    with pytest.raises(StorageError):
        artifacts.read_published_media(job, "f" * 64)


def test_published_bundle_is_bounded_and_reads_media_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft_id = UUID("aaaaaaaa-0000-4000-8000-000000000008")
    workspace, store, job = _output_ready(tmp_path, draft_id)
    artifacts = FilesystemRenderArtifactStore(workspace)
    manifest = artifacts.stage_candidate(job, support.make_png(64, 64))
    job = store.publish(
        draft_id,
        expected_revision=job.revision,
        manifest_id=value_digest(manifest),
        media_sha256=manifest.png_sha256,
        expected_head=job.expected_head,
    )

    opened: list[str] = []
    original = Path.open

    def counting_open(self: Path, *args: object, **kwargs: object):
        opened.append(self.suffix)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counting_open)
    read_manifest, media = artifacts.read_published_bundle(job, max_media_bytes=manifest.size_bytes)
    assert read_manifest == manifest
    assert hashlib.sha256(media).hexdigest() == manifest.png_sha256
    assert opened.count(".png") == 1
    with pytest.raises(PageExportLimitError):
        artifacts.read_published_bundle(job, max_media_bytes=manifest.size_bytes - 1)


def test_artist_files_are_never_touched(tmp_path: Path) -> None:
    draft_id = UUID("aaaaaaaa-0000-4000-8000-000000000006")
    workspace, _store, job = _output_ready(tmp_path, draft_id)
    sentinel = workspace.root / "krita" / "page-001.kra"
    before = sentinel.read_bytes()
    artifacts = FilesystemRenderArtifactStore(workspace)
    artifacts.stage_candidate(job, support.make_png(64, 64))
    assert sentinel.read_bytes() == before
