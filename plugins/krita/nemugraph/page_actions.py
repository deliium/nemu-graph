"""Pure planning for page sync and additive generated-draft refresh."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple
from uuid import UUID

from .ora import OraImportError, VerifiedLayer
from .working_map import LayerRecord, WorkingMapV1


@dataclass(frozen=True)
class NativeLayer:
    uuid: str
    name: str
    kind: str
    parent_uuid: Optional[str] = None
    visible: bool = True


@dataclass(frozen=True)
class SyncIssue:
    code: str
    message: str
    blocking: bool = True


@dataclass(frozen=True)
class SyncPlan:
    issues: Tuple[SyncIssue, ...]
    request: Optional[Dict[str, object]] = None
    renamed: Tuple[str, ...] = ()
    removed: Tuple[str, ...] = ()
    moved: Tuple[str, ...] = ()

    @property
    def can_sync(self) -> bool:
        return self.request is not None and not any(issue.blocking for issue in self.issues)


def plan_sync(
    working_map: WorkingMapV1,
    native_layers: Sequence[NativeLayer],
    *,
    document_path: str,
    modified: bool,
    expected_head: str,
    current_head: str,
    artist_save_id: str,
    previous_artist_save_id: Optional[str],
) -> SyncPlan:
    issues: List[SyncIssue] = []
    if not working_map.document_id:
        issues.append(SyncIssue("missing_document", "working document identity is missing"))
    if not document_path:
        issues.append(SyncIssue("unsaved_document", "save the working file before syncing"))
    if modified:
        issues.append(
            SyncIssue(
                "dirty_document",
                "the working file has unsaved changes; save before syncing",
            )
        )
    if expected_head != current_head:
        issues.append(
            SyncIssue(
                "stale_head",
                "the creative head advanced; reload the page before syncing",
            )
        )
    native_by_uuid: Dict[str, NativeLayer] = {}
    for layer in native_layers:
        if layer.uuid in native_by_uuid:
            issues.append(SyncIssue("duplicate_native", "native layer UUID is duplicated"))
        native_by_uuid[layer.uuid] = layer

    renamed: List[str] = []
    removed: List[str] = []
    moved: List[str] = []
    for record in working_map.layers:
        native = native_by_uuid.get(record.node_uuid)
        if native is None:
            removed.append(record.tag_id)
            continue
        if native.name != record.display_label:
            renamed.append(record.tag_id)
        expected_parent = record.parent_uuid
        if native.parent_uuid != expected_parent:
            moved.append(record.tag_id)
    if removed:
        issues.append(
            SyncIssue(
                "removed_layers",
                "removed layers block sync until the artist restores or detaches them",
            )
        )
    if moved:
        issues.append(
            SyncIssue(
                "moved_layers",
                "layer parents changed; review the mapping before syncing",
            )
        )

    tags_by_node = {record.node_uuid: record.tag_id for record in working_map.layers}
    included_tags = {
        record.tag_id for record in working_map.layers if record.creative_panel_id is not None
    }
    bindings: List[Dict[str, object]] = []
    for record in working_map.layers:
        if record.creative_panel_id is None:
            continue
        parent_tag = None
        if record.parent_uuid is not None:
            candidate_parent = tags_by_node.get(record.parent_uuid)
            if candidate_parent is None:
                issues.append(SyncIssue("parent_missing", "a bound parent tag is missing"))
            elif candidate_parent in included_tags:
                parent_tag = candidate_parent
        bindings.append(
            {
                "panel_id": record.creative_panel_id,
                "tag_id": record.tag_id,
                "target_kind": record.kind,
                "owner": record.owner,
                "parent_tag_id": parent_tag,
            }
        )
    if not any(issue.blocking for issue in issues):
        request = {
            "expected_head": expected_head,
            "page_id": working_map.page_id,
            "previous_artist_save_id": previous_artist_save_id,
            "artist_save_id": artist_save_id,
            "path": document_path,
            "layers": bindings,
        }
    else:
        request = None
    return SyncPlan(
        issues=tuple(issues),
        request=request,
        renamed=tuple(renamed),
        removed=tuple(removed),
        moved=tuple(moved),
    )


@dataclass(frozen=True)
class DraftAppendPlan:
    group_uuid: str
    layer_name: str
    x: int
    y: int
    width: int
    height: int
    pixels_bgra: bytes
    draft_id: str
    panel_id: str
    export_layer_id: str
    issue: Optional[SyncIssue] = None

    @property
    def can_append(self) -> bool:
        return self.issue is None


def rgba_to_bgra(pixels: bytes) -> bytes:
    if len(pixels) % 4 != 0:
        raise ValueError("pixel buffer is not RGBA")
    output = bytearray(len(pixels))
    output[0::4] = pixels[2::4]
    output[1::4] = pixels[1::4]
    output[2::4] = pixels[0::4]
    output[3::4] = pixels[3::4]
    return bytes(output)


def png_dimensions(data: bytes) -> Tuple[int, int]:
    if len(data) < 24 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise OraImportError("invalid_layer_png", "layer image is not a PNG")
    if data[12:16] != b"IHDR":
        raise OraImportError("invalid_layer_png", "PNG header is missing")
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    if width <= 0 or height <= 0 or width * height > 4096 * 4096:
        raise OraImportError("invalid_layer_png", "PNG dimensions are invalid")
    return width, height


def plan_draft_append(
    *,
    working_map: WorkingMapV1,
    group_uuid: str,
    draft_id: str,
    panel_id: str,
    export_layer_id: str,
    png: bytes,
    x: int,
    y: int,
    rgba: bytes,
) -> DraftAppendPlan:
    try:
        width, height = png_dimensions(png)
    except OraImportError as error:
        return DraftAppendPlan(
            group_uuid=group_uuid,
            layer_name="",
            x=0,
            y=0,
            width=0,
            height=0,
            pixels_bgra=b"",
            draft_id=draft_id,
            panel_id=panel_id,
            export_layer_id=export_layer_id,
            issue=SyncIssue(error.code, error.message),
        )
    group = next(
        (record for record in working_map.layers if record.node_uuid == group_uuid),
        None,
    )
    if group is None or group.kind != "group":
        return DraftAppendPlan(
            group_uuid=group_uuid,
            layer_name="",
            x=0,
            y=0,
            width=0,
            height=0,
            pixels_bgra=b"",
            draft_id=draft_id,
            panel_id=panel_id,
            export_layer_id=export_layer_id,
            issue=SyncIssue("group_missing", "generated-drafts group is missing"),
        )
    if (
        x < 0
        or y < 0
        or x + width > working_map.canvas_width
        or y + height > working_map.canvas_height
    ):
        return DraftAppendPlan(
            group_uuid=group_uuid,
            layer_name="",
            x=0,
            y=0,
            width=0,
            height=0,
            pixels_bgra=b"",
            draft_id=draft_id,
            panel_id=panel_id,
            export_layer_id=export_layer_id,
            issue=SyncIssue("layer_out_of_bounds", "generated draft is outside the canvas"),
        )
    if len(rgba) != width * height * 4:
        return DraftAppendPlan(
            group_uuid=group_uuid,
            layer_name="",
            x=0,
            y=0,
            width=0,
            height=0,
            pixels_bgra=b"",
            draft_id=draft_id,
            panel_id=panel_id,
            export_layer_id=export_layer_id,
            issue=SyncIssue("invalid_pixels", "decoded draft pixels are inconsistent"),
        )
    return DraftAppendPlan(
        group_uuid=group_uuid,
        layer_name=f"Generated {draft_id[:8]}",
        x=x,
        y=y,
        width=width,
        height=height,
        pixels_bgra=rgba_to_bgra(rgba),
        draft_id=draft_id,
        panel_id=panel_id,
        export_layer_id=export_layer_id,
    )


def verify_attached_draft(working_map: WorkingMapV1, draft_id: str) -> Optional[LayerRecord]:
    for record in working_map.layers:
        if record.draft_id == draft_id:
            return record
    return None


def generated_drafts_group(
    working_map: WorkingMapV1, export_layers: Sequence[VerifiedLayer]
) -> Optional[str]:
    """Find the working group that maps the generated-drafts role group."""

    role_ids = {
        layer.export_id
        for layer in export_layers
        if layer.kind == "group" and layer.role == "generated_drafts"
    }
    for record in working_map.layers:
        if record.kind != "group" or record.export_layer_id is None:
            continue
        try:
            export_id = UUID(record.export_layer_id)
        except ValueError:
            continue
        if export_id in role_ids:
            return record.node_uuid
    return None


__all__ = [
    "DraftAppendPlan",
    "NativeLayer",
    "SyncIssue",
    "SyncPlan",
    "generated_drafts_group",
    "plan_draft_append",
    "plan_sync",
    "png_dimensions",
    "rgba_to_bgra",
    "verify_attached_draft",
]
