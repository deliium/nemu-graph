"""Immutable, content-addressed publication of layered page exports."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import UUID

from nemu_graph.domain.page_composition import (
    PAGE_EXPORT_MEDIA_TYPES,
    PageExportManifestV1,
    PageExportMemberV1,
    PageExportPageV1,
    PageLayerMapV1,
    PageTextSourceV1,
    canonical_manifest_bytes,
    manifest_id,
)
from nemu_graph.domain.project_codec import decode_json_object, encode_json
from nemu_graph.errors import NotFoundError, StorageError
from nemu_graph.repositories.workspace import Workspace, owned_path, publish_exclusive

_LAYERED = "pages/layered/page-composition"
_EXPORTED = "pages/exported/page-composition"
_MANIFESTS = f"{_EXPORTED}/manifests"
_SUFFIXES = {"ora": "ora", "png": "png", "pdf": "pdf", "layers": "json", "text": "json"}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(payload: dict[str, object]) -> bytes:
    text = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return (text + "\n").encode("utf-8")


class PageExportRepository:
    """Confined member/manifest storage under one workspace."""

    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace

    @property
    def root(self) -> Path:
        return self._workspace.root

    def _path(self, relative: str) -> Path:
        return owned_path(self.root, relative)

    def _read_optional(self, relative: str) -> bytes | None:
        path = self._path(relative)
        if not path.exists():
            return None
        if not path.is_file():
            raise StorageError("page export member is not a regular file")
        try:
            return path.read_bytes()
        except OSError:
            raise StorageError("page export member could not be read") from None

    def _read_required(self, relative: str) -> bytes:
        data = self._read_optional(relative)
        if data is None:
            raise StorageError("page export member is missing")
        return data

    def _publish(self, relative: str, data: bytes) -> bool:
        path = self._path(relative)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            publish_exclusive(path, data)
            return True
        except FileExistsError:
            existing = self._read_required(relative)
            if existing != data:
                raise StorageError("page export member collided with different bytes") from None
            return False
        except OSError:
            raise StorageError("page export member could not be published") from None

    def member_relative(self, page_id: UUID, kind: str, digest: str) -> str:
        if kind not in _SUFFIXES:
            raise StorageError("page export member kind is unsupported")
        base = _LAYERED if kind == "ora" else _EXPORTED
        return f"{base}/{page_id}/{digest}.{_SUFFIXES[kind]}"

    def publish_member(self, page_id: UUID, kind: str, data: bytes) -> PageExportMemberV1:
        return self.publish_member_with_status(page_id, kind, data)[0]

    def publish_member_with_status(
        self, page_id: UUID, kind: str, data: bytes
    ) -> tuple[PageExportMemberV1, bool]:
        """Publish one member and report whether an identical one already existed."""

        digest = _sha256(data)
        relative = self.member_relative(page_id, kind, digest)
        reused = not self._publish(relative, data)
        member = PageExportMemberV1(
            kind=kind,  # type: ignore[arg-type]
            sha256=digest,
            size_bytes=len(data),
            media_type=PAGE_EXPORT_MEDIA_TYPES[kind],
        )
        return member, reused

    def read_member(self, page_id: UUID, member: PageExportMemberV1) -> bytes:
        relative = self.member_relative(page_id, member.kind, member.sha256)
        data = self._read_required(relative)
        if len(data) != member.size_bytes or _sha256(data) != member.sha256:
            raise StorageError("page export member digest is inconsistent")
        return data

    def publish_manifest(self, manifest: PageExportManifestV1) -> tuple[str, str]:
        self._verify_members(manifest)
        data = canonical_manifest_bytes(manifest)
        export_id = manifest_id(manifest)
        relative = f"{_MANIFESTS}/{export_id}.json"
        self._publish(relative, data)
        return export_id, relative

    def _verify_members(self, manifest: PageExportManifestV1) -> None:
        for page in manifest.pages:
            for member in page.members:
                data = self.read_member(page.page_id, member)
                if member.kind == "layers":
                    self._verify_map(page.page_id, data, manifest, page)
                elif member.kind == "text":
                    self._verify_text(page.page_id, data, manifest, page)

    def _decode(self, data: bytes, label: str) -> dict[str, object]:
        try:
            payload = decode_json_object(data)
        except ValueError:
            raise StorageError(f"page export {label} is not canonical JSON") from None
        if _canonical(payload) != data:
            raise StorageError(f"page export {label} is not canonical")
        return payload

    def _verify_map(
        self,
        page_id: UUID,
        data: bytes,
        manifest: PageExportManifestV1,
        page: PageExportPageV1,
    ) -> None:
        payload = self._decode(data, "layer map")
        try:
            layer_map = PageLayerMapV1.model_validate(payload)
        except ValueError:
            raise StorageError("page export layer map is invalid") from None
        if encode_json(layer_map) != data:
            raise StorageError("page export layer map is not canonical")
        if (
            layer_map.page_id != page_id
            or layer_map.page_number != page.page_number
            or layer_map.structural_manifest_id != manifest.structural_manifest_id
            or layer_map.layout_sha256 != page.layout_sha256
            or layer_map.base_revision_id != manifest.base_revision_id
            or layer_map.visual_revision_id != manifest.visual_revision_id
        ):
            raise StorageError("page export layer map binding is inconsistent")
        ora = next((member for member in page.members if member.kind == "ora"), None)
        if ora is None or layer_map.ora_sha256 != ora.sha256:
            raise StorageError("page export layer map ORA binding is inconsistent")
        ids = [row.id for row in layer_map.rows]
        if len(set(ids)) != len(ids):
            raise StorageError("page export layer map identities are duplicated")
        if any((row.kind == "layer") != (row.src is not None) for row in layer_map.rows):
            raise StorageError("page export layer map sources are inconsistent")

    def _verify_text(
        self,
        page_id: UUID,
        data: bytes,
        manifest: PageExportManifestV1,
        page: PageExportPageV1,
    ) -> None:
        payload = self._decode(data, "text source")
        try:
            text = PageTextSourceV1.model_validate(payload)
        except ValueError:
            raise StorageError("page export text source is invalid") from None
        if encode_json(text) != data:
            raise StorageError("page export text source is not canonical")
        if (
            text.page_id != page_id
            or text.page_number != page.page_number
            or text.structural_manifest_id != manifest.structural_manifest_id
            or text.layout_sha256 != page.layout_sha256
            or text.base_revision_id != manifest.base_revision_id
            or text.visual_revision_id != manifest.visual_revision_id
        ):
            raise StorageError("page export text source binding is inconsistent")

    def read_verified(self, export_id: str) -> tuple[PageExportManifestV1, str]:
        if (
            not isinstance(export_id, str)
            or len(export_id) != 64
            or any(character not in "0123456789abcdef" for character in export_id)
        ):
            raise StorageError("page export manifest key is invalid")
        relative = f"{_MANIFESTS}/{export_id}.json"
        data = self._read_required(relative)
        if _sha256(data) != export_id:
            raise StorageError("page export manifest digest does not match its bytes")
        try:
            manifest = PageExportManifestV1.model_validate(decode_json_object(data))
        except ValueError:
            raise StorageError("page export manifest is corrupt") from None
        if canonical_manifest_bytes(manifest) != data:
            raise StorageError("page export manifest is not canonical")
        self._verify_members(manifest)
        return manifest, relative

    def read_page_text(self, page_id: UUID, member: PageExportMemberV1) -> PageTextSourceV1:
        data = self.read_member(page_id, member)
        payload = self._decode(data, "text source")
        try:
            return PageTextSourceV1.model_validate(payload)
        except ValueError:
            raise StorageError("page export text source is invalid") from None

    def read_page_map(self, page_id: UUID, member: PageExportMemberV1) -> PageLayerMapV1:
        data = self.read_member(page_id, member)
        payload = self._decode(data, "layer map")
        try:
            return PageLayerMapV1.model_validate(payload)
        except ValueError:
            raise StorageError("page export layer map is invalid") from None


__all__ = ["PageExportRepository"]
_ = NotFoundError
