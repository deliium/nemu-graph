"""Explicit concept-sheet reimport that never overwrites artist layers."""

from __future__ import annotations

from typing import Any, Tuple
from uuid import uuid4

from .concept_actions import (
    BoardSheet,
    ConceptBoardAnnotation,
    ReferenceReimportPlan,
    encode_board_annotation,
    plan_reference_reimport,
)


class ConceptWorkflowError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ConceptWorkflow:
    def __init__(self, host: Any) -> None:
        self._host = host

    def open_sheet(self, path: str, board: ConceptBoardAnnotation):
        """Open a verified concept PNG as a new editable board and annotate it."""
        document = self._host.open(path)
        self._host.write_annotation(document, encode_board_annotation(board))
        return document

    def reimport_reference(
        self,
        document: Any,
        board: ConceptBoardAnnotation,
        *,
        asset_id: str,
        asset_version: int,
        width: int,
        height: int,
        rgba: bytes,
    ) -> Tuple[ConceptBoardAnnotation, ReferenceReimportPlan]:
        plan = plan_reference_reimport(
            board,
            asset_id=asset_id,
            asset_version=asset_version,
            width=width,
            height=height,
            rgba=rgba,
            canvas_width=int(getattr(self._host, "canvas_width", lambda _doc: 65535)(document)),
            canvas_height=int(getattr(self._host, "canvas_height", lambda _doc: 65535)(document)),
        )
        if not plan.can_import:
            return board, plan
        if board.root_uuid is None:
            raise ConceptWorkflowError("root_missing", "concept board root is not mapped")
        node_uuid = self._host.add_layer(
            document,
            group_uuid=board.root_uuid,
            name=plan.layer_name,
            x=0,
            y=0,
            width=plan.width,
            height=plan.height,
            pixels_bgra=plan.pixels_bgra,
        )
        updated = ConceptBoardAnnotation(
            board_id=board.board_id,
            project_id=board.project_id,
            entry_id=board.entry_id,
            sheets=board.sheets
            + (
                BoardSheet(
                    kind="approved_reference",
                    asset_id=asset_id,
                    asset_version=asset_version,
                    node_uuid=node_uuid,
                    tag_id=str(uuid4()),
                ),
            ),
            root_uuid=board.root_uuid,
        )
        self._host.write_annotation(document, encode_board_annotation(updated))
        return updated, plan


__all__ = ["ConceptWorkflow", "ConceptWorkflowError"]
