"""Concept candidate comparison and additive reference reimport tests."""

from __future__ import annotations

import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "krita"))

from nemugraph.concept_actions import (  # noqa: E402
    BoardSheet,
    ConceptBoardAnnotation,
    build_snapshot_request,
    compare_candidates,
    decode_board_annotation,
    encode_board_annotation,
    plan_reference_reimport,
)
from nemugraph.concept_workflow import ConceptWorkflow  # noqa: E402


def test_candidate_comparison_preserves_exact_refs() -> None:
    candidate = {
        "alternative_key": str(uuid4()),
        "candidate": {"id": str(uuid4()), "version": 1},
        "variant": {"id": str(uuid4()), "version": 1},
        "label": "A",
        "description": "Long collar",
        "sheets": [
            {
                "kind": "costume",
                "asset": {"id": str(uuid4()), "version": 1},
                "blob_id": str(uuid4()),
                "sha256": "1" * 64,
                "tag_id": str(uuid4()),
            }
        ],
    }
    rows = compare_candidates({"candidates": [candidate]})
    assert len(rows) == 1
    assert rows[0]["candidate_id"] == candidate["candidate"]["id"]
    assert rows[0]["sheets"][0]["sha256"] == "1" * 64


def test_reimport_is_additive_and_never_overwrites() -> None:
    asset_id = str(uuid4())
    board = ConceptBoardAnnotation(
        board_id=str(uuid4()),
        project_id=str(uuid4()),
        entry_id=None,
        sheets=(
            BoardSheet(
                kind="costume",
                asset_id=asset_id,
                asset_version=1,
                node_uuid=str(uuid4()),
                tag_id=str(uuid4()),
            ),
        ),
    )
    duplicate = plan_reference_reimport(
        board,
        asset_id=asset_id,
        asset_version=1,
        width=2,
        height=2,
        rgba=b"\x00" * 16,
        canvas_width=100,
        canvas_height=100,
    )
    assert not duplicate.can_import
    assert duplicate.issue is not None
    assert duplicate.issue.code == "already_imported"

    fresh = plan_reference_reimport(
        board,
        asset_id=str(uuid4()),
        asset_version=2,
        width=2,
        height=2,
        rgba=bytes([1, 2, 3, 255]) * 4,
        canvas_width=100,
        canvas_height=100,
    )
    assert fresh.can_import
    assert fresh.pixels_bgra[:4] == bytes([3, 2, 1, 255])


def test_snapshot_request_has_exact_scope() -> None:
    command_id = str(uuid4())
    request = build_snapshot_request(
        command_id=command_id,
        project_id=str(uuid4()),
        chapter_id=str(uuid4()),
        run_id=str(uuid4()),
        round_number=1,
        expected_head=str(uuid4()),
        snapshot_id=str(uuid4()),
        sheets=[
            {
                "alternative_key": str(uuid4()),
                "sheet_kind": "costume",
                "asset_id": str(uuid4()),
                "asset_version": 1,
            }
        ],
    )
    assert request["kind"] == "concept_snapshot"
    assert request["command_id"] == command_id
    assert request["round"] == 1


class FakeBoardHost:
    def __init__(self):
        self.added = []
        self.annotations = []

    def canvas_width(self, document):
        return 100

    def canvas_height(self, document):
        return 100

    def add_layer(self, document, **kwargs):
        self.added.append(kwargs)
        return str(uuid4())

    def write_annotation(self, document, data):
        self.annotations.append(data)


def test_board_annotation_round_trip_and_additive_reimport() -> None:
    root = str(uuid4())
    board = ConceptBoardAnnotation(
        board_id=str(uuid4()),
        project_id=str(uuid4()),
        entry_id=None,
        root_uuid=root,
    )
    encoded = encode_board_annotation(board)
    assert decode_board_annotation(encoded) == board

    host = FakeBoardHost()
    workflow = ConceptWorkflow(host)
    asset_id = str(uuid4())
    updated, plan = workflow.reimport_reference(
        object(),
        board,
        asset_id=asset_id,
        asset_version=1,
        width=2,
        height=2,
        rgba=bytes([10, 20, 30, 255]) * 4,
    )
    assert plan.can_import
    assert len(updated.sheets) == 1
    assert host.added[0]["pixels_bgra"][:4] == bytes([30, 20, 10, 255])
    assert host.annotations

    again, repeated = workflow.reimport_reference(
        object(),
        updated,
        asset_id=asset_id,
        asset_version=1,
        width=2,
        height=2,
        rgba=bytes([10, 20, 30, 255]) * 4,
    )
    assert not repeated.can_import
    assert repeated.issue is not None
    assert repeated.issue.code == "already_imported"
    assert len(host.added) == 1
    assert again is updated
