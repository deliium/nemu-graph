"""Owned, immutable publication of structural pages and chapter manifests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from nemu_graph.domain.project_codec import decode_json_object
from nemu_graph.domain.structural_nemu import (
    STRUCTURAL_ENGINE_VERSION,
    STRUCTURAL_NEMU_SCHEMA_VERSION,
    STRUCTURAL_SVG_VERSION,
    CachedStructuralPageV1,
    StructuralManifestV1,
    StructuralPageBlobRefV1,
    StructuralPageLayoutV1,
    chapter_input_fingerprint,
    decode_structural_layout,
    decode_structural_manifest,
    encode_structural_layout,
    encode_structural_manifest,
    preset_geometry,
    structural_manifest_digest,
)
from nemu_graph.errors import InvalidDataError, NotFoundError, StorageError
from nemu_graph.repositories.workspace import Workspace, owned_path, publish_exclusive

_BASE = "pages/exported/structural-nemu"
_BY_INPUT = f"{_BASE}/by-input"
_LAYOUTS = f"{_BASE}/layouts"
_SVG = f"{_BASE}/svg"
_MANIFESTS = f"{_BASE}/manifests"
_HEX = frozenset("0123456789abcdef")


def _canonical(payload: dict[str, object]) -> bytes:
    text = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return (text + "\n").encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _key(value: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in _HEX for character in value)
    ):
        raise InvalidDataError("structural export key is invalid")
    return value


class StructuralExportRepository:
    """Content-addressed layout, SVG, and manifest storage under one workspace."""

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
            raise StorageError("structural export leaf is not a regular file")
        try:
            return path.read_bytes()
        except OSError:
            raise StorageError("structural export could not be read") from None

    def _read_required(self, relative: str) -> bytes:
        data = self._read_optional(relative)
        if data is None:
            raise StorageError("structural export object is missing")
        return data

    def _publish(self, relative: str, data: bytes) -> None:
        path = self._path(relative)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            publish_exclusive(path, data)
        except FileExistsError:
            existing = self._read_required(relative)
            if existing != data:
                raise StorageError("structural export collided with different bytes") from None
        except OSError:
            raise StorageError("structural export could not be published") from None

    def lookup_page(self, input_sha256: str) -> CachedStructuralPageV1 | None:
        key = _key(input_sha256)
        data = self._read_optional(f"{_BY_INPUT}/{key}.json")
        if data is None:
            return None
        record = self._decode_canonical(data)
        if set(record) != {"schema_version", "input_sha256", "layout_sha256", "svg_sha256"}:
            raise StorageError("structural page cache record is invalid")
        if record["schema_version"] != STRUCTURAL_NEMU_SCHEMA_VERSION:
            raise StorageError("structural page cache version is unsupported")
        if record["input_sha256"] != key:
            raise StorageError("structural page cache key does not match its record")
        layout_key = _key(str(record["layout_sha256"]))
        svg_key = _key(str(record["svg_sha256"]))
        layout, envelope_svg, envelope_input = self._load_members(layout_key)
        if envelope_svg != svg_key:
            raise StorageError("structural page cache SVG binding is inconsistent")
        if envelope_input != key:
            raise StorageError("structural page cache input binding is inconsistent")
        return CachedStructuralPageV1(
            input_sha256=key,
            layout_sha256=layout_key,
            svg_sha256=svg_key,
            layout=layout,
        )

    def _load_members(self, layout_key: str) -> tuple[StructuralPageLayoutV1, str, str]:
        envelope_data = self._read_required(f"{_LAYOUTS}/{layout_key}.json")
        if _sha256(envelope_data) != layout_key:
            raise StorageError("structural layout digest does not match its bytes")
        envelope = self._decode_canonical(envelope_data)
        if set(envelope) != {
            "schema_version",
            "engine_version",
            "svg_version",
            "input_sha256",
            "svg_sha256",
            "layout",
        }:
            raise StorageError("structural layout envelope is invalid")
        if (
            envelope["schema_version"] != STRUCTURAL_NEMU_SCHEMA_VERSION
            or envelope["engine_version"] != STRUCTURAL_ENGINE_VERSION
            or envelope["svg_version"] != STRUCTURAL_SVG_VERSION
        ):
            raise StorageError("structural layout envelope version is unsupported")
        input_key = _key(str(envelope["input_sha256"]))
        svg_key = _key(str(envelope["svg_sha256"]))
        layout_payload = envelope["layout"]
        if not isinstance(layout_payload, dict):
            raise StorageError("structural layout payload is invalid")
        layout_bytes = _canonical(layout_payload)
        try:
            layout = decode_structural_layout(layout_bytes)
        except ValueError:
            raise StorageError("structural layout is corrupt") from None
        if encode_structural_layout(layout) != layout_bytes:
            raise StorageError("structural layout is not canonical")
        svg_data = self._read_required(f"{_SVG}/{svg_key}.svg")
        if _sha256(svg_data) != svg_key:
            raise StorageError("structural SVG digest does not match its bytes")
        return layout, svg_key, input_key

    def publish_page(
        self,
        layout: StructuralPageLayoutV1,
        *,
        input_sha256: str,
        svg_bytes: bytes,
    ) -> StructuralPageBlobRefV1:
        input_key = _key(input_sha256)
        svg_key = _sha256(svg_bytes)
        envelope = {
            "schema_version": STRUCTURAL_NEMU_SCHEMA_VERSION,
            "engine_version": STRUCTURAL_ENGINE_VERSION,
            "svg_version": STRUCTURAL_SVG_VERSION,
            "input_sha256": input_key,
            "svg_sha256": svg_key,
            "layout": layout.model_dump(mode="json"),
        }
        envelope_bytes = _canonical(envelope)
        layout_key = _sha256(envelope_bytes)
        record = _canonical(
            {
                "schema_version": STRUCTURAL_NEMU_SCHEMA_VERSION,
                "input_sha256": input_key,
                "layout_sha256": layout_key,
                "svg_sha256": svg_key,
            }
        )
        self._publish(f"{_SVG}/{svg_key}.svg", svg_bytes)
        self._publish(f"{_LAYOUTS}/{layout_key}.json", envelope_bytes)
        self._publish(f"{_BY_INPUT}/{input_key}.json", record)
        return StructuralPageBlobRefV1(
            input_sha256=input_key,
            layout_sha256=layout_key,
            svg_sha256=svg_key,
        )

    def publish_manifest(self, manifest: StructuralManifestV1) -> str:
        if chapter_input_fingerprint(manifest) != manifest.input_sha256:
            raise InvalidDataError("structural chapter fingerprint is inconsistent")
        self._verify_members(manifest)
        payload = encode_structural_manifest(manifest)
        manifest_id = structural_manifest_digest(payload)
        self._publish(f"{_MANIFESTS}/{manifest_id}.json", payload)
        return manifest_id

    def read_page_layout(self, manifest_id: str, page_number: int) -> StructuralPageLayoutV1:
        """Decode one verified page member addressed by the chapter manifest."""

        manifest = self.read_manifest(manifest_id)
        reference = next((page for page in manifest.pages if page.page_number == page_number), None)
        if reference is None:
            raise NotFoundError("structural page not found")
        layout, svg_key, input_key = self._load_members(reference.layout_sha256)
        if svg_key != reference.svg_sha256 or input_key != reference.input_sha256:
            raise StorageError("structural manifest page binding is inconsistent")
        if layout.page_id != reference.page_id:
            raise StorageError("structural manifest page identity is inconsistent")
        if layout.project_id != manifest.project_id or layout.chapter_id != manifest.chapter_id:
            raise StorageError("structural manifest project binding is inconsistent")
        if layout.page_number != page_number:
            raise StorageError("structural manifest page number is inconsistent")
        if layout.geometry != manifest.geometry or layout.preset != manifest.preset:
            raise StorageError("structural manifest geometry is inconsistent")
        return layout

    def read_manifest(self, manifest_id: str) -> StructuralManifestV1:
        key = _key(manifest_id)
        data = self._read_required(f"{_MANIFESTS}/{key}.json")
        if _sha256(data) != key:
            raise StorageError("structural manifest digest does not match its bytes")
        try:
            manifest = decode_structural_manifest(data)
        except ValueError:
            raise StorageError("structural manifest is corrupt") from None
        if encode_structural_manifest(manifest) != data:
            raise StorageError("structural manifest is not canonical")
        if chapter_input_fingerprint(manifest) != manifest.input_sha256:
            raise StorageError("structural chapter fingerprint is inconsistent")
        self._verify_members(manifest)
        return manifest

    def _verify_members(self, manifest: StructuralManifestV1) -> None:
        if manifest.geometry != preset_geometry(manifest.preset):
            raise StorageError("structural manifest geometry is inconsistent")
        for ref in manifest.pages:
            layout, svg_key, input_key = self._load_members(ref.layout_sha256)
            if svg_key != ref.svg_sha256:
                raise StorageError("structural manifest SVG binding is inconsistent")
            if input_key != ref.input_sha256:
                raise StorageError("structural manifest input binding is inconsistent")
            if layout.project_id != manifest.project_id:
                raise StorageError("structural manifest project binding is inconsistent")
            if layout.chapter_id != manifest.chapter_id:
                raise StorageError("structural manifest chapter binding is inconsistent")
            if layout.page_id != ref.page_id or layout.page_number != ref.page_number:
                raise StorageError("structural manifest page binding is inconsistent")
            if layout.preset != manifest.preset or layout.geometry != manifest.geometry:
                raise StorageError("structural manifest preset binding is inconsistent")
            if layout.page_count != len(manifest.pages):
                raise StorageError("structural manifest page count is inconsistent")

    def _decode_canonical(self, data: bytes) -> dict[str, object]:
        try:
            payload = decode_json_object(data)
        except ValueError:
            raise StorageError("structural export is not valid canonical JSON") from None
        if _canonical(payload) != data:
            raise StorageError("structural export JSON is not canonical")
        return payload


__all__ = ["StructuralExportRepository"]
