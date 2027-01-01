"""Strict, immutable publication of render-only draft media and manifests."""

from __future__ import annotations

import hashlib
import io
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
from nemu_graph.errors import (
    InvalidDataError,
    PageExportLimitError,
    StorageError,
    WorkflowConflictError,
)
from nemu_graph.repositories.workspace import Workspace, owned_path, publish_exclusive

_BASE = ".nemu/renders/live"
_OBJECTS = f"{_BASE}/objects"
_DRAFTS = f"{_BASE}/drafts"
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_CRITICAL = frozenset({b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS"})
_ANIMATION_CHUNKS = frozenset({b"acTL", b"fcTL", b"fdAT"})
_MAX_PNG_BYTES = 32 * 1024 * 1024
_MAX_BUNDLE_MANIFEST_BYTES = 128 * 1024
_DEPTHS = {
    0: {1, 2, 4, 8, 16},
    2: {8, 16},
    3: {1, 2, 4, 8},
    4: {8, 16},
    6: {8, 16},
}


def sanitize_png(data: bytes, *, width: int, height: int) -> bytes:
    """Validate, pixel-decode and re-encode one bounded non-animated PNG.

    Pillow is used when the optional rendering extra is installed. A
    standard-library fallback handles the common 8-bit RGB/RGBA and palette
    outputs produced by ComfyUI, so the core verifier can still reject corrupt
    or unsupported pixels without importing an optional codec.
    """

    if not 33 <= len(data) <= _MAX_PNG_BYTES or not data.startswith(_PNG_SIGNATURE):
        raise InvalidDataError("render output is not a bounded PNG")
    offset = 8
    header: tuple[int, int, int, int, int, int, int] | None = None
    palette: bytes | None = None
    transparency: bytes | None = None
    compressed: list[bytes] = []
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
            header = struct.unpack(">IIBBBBB", payload)
            actual_width, actual_height, depth, color, compression, filtering, interlace = header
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
        elif chunk_type == b"PLTE":
            if palette is not None or length % 3 != 0:
                raise InvalidDataError("render PNG palette is invalid")
            palette = payload
        elif chunk_type == b"tRNS":
            if transparency is not None:
                raise InvalidDataError("render PNG transparency is invalid")
            transparency = payload
        elif chunk_type == b"IDAT":
            compressed.append(payload)
        elif chunk_type == b"IEND":
            if length != 0:
                raise InvalidDataError("render PNG trailer is invalid")
            seen_end = True
            offset = end
            break
        elif chunk_type[:1].isupper() and chunk_type not in _PNG_CRITICAL:
            raise InvalidDataError("render PNG has an unknown critical chunk")
        offset = end
    if not seen_header or header is None or not seen_end or not compressed:
        raise InvalidDataError("render PNG framing is incomplete")
    if offset != len(data):
        raise InvalidDataError("render PNG has trailing bytes")
    return _reencode_png(
        data,
        header=header,
        compressed=b"".join(compressed),
        palette=palette,
        transparency=transparency,
    )


def _reencode_png(
    data: bytes,
    *,
    header: tuple[int, int, int, int, int, int, int],
    compressed: bytes,
    palette: bytes | None,
    transparency: bytes | None,
) -> bytes:
    try:
        from PIL import Image
    except ModuleNotFoundError:
        return _stdlib_reencode(
            header=header,
            compressed=compressed,
            palette=palette,
            transparency=transparency,
        )
    width, height, _depth, _color, _compression, _filter, _interlace = header
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            if image.size != (width, height):
                raise InvalidDataError("render PNG dimensions do not match the request")
            has_alpha = image.mode in {"RGBA", "LA", "PA"} or (
                image.mode == "P" and "transparency" in image.info
            )
            target = "RGBA" if has_alpha else "RGB"
            converted = image.convert(target)
            clean = Image.new(target, image.size)
            clean.putdata(list(converted.getdata()))
            output = io.BytesIO()
            clean.save(output, format="PNG")
            return output.getvalue()
    except InvalidDataError:
        raise
    except Exception:
        raise InvalidDataError("render PNG pixels are invalid") from None


def _stdlib_reencode(
    *,
    header: tuple[int, int, int, int, int, int, int],
    compressed: bytes,
    palette: bytes | None,
    transparency: bytes | None,
) -> bytes:
    width, height, depth, color, compression, filtering, interlace = header
    if compression != 0 or filtering != 0 or interlace != 0 or depth != 8:
        raise InvalidDataError("render PNG pixel format is unsupported")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)
    if channels is None:
        raise InvalidDataError("render PNG pixel format is unsupported")
    try:
        raw = zlib.decompress(compressed)
    except zlib.error:
        raise InvalidDataError("render PNG pixels are invalid") from None
    stride = width * channels
    if len(raw) != height * (stride + 1):
        raise InvalidDataError("render PNG pixels are invalid")
    rows: list[bytes] = []
    previous = bytearray(stride)
    offset = 0
    for _ in range(height):
        filter_type = raw[offset]
        offset += 1
        line = bytearray(raw[offset : offset + stride])
        offset += stride
        if filter_type == 0:
            pass
        elif filter_type == 1:
            for index in range(channels, stride):
                line[index] = (line[index] + line[index - channels]) & 0xFF
        elif filter_type == 2:
            for index in range(stride):
                line[index] = (line[index] + previous[index]) & 0xFF
        elif filter_type == 3:
            for index in range(stride):
                left = line[index - channels] if index >= channels else 0
                line[index] = (line[index] + ((left + previous[index]) >> 1)) & 0xFF
        elif filter_type == 4:
            for index in range(stride):
                left = line[index - channels] if index >= channels else 0
                up = previous[index]
                up_left = previous[index - channels] if index >= channels else 0
                line[index] = (line[index] + _paeth(left, up, up_left)) & 0xFF
        else:
            raise InvalidDataError("render PNG filter is invalid")
        rows.append(bytes(line))
        previous = line
    if color == 2 or color == 6:
        pixels = rows
        output_color = color
    elif color == 0:
        pixels = [b"".join(bytes((value, value, value)) for value in row) for row in rows]
        output_color = 2
    elif color == 4:
        pixels = [
            b"".join(
                bytes((row[index], row[index], row[index], row[index + 1]))
                for index in range(0, len(row), 2)
            )
            for row in rows
        ]
        output_color = 6
    else:
        if palette is None:
            raise InvalidDataError("render PNG palette is missing")
        entries = [palette[index : index + 3] for index in range(0, len(palette), 3)]
        alpha = transparency or b""
        has_alpha = bool(alpha)
        expanded: list[bytes] = []
        for row in rows:
            parts: list[bytes] = []
            for index in row:
                if index >= len(entries):
                    raise InvalidDataError("render PNG palette index is invalid")
                parts.append(entries[index])
                if has_alpha:
                    parts.append(bytes((alpha[index] if index < len(alpha) else 255,)))
            expanded.append(b"".join(parts))
        pixels = expanded
        output_color = 6 if has_alpha else 2
    scanlines = b"".join(b"\x00" + row for row in pixels)
    new_header = struct.pack(">IIBBBBB", width, height, 8, output_color, 0, 0, 0)
    return (
        _PNG_SIGNATURE
        + _chunk(b"IHDR", new_header)
        + _chunk(b"IDAT", zlib.compress(scanlines))
        + _chunk(b"IEND", b"")
    )


def _paeth(left: int, up: int, up_left: int) -> int:
    estimate = left + up - up_left
    left_distance = abs(estimate - left)
    up_distance = abs(estimate - up)
    up_left_distance = abs(estimate - up_left)
    if left_distance <= up_distance and left_distance <= up_left_distance:
        return left
    if up_distance <= up_left_distance:
        return up
    return up_left


def _chunk(kind: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload))
    )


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
            denoise_permille=params.denoise_permille,
            references=job.references,
            composition_id=provenance.composition_id,
            composition_guide_sha256=provenance.composition_guide_sha256,
            composition_plan_sha256=provenance.composition_plan_sha256,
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
        provenance = job.provenance
        if (
            manifest.draft_id != job.draft_id
            or manifest.project_id != job.project_id
            or manifest.parent_draft_id != job.parent_draft_id
            or manifest.target_kind != job.target_kind
            or manifest.prompt_id != job.prompt_id
            or manifest.target_key != job.target_key
            or manifest.selector_fingerprint != job.selector_fingerprint
            or manifest.request_fingerprint != job.request_fingerprint
            or manifest.source_sha256 != provenance.source_sha256
            or manifest.prompt_sha256 != provenance.prompt_sha256
            or manifest.png_sha256 != manifest.media_id
            or manifest.expected_head != job.expected_head
            or manifest.panel_art_frame != provenance.panel_art_frame
            or manifest.brief_id != provenance.brief_id
            or manifest.brief_version != provenance.brief_version
            or manifest.sheet != provenance.sheet
            or manifest.composition_id != provenance.composition_id
            or manifest.composition_guide_sha256 != provenance.composition_guide_sha256
            or manifest.composition_plan_sha256 != provenance.composition_plan_sha256
        ):
            raise StorageError("render manifest does not match its draft")
        if (
            manifest.recipe_id != job.parameters.recipe_id
            or manifest.recipe_version != job.parameters.recipe_version
            or manifest.model != job.parameters.model
            or manifest.model_version != job.parameters.model_version
            or manifest.seed != job.parameters.seed
            or manifest.width != job.parameters.width
            or manifest.height != job.parameters.height
            or manifest.denoise_permille != job.parameters.denoise_permille
            or manifest.references != job.references
        ):
            raise StorageError("render manifest parameters are inconsistent")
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

    def _read_bounded(self, path: Path, limit: int, message: str) -> bytes:
        if not path.exists() or not path.is_file():
            raise StorageError(message)
        try:
            with path.open("rb") as handle:
                data = handle.read(limit + 1)
        except OSError:
            raise StorageError(message) from None
        if len(data) > limit:
            raise StorageError(message)
        return data

    def read_published_bundle(
        self,
        job: RenderJobV1,
        *,
        max_media_bytes: int,
    ) -> tuple[RenderManifestV1, bytes]:
        """Read one verified published PNG together with its manifest.

        The manifest and the media object are each read exactly once, bounded
        by the caller's remaining page budget.
        """

        if job.state != "published" or job.manifest_id is None:
            raise WorkflowConflictError("render draft is not published")
        manifest_data = self._read_bounded(
            self._manifest_path(job.draft_id),
            _MAX_BUNDLE_MANIFEST_BYTES,
            "published render manifest is missing",
        )
        if _sha256(manifest_data) != job.manifest_id:
            raise StorageError("published render manifest digest is inconsistent")
        try:
            manifest = RenderManifestV1.model_validate_json(manifest_data)
        except ValueError:
            raise StorageError("published render manifest is corrupt") from None
        if canonical_bytes(manifest) != manifest_data:
            raise StorageError("published render manifest is not canonical")
        self._verify_manifest(job, manifest)
        if manifest.media_id != job.media_sha256:
            raise StorageError("published render media id is inconsistent")
        if manifest.size_bytes > max_media_bytes:
            raise PageExportLimitError()
        data = self._read_bounded(
            self._object_path(manifest.png_sha256),
            min(max_media_bytes, _MAX_PNG_BYTES),
            "published render media is missing",
        )
        if _sha256(data) != manifest.png_sha256 or len(data) != manifest.size_bytes:
            raise StorageError("render media digest does not match its manifest")
        width, height = png_dimensions(data)
        if (width, height) != (manifest.width, manifest.height):
            raise StorageError("render media dimensions are inconsistent")
        return manifest, data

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
        manifest = self.read_published_manifest(job)
        if media_id != manifest.media_id:
            raise StorageError("published render media id does not match")
        data = self._read(self._object_path(media_id), "published render media is missing")
        if _sha256(data) != media_id or len(data) != manifest.size_bytes:
            raise StorageError("published render media digest is inconsistent")
        return data


__all__ = ["FilesystemRenderArtifactStore", "png_dimensions", "sanitize_png"]
_ = value_digest
