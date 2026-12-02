"""Bounded document annotation binding opaque working tags to native node UUIDs."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

ANNOTATION_KEY = "nemugraph-working-map-v1"
SCHEMA_VERSION = 1
MAX_ANNOTATION_BYTES = 1024 * 1024
MAX_LAYERS = 4096


class WorkingMapError(Exception):
    """A fixed-code annotation failure safe to show to the artist."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class LayerRecord:
    tag_id: str
    node_uuid: str
    export_layer_id: Optional[str] = None
    draft_id: Optional[str] = None
    creative_panel_id: Optional[str] = None
    owner: str = "artist"
    kind: str = "layer"
    parent_uuid: Optional[str] = None
    display_label: str = ""


@dataclass(frozen=True)
class WorkingMapV1:
    document_id: str
    project_id: str
    page_id: str
    creative_revision_id: str
    structural_manifest_id: Optional[str]
    structural_page_id: Optional[str]
    export_id: Optional[str]
    canvas_width: int
    canvas_height: int
    artist_save_id: Optional[str] = None
    pending_command_id: Optional[str] = None
    layers: Tuple[LayerRecord, ...] = ()
    schema_version: int = SCHEMA_VERSION


def _uuid(value: Optional[str], code: str) -> Optional[str]:
    if value is None:
        return None
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError):
        raise WorkingMapError(code, "working map identity is invalid") from None


def _int(value: Any, code: str) -> int:
    if type(value) is not int or value <= 0 or value > 65535:
        raise WorkingMapError(code, "working map dimension is invalid")
    return value


def _sha(value: Optional[str], code: str) -> Optional[str]:
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise WorkingMapError(code, "working map digest is invalid")
    return value


def validate_working_map(working_map: WorkingMapV1) -> WorkingMapV1:
    if working_map.schema_version != SCHEMA_VERSION:
        raise WorkingMapError("unsupported_version", "working map version is unsupported")
    _uuid(working_map.document_id, "invalid_document")
    _uuid(working_map.project_id, "invalid_project")
    _uuid(working_map.page_id, "invalid_page")
    _uuid(working_map.creative_revision_id, "invalid_revision")
    _sha(working_map.structural_manifest_id, "invalid_structural")
    _uuid(working_map.structural_page_id, "invalid_structural")
    _sha(working_map.export_id, "invalid_export")
    _uuid(working_map.artist_save_id, "invalid_save")
    _uuid(working_map.pending_command_id, "invalid_command")
    _int(working_map.canvas_width, "invalid_canvas")
    _int(working_map.canvas_height, "invalid_canvas")
    if len(working_map.layers) > MAX_LAYERS:
        raise WorkingMapError("too_many_layers", "working map has too many layers")

    tags = set()
    nodes = set()
    by_node: Dict[str, LayerRecord] = {}
    for layer in working_map.layers:
        _uuid(layer.tag_id, "invalid_tag")
        _uuid(layer.node_uuid, "invalid_node")
        _uuid(layer.export_layer_id, "invalid_export")
        _uuid(layer.draft_id, "invalid_draft")
        _uuid(layer.creative_panel_id, "invalid_panel")
        _uuid(layer.parent_uuid, "invalid_parent")
        if layer.tag_id in tags:
            raise WorkingMapError("duplicate_tag", "working map tag is duplicated")
        if layer.node_uuid in nodes:
            raise WorkingMapError("duplicate_node", "working map node is duplicated")
        if layer.owner not in {"generated", "artist"}:
            raise WorkingMapError("invalid_owner", "working map owner is invalid")
        if layer.kind not in {"layer", "group"}:
            raise WorkingMapError("invalid_kind", "working map kind is invalid")
        if not layer.display_label or len(layer.display_label) > 256:
            raise WorkingMapError("invalid_label", "working map label is invalid")
        tags.add(layer.tag_id)
        nodes.add(layer.node_uuid)
        by_node[layer.node_uuid] = layer

    for layer in working_map.layers:
        if layer.parent_uuid is None:
            continue
        parent = by_node.get(layer.parent_uuid)
        if parent is None:
            raise WorkingMapError("parent_missing", "working map parent is missing")
        if parent.kind != "group":
            raise WorkingMapError("parent_not_group", "working map parent is not a group")
    return working_map


def encode_working_map(working_map: WorkingMapV1) -> bytes:
    validate_working_map(working_map)
    payload = {
        "schema_version": working_map.schema_version,
        "document_id": working_map.document_id,
        "project_id": working_map.project_id,
        "page_id": working_map.page_id,
        "creative_revision_id": working_map.creative_revision_id,
        "structural_manifest_id": working_map.structural_manifest_id,
        "structural_page_id": working_map.structural_page_id,
        "export_id": working_map.export_id,
        "canvas": {
            "width": working_map.canvas_width,
            "height": working_map.canvas_height,
        },
        "artist_save_id": working_map.artist_save_id,
        "pending_command_id": working_map.pending_command_id,
        "layers": [
            {
                "tag_id": layer.tag_id,
                "node_uuid": layer.node_uuid,
                "export_layer_id": layer.export_layer_id,
                "draft_id": layer.draft_id,
                "creative_panel_id": layer.creative_panel_id,
                "owner": layer.owner,
                "kind": layer.kind,
                "parent_uuid": layer.parent_uuid,
                "display_label": layer.display_label,
            }
            for layer in working_map.layers
        ],
    }
    data = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    if len(data) > MAX_ANNOTATION_BYTES:
        raise WorkingMapError("annotation_too_large", "working map is too large")
    return data


def decode_working_map(data: bytes) -> WorkingMapV1:
    if not 0 < len(data) <= MAX_ANNOTATION_BYTES:
        raise WorkingMapError("annotation_too_large", "working map is too large")
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise WorkingMapError("invalid_annotation", "working map is not valid JSON") from None
    if not isinstance(payload, dict):
        raise WorkingMapError("invalid_annotation", "working map is not an object")
    if set(payload) - {
        "schema_version",
        "document_id",
        "project_id",
        "page_id",
        "creative_revision_id",
        "structural_manifest_id",
        "structural_page_id",
        "export_id",
        "canvas",
        "artist_save_id",
        "pending_command_id",
        "layers",
    }:
        raise WorkingMapError("unsupported_field", "working map has unknown fields")
    canvas = payload.get("canvas")
    if not isinstance(canvas, dict):
        raise WorkingMapError("invalid_canvas", "working map canvas is missing")
    raw_layers = payload.get("layers")
    if not isinstance(raw_layers, list):
        raise WorkingMapError("invalid_layers", "working map layers are missing")
    layers: List[LayerRecord] = []
    for item in raw_layers:
        if not isinstance(item, dict):
            raise WorkingMapError("invalid_layers", "working map layer is invalid")
        layers.append(
            LayerRecord(
                tag_id=str(item.get("tag_id", "")),
                node_uuid=str(item.get("node_uuid", "")),
                export_layer_id=_optional(item.get("export_layer_id")),
                draft_id=_optional(item.get("draft_id")),
                creative_panel_id=_optional(item.get("creative_panel_id")),
                owner=str(item.get("owner", "")),
                kind=str(item.get("kind", "")),
                parent_uuid=_optional(item.get("parent_uuid")),
                display_label=str(item.get("display_label", "")),
            )
        )
    working_map = WorkingMapV1(
        document_id=str(payload.get("document_id", "")),
        project_id=str(payload.get("project_id", "")),
        page_id=str(payload.get("page_id", "")),
        creative_revision_id=str(payload.get("creative_revision_id", "")),
        structural_manifest_id=_optional(payload.get("structural_manifest_id")),
        structural_page_id=_optional(payload.get("structural_page_id")),
        export_id=_optional(payload.get("export_id")),
        canvas_width=_int(canvas.get("width"), "invalid_canvas"),
        canvas_height=_int(canvas.get("height"), "invalid_canvas"),
        artist_save_id=_optional(payload.get("artist_save_id")),
        pending_command_id=_optional(payload.get("pending_command_id")),
        layers=tuple(layers),
        schema_version=payload.get("schema_version", 0),
    )
    return validate_working_map(working_map)


def _optional(value: object) -> Optional[str]:
    return None if value is None else str(value)


def with_pending(
    working_map: WorkingMapV1,
    *,
    artist_save_id: Optional[str],
    pending_command_id: Optional[str],
) -> WorkingMapV1:
    return WorkingMapV1(
        document_id=working_map.document_id,
        project_id=working_map.project_id,
        page_id=working_map.page_id,
        creative_revision_id=working_map.creative_revision_id,
        structural_manifest_id=working_map.structural_manifest_id,
        structural_page_id=working_map.structural_page_id,
        export_id=working_map.export_id,
        canvas_width=working_map.canvas_width,
        canvas_height=working_map.canvas_height,
        artist_save_id=artist_save_id,
        pending_command_id=pending_command_id,
        layers=working_map.layers,
    )


__all__ = [
    "ANNOTATION_KEY",
    "LayerRecord",
    "SCHEMA_VERSION",
    "WorkingMapError",
    "WorkingMapV1",
    "decode_working_map",
    "encode_working_map",
    "validate_working_map",
    "with_pending",
]
