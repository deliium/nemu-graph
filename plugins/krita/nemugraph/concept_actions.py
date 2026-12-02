"""Pure planning for editable concept sheets and explicit reimport decisions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .page_actions import SyncIssue, rgba_to_bgra


@dataclass(frozen=True)
class BoardSheet:
    kind: str
    asset_id: str
    asset_version: int
    node_uuid: str
    tag_id: str


@dataclass(frozen=True)
class ConceptBoardAnnotation:
    board_id: str
    project_id: str
    entry_id: Optional[str]
    sheets: Tuple[BoardSheet, ...] = ()
    root_uuid: Optional[str] = None


@dataclass(frozen=True)
class ReferenceReimportPlan:
    issue: Optional[SyncIssue]
    layer_name: str = ""
    width: int = 0
    height: int = 0
    pixels_bgra: bytes = b""
    asset_id: str = ""
    asset_version: int = 0

    @property
    def can_import(self) -> bool:
        return self.issue is None


def plan_reference_reimport(
    board: ConceptBoardAnnotation,
    *,
    asset_id: str,
    asset_version: int,
    width: int,
    height: int,
    rgba: bytes,
    canvas_width: int,
    canvas_height: int,
) -> ReferenceReimportPlan:
    for sheet in board.sheets:
        if sheet.asset_id == asset_id and sheet.asset_version == asset_version:
            return ReferenceReimportPlan(
                issue=SyncIssue("already_imported", "this approved reference is already present"),
                asset_id=asset_id,
                asset_version=asset_version,
            )
    if width <= 0 or height <= 0 or width > canvas_width or height > canvas_height:
        return ReferenceReimportPlan(
            issue=SyncIssue("size_mismatch", "approved reference does not fit the board"),
            asset_id=asset_id,
            asset_version=asset_version,
        )
    if len(rgba) != width * height * 4:
        return ReferenceReimportPlan(
            issue=SyncIssue("invalid_pixels", "approved reference pixels are inconsistent"),
            asset_id=asset_id,
            asset_version=asset_version,
        )
    return ReferenceReimportPlan(
        issue=None,
        layer_name=f"Approved reference {asset_id[:8]} v{asset_version}",
        width=width,
        height=height,
        pixels_bgra=rgba_to_bgra(rgba),
        asset_id=asset_id,
        asset_version=asset_version,
    )


def build_snapshot_request(
    *,
    command_id: str,
    project_id: str,
    chapter_id: str,
    run_id: str,
    round_number: int,
    expected_head: str,
    snapshot_id: str,
    sheets: Sequence[Dict[str, object]],
) -> Dict[str, object]:
    return {
        "kind": "concept_snapshot",
        "command_id": command_id,
        "expected_head": expected_head,
        "chapter_id": chapter_id,
        "run_id": run_id,
        "round": round_number,
        "snapshot_id": snapshot_id,
        "sheets": list(sheets),
    }


def compare_candidates(exchange: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Project concept candidates with exact refs, versions and sheet refs."""

    candidates = exchange.get("candidates")
    if not isinstance(candidates, list):
        return []
    rows: List[Dict[str, Any]] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        sheets = candidate.get("sheets")
        rows.append(
            {
                "alternative_key": candidate.get("alternative_key"),
                "candidate_id": candidate.get("candidate", {}).get("id"),
                "candidate_version": candidate.get("candidate", {}).get("version"),
                "variant_id": candidate.get("variant", {}).get("id"),
                "variant_version": candidate.get("variant", {}).get("version"),
                "label": candidate.get("label"),
                "description": candidate.get("description"),
                "sheets": [
                    {
                        "kind": sheet.get("kind"),
                        "asset_id": sheet.get("asset", {}).get("id"),
                        "asset_version": sheet.get("asset", {}).get("version"),
                        "blob_id": sheet.get("blob_id"),
                        "sha256": sheet.get("sha256"),
                        "tag_id": sheet.get("tag_id"),
                    }
                    for sheet in sheets
                    if isinstance(sheet, dict)
                ]
                if isinstance(sheets, list)
                else [],
            }
        )
    return rows


BOARD_ANNOTATION_KEY = "nemugraph-concept-board-v1"
MAX_BOARD_BYTES = 512 * 1024


def encode_board_annotation(board: ConceptBoardAnnotation) -> bytes:
    payload = {
        "schema_version": 1,
        "board_id": board.board_id,
        "project_id": board.project_id,
        "entry_id": board.entry_id,
        "root_uuid": board.root_uuid,
        "sheets": [
            {
                "kind": sheet.kind,
                "asset_id": sheet.asset_id,
                "asset_version": sheet.asset_version,
                "node_uuid": sheet.node_uuid,
                "tag_id": sheet.tag_id,
            }
            for sheet in board.sheets
        ],
    }
    import json

    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )


def decode_board_annotation(data: bytes) -> ConceptBoardAnnotation:
    if not 0 < len(data) <= MAX_BOARD_BYTES:
        raise SyncIssue("invalid_board", "concept board annotation is invalid")
    import json

    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise SyncIssue("invalid_board", "concept board annotation is invalid") from None
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise SyncIssue("invalid_board", "concept board annotation version is unsupported")
    raw_sheets = payload.get("sheets")
    if not isinstance(raw_sheets, list):
        raise SyncIssue("invalid_board", "concept board annotation is invalid")
    sheets = []
    for item in raw_sheets:
        if not isinstance(item, dict):
            raise SyncIssue("invalid_board", "concept board sheet is invalid")
        try:
            version = int(item.get("asset_version"))
        except (TypeError, ValueError):
            raise SyncIssue("invalid_board", "concept board sheet version is invalid") from None
        sheets.append(
            BoardSheet(
                kind=str(item.get("kind", "")),
                asset_id=str(item.get("asset_id", "")),
                asset_version=version,
                node_uuid=str(item.get("node_uuid", "")),
                tag_id=str(item.get("tag_id", "")),
            )
        )
    return ConceptBoardAnnotation(
        board_id=str(payload.get("board_id", "")),
        project_id=str(payload.get("project_id", "")),
        entry_id=payload.get("entry_id"),
        sheets=tuple(sheets),
        root_uuid=payload.get("root_uuid"),
    )


def decision_command(
    *,
    command_id: str,
    run_id: str,
    interrupt_id: str,
    review_id: str,
    expected_head: str,
    expected_entry: Optional[Dict[str, object]],
    candidate_id: str,
    candidate_version: int,
    action: str,
    note: Optional[str],
) -> Dict[str, object]:
    return {
        "kind": "concept_decision",
        "command_id": command_id,
        "run_id": run_id,
        "interrupt_id": interrupt_id,
        "review_id": review_id,
        "expected_head": expected_head,
        "expected_entry": expected_entry,
        "candidate_id": candidate_id,
        "candidate_version": candidate_version,
        "action": action,
        "note": note,
    }


__all__ = [
    "BoardSheet",
    "ConceptBoardAnnotation",
    "ReferenceReimportPlan",
    "build_snapshot_request",
    "compare_candidates",
    "decision_command",
    "plan_reference_reimport",
]
