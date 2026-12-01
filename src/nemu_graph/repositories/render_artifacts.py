"""Strict, immutable publication of render-only draft media and manifests."""

from __future__ import annotations

import hashlib
import struct
import zlib
from pathlib import Path
from uuid import UUID

from nemu_graph.domain.render_drafts import (
    RenderJobV1,
    RenderManifestV1,
    canonical_bytes,
    value_digest,
)
from nemu_graph.errors import InvalidDataError, StorageError, WorkflowConflictError
from nemu_graph.repositories.workspace import Workspace, owned_path, publish_exclusive

_BASE = ".nemu/renders/live"
_OBJECTS = f"{_BASE}/objects"
_DRAFTS = f"{_BASE}/drafts"
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_CRITICAL = frozenset({b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS"})
_ANIMATION_CHUNKS = frozenset({b"acTL", b"fcTL", b"fdAT"})
_MAX_PNG_BYTES = 32 * 1024 * 1024
_DEPTHS = {
    0: {1, 2, 4, 8, 16},
    2: {8, 16},
    3: {1, 2, 4, 8},
    4: {8, 16},
    6: {8, 16},
}


def sanitize_png(data: bytes, *, width: int, height: int) -> bytes:
    """Validate one bounded PNG and drop ancillary backend metadata chunks."""

    if not 33 <= len(data) <= _MAX_PNG_BYTES or not data.startswith(_PNG_SIGNATURE):
        raise InvalidDataError("render output is not a bounded PNG")
    offset = 8
    chunks: list[bytes] = []
    seen_header = False
    seen_end = False
    while offset < len(data):
        if offset + 12 > len(data):
            raise InvalidDataError("render PNG is truncated")
        length = struct.unpack(">I", data[offset : offset + 4])[0]
        chunk_type = data[offset + 4 : offset + 8]
        end = offset + 12 + length
        if end > len(data):
            raise InvalidDataError("render PNG chunk is truncated")
        payload = data[offset + 8 : offset + 8 + length]
        crc = struct.unpack(">I", data[offset + 8 + length : end])[0]
        if zlib.crc32(chunk_type + payload) != crc:
            raise InvalidDataError("render PNG chunk is corrupt")
        if chunk_type in _ANIMATION_CHUNKS:
            raise InvalidDataError("animated render output is unsupported")
        if chunk_type == b"IHDR":
            if seen_header or length != 13:
                raise InvalidDataError("render PNG header is invalid")
            seen_header = True
            actual_width, actual_height, depth, color, compression, filtering, interlace = (
                struct.unpack(">IIBBBBB", payload)
            )
            if (actual_width, actual_height) != (width, height):
                raise InvalidDataError("render PNG dimensions do not match the request")
            if (
                depth not in _DEPTHS.get(color, set())
                or compression != 0
                or filtering != 0
                or interlace not in (0, 1)
            ):
                raise InvalidDataError("render PNG header is invalid")
        elif not seen_header:
            raise InvalidDataError("render PNG header is missing")
        if chunk_type == b"IEND":
            seen_end = True
        if chunk_type in _PNG_CRITICAL:
            chunks.append(data[offset:end])
        offset = end
    if not seen_header or not seen_end:
        raise InvalidDataError("render PNG framing is incomplete")
    return _PNG_SIGNATURE + b"".join(chunks)


def png_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 33 or not data.startswith(_PNG_SIGNATURE):
        raise InvalidDataError("render PNG is invalid")
    return struct.unpack(">II", data[16:24])


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FilesystemRenderArtifactStore:
    """Content-addressed object store plus per-draft canonical manifests."""

    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace

    @property
    def root(self) -> Path:
        return self._workspace.root

    def _path(self, relative: str) -> Path:
        return owned_path(self.root, relative)

    def _object_path(self, sha256: str) -> Path:
        return self._path(f"{_OBJECTS}/{sha256}.png")

    def _manifest_path(self, draft_id: UUID) -> Path:
        return self._path(f"{_DRAFTS}/{draft_id}/manifest.json")

    def _read(self, path: Path, message: str) -> bytes:
        if not path.exists() or not path.is_file():
            raise StorageError(message)
        try:
            return path.read_bytes()
        except OSError:
            raise StorageError(message) from None

    def _publish(self, path: Path, data: bytes, message: str) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            publish_exclusive(path, data)
        except FileExistsError:
            existing = self._read(path, message)
            if existing != data:
                raise StorageError(message) from None
        except OSError:
            raise StorageError(message) from None

    def _build_manifest(
        self,
        job: RenderJobV1,
        *,
        sanitized: bytes,
        response_sha256: str,
    ) -> RenderManifestV1:
        if job.workflow_sha256 is None:
            raise StorageError("render job has no committed workflow")
        params = job.parameters
        provenance = job.provenance
        return RenderManifestV1(
            project_id=job.project_id,
            draft_id=job.draft_id,
            parent_draft_id=job.parent_draft_id,
            target_kind=job.target_kind,
            target_key=job.target_key,
            selector_fingerprint=job.selector_fingerprint,
            request_fingerprint=job.request_fingerprint,
            prompt_id=job.prompt_id,
            source_sha256=provenance.source_sha256,
            prompt_sha256=provenance.prompt_sha256,
            workflow_sha256=job.workflow_sha256,
            recipe_id=params.recipe_id,
            recipe_version=params.recipe_version,
            model=params.model,
            model_version=params.model_version,
            seed=params.seed,
            width=params.width,
            height=params.height,
            references=job.references,
            png_sha256=_sha256(sanitized),
            response_sha256=response_sha256,
            media_id=_sha256(sanitized),
            size_bytes=len(sanitized),
            expected_head=job.expected_head,
            panel_art_frame=provenance.panel_art_frame,
            brief_id=provenance.brief_id,
            brief_version=provenance.brief_version,
            sheet=provenance.sheet,
        )

    def stage_candidate(self, job: RenderJobV1, output_bytes: bytes) -> RenderManifestV1:
        sanitized = sanitize_png(
            output_bytes, width=job.parameters.width, height=job.parameters.height
        )
        manifest = self._build_manifest(
            job, sanitized=sanitized, response_sha256=_sha256(output_bytes)
        )
        object_path = self._object_path(manifest.png_sha256)
        self._publish(object_path, sanitized, "render media collided with different bytes")
        manifest_bytes = canonical_bytes(manifest)
        self._publish(
            self._manifest_path(job.draft_id),
            manifest_bytes,
            "render manifest collided with different bytes",
        )
        return manifest

    def verify_candidate(self, job: RenderJobV1) -> RenderManifestV1:
        path = self._manifest_path(job.draft_id)
        data = self._read(path, "render candidate manifest is missing")
        try:
            manifest = RenderManifestV1.model_validate_json(data)
        except ValueError:
            raise StorageError("render candidate manifest is corrupt") from None
        if canonical_bytes(manifest) != data:
            raise StorageError("render candidate manifest is not canonical")
        self._verify_manifest(job, manifest)
        self._verify_object(manifest)
        return manifest

    def _verify_manifest(self, job: RenderJobV1, manifest: RenderManifestV1) -> None:
        if (
            manifest.draft_id != job.draft_id
            or manifest.project_id != job.project_id
            or manifest.prompt_id != job.prompt_id
            or manifest.target_key != job.target_key
            or manifest.png_sha256 != manifest.media_id
        ):
            raise StorageError("render manifest does not match its draft")
        if job.workflow_sha256 is not None and manifest.workflow_sha256 != job.workflow_sha256:
            raise StorageError("render manifest workflow digest is inconsistent")

    def _verify_object(self, manifest: RenderManifestV1) -> None:
        path = self._object_path(manifest.png_sha256)
        data = self._read(path, "render media is missing")
        if _sha256(data) != manifest.png_sha256 or len(data) != manifest.size_bytes:
            raise StorageError("render media digest does not match its manifest")
        width, height = png_dimensions(data)
        if (width, height) != (manifest.width, manifest.height):
            raise StorageError("render media dimensions are inconsistent")

    def read_published_manifest(self, job: RenderJobV1) -> RenderManifestV1:
        if job.state != "published" or job.manifest_id is None:
            raise WorkflowConflictError("render draft is not published")
        data = self._read(self._manifest_path(job.draft_id), "published render manifest is missing")
        if _sha256(data) != job.manifest_id:
            raise StorageError("published render manifest digest is inconsistent")
        try:
            manifest = RenderManifestV1.model_validate_json(data)
        except ValueError:
            raise StorageError("published render manifest is corrupt") from None
        if canonical_bytes(manifest) != data:
            raise StorageError("published render manifest is not canonical")
        self._verify_manifest(job, manifest)
        if manifest.media_id != job.media_sha256:
            raise StorageError("published render media id is inconsistent")
        self._verify_object(manifest)
        return manifest

    def read_published_media(self, job: RenderJobV1, media_id: str) -> bytes:
        if job.state != "published" or job.media_sha256 is None:
            raise WorkflowConflictError("render draft is not published")
        if media_id != job.media_sha256:
            raise StorageError("published render media id does not match")
        data = self._read(self._object_path(media_id), "published render media is missing")
        if _sha256(data) != media_id:
            raise StorageError("published render media digest is inconsistent")
        return data


__all__ = ["FilesystemRenderArtifactStore", "png_dimensions", "sanitize_png"]
_ = value_digest
