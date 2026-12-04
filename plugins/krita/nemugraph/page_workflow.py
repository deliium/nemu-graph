"""Explicit artist actions that combine pure plans with a host adapter."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Protocol, Tuple
from uuid import uuid4

from .ora import HostNode, VerifiedOra, bind_imported_nodes
from .page_actions import (
    DraftAppendPlan,
    NativeLayer,
    SyncPlan,
    generated_drafts_group,
    plan_draft_append,
    plan_sync,
)
from .working_map import LayerRecord, WorkingMapV1, encode_working_map, with_pending


class PageWorkflowError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class HostPort(Protocol):
    def inspect(self, document: Any) -> Any: ...

    def write_annotation(self, document: Any, data: bytes) -> None: ...

    def open(self, path: str) -> Any: ...

    def select(self, document: Any, node_uuid: str) -> str: ...

    def add_layer(
        self,
        document: Any,
        *,
        group_uuid: str,
        name: str,
        x: int,
        y: int,
        width: int,
        height: int,
        pixels_bgra: bytes,
    ) -> str: ...

    def add_group(self, document: Any, *, name: str, above_uuid: Optional[str] = None) -> str: ...


@dataclass(frozen=True)
class PanelSelection:
    status: str
    choices: Tuple[LayerRecord, ...] = ()
    selected: Optional[str] = None
    issue: Optional[str] = None


class PageWorkflow:
    def __init__(self, host: HostPort, controller: Optional[Any] = None) -> None:
        self._host = host
        self._controller = controller

    def import_page(
        self,
        verified: VerifiedOra,
        *,
        marked_path: str,
        document_id: str,
        project_id: str,
        page_id: str,
        creative_revision_id: str,
        structural_manifest_id: str,
        structural_page_id: str,
        export_id: str,
        panel_bindings: Optional[dict[str, str]] = None,
    ) -> Tuple[Any, WorkingMapV1]:
        document = self._host.open(marked_path)
        info = self._host.inspect(document)
        nodes = [
            HostNode(
                uuid=node.uuid,
                name=node.name,
                kind=node.kind,
                parent_uuid=node.parent_uuid,
            )
            for node in getattr(info, "nodes", ())
        ]
        result = bind_imported_nodes(verified, nodes)
        by_export = {layer.export_id: layer for layer in verified.layers}
        layers = []
        for binding in result.bindings:
            layer = by_export[binding.export_id]
            creative_panel_id = None
            if layer.panel_id is not None and panel_bindings is not None:
                creative_panel_id = panel_bindings.get(str(layer.panel_id))
            layers.append(
                LayerRecord(
                    tag_id=str(uuid4()),
                    node_uuid=binding.native_uuid,
                    export_layer_id=str(binding.export_id),
                    creative_panel_id=creative_panel_id,
                    owner=layer.owner,
                    kind=layer.kind,
                    parent_uuid=binding.parent_native_uuid,
                    display_label=binding.name,
                )
            )
        working_map = WorkingMapV1(
            document_id=document_id,
            project_id=project_id,
            page_id=page_id,
            creative_revision_id=creative_revision_id,
            structural_manifest_id=structural_manifest_id,
            structural_page_id=structural_page_id,
            export_id=export_id,
            canvas_width=verified.width,
            canvas_height=verified.height,
            layers=tuple(layers),
        )
        self._host.write_annotation(document, encode_working_map(working_map))
        return document, working_map

    def select_panel(
        self,
        document: Any,
        working_map: WorkingMapV1,
        panel_id: str,
    ) -> PanelSelection:
        choices = tuple(
            record for record in working_map.layers if record.creative_panel_id == panel_id
        )
        if not choices:
            return PanelSelection(status="unbound")
        if len(choices) == 1:
            try:
                self._host.select(document, choices[0].node_uuid)
            except Exception:
                return PanelSelection(status="manual", choices=choices, issue="selection_failed")
            return PanelSelection(status="selected", choices=choices, selected=choices[0].node_uuid)
        return PanelSelection(status="choose", choices=choices)

    def sync_page(
        self,
        document: Any,
        working_map: WorkingMapV1,
        *,
        expected_head: str,
        current_head: str,
        artist_save_id: str,
        previous_artist_save_id: Optional[str],
        document_path: str,
        modified: bool,
    ) -> SyncPlan:
        info = self._host.inspect(document)
        native = [
            NativeLayer(
                uuid=node.uuid,
                name=node.name,
                kind=node.kind,
                parent_uuid=node.parent_uuid,
                visible=node.visible,
            )
            for node in getattr(info, "nodes", ())
        ]
        plan = plan_sync(
            working_map,
            native,
            document_path=document_path,
            modified=modified,
            expected_head=expected_head,
            current_head=current_head,
            artist_save_id=artist_save_id,
            previous_artist_save_id=previous_artist_save_id,
        )
        if not plan.can_sync or plan.request is None:
            return plan
        command = dict(plan.request)
        command["kind"] = "page_sync"
        command["command_id"] = artist_save_id
        pending = with_pending(
            working_map,
            artist_save_id=artist_save_id,
            pending_command_id=artist_save_id,
        )
        self._host.write_annotation(document, encode_working_map(pending))
        if self._controller is not None:
            submit = getattr(self._controller, "submit", None)
            if submit is not None:
                submit(command)
            else:
                self._controller.reserve(command)
                self._controller.execute(command)
        return plan

    def ensure_generated_group(
        self,
        document: Any,
        working_map: WorkingMapV1,
        verified_layers: Any,
    ) -> Tuple[WorkingMapV1, str]:
        existing = generated_drafts_group(working_map, verified_layers)
        if existing is not None:
            return working_map, existing
        paper_export = next(
            (
                str(layer.export_id)
                for layer in verified_layers
                if layer.kind == "group" and layer.role == "paper"
            ),
            None,
        )
        above = next(
            (
                record.node_uuid
                for record in working_map.layers
                if record.kind == "group" and record.export_layer_id == paper_export
            ),
            None,
        )
        node_uuid = self._host.add_group(document, name="Generated Drafts", above_uuid=above)
        record = LayerRecord(
            tag_id=str(uuid4()),
            node_uuid=node_uuid,
            owner="generated",
            kind="group",
            display_label="Generated Drafts",
        )
        updated = WorkingMapV1(
            document_id=working_map.document_id,
            project_id=working_map.project_id,
            page_id=working_map.page_id,
            creative_revision_id=working_map.creative_revision_id,
            structural_manifest_id=working_map.structural_manifest_id,
            structural_page_id=working_map.structural_page_id,
            export_id=working_map.export_id,
            canvas_width=working_map.canvas_width,
            canvas_height=working_map.canvas_height,
            artist_save_id=working_map.artist_save_id,
            pending_command_id=working_map.pending_command_id,
            layers=working_map.layers + (record,),
        )
        self._host.write_annotation(document, encode_working_map(updated))
        return updated, node_uuid

    def append_generated_draft(
        self,
        document: Any,
        working_map: WorkingMapV1,
        *,
        group_uuid: str,
        draft_id: str,
        panel_id: str,
        export_layer_id: str,
        png: bytes,
        x: int,
        y: int,
        rgba: bytes,
    ) -> Tuple[WorkingMapV1, DraftAppendPlan]:
        plan = plan_draft_append(
            working_map=working_map,
            group_uuid=group_uuid,
            draft_id=draft_id,
            panel_id=panel_id,
            export_layer_id=export_layer_id,
            png=png,
            x=x,
            y=y,
            rgba=rgba,
        )
        if not plan.can_append:
            return working_map, plan
        node_uuid = self._host.add_layer(
            document,
            group_uuid=group_uuid,
            name=plan.layer_name,
            x=plan.x,
            y=plan.y,
            width=plan.width,
            height=plan.height,
            pixels_bgra=plan.pixels_bgra,
        )
        record = LayerRecord(
            tag_id=str(uuid4()),
            node_uuid=node_uuid,
            export_layer_id=export_layer_id,
            draft_id=draft_id,
            creative_panel_id=panel_id,
            owner="generated",
            kind="layer",
            parent_uuid=group_uuid,
            display_label=plan.layer_name,
        )
        updated = WorkingMapV1(
            document_id=working_map.document_id,
            project_id=working_map.project_id,
            page_id=working_map.page_id,
            creative_revision_id=working_map.creative_revision_id,
            structural_manifest_id=working_map.structural_manifest_id,
            structural_page_id=working_map.structural_page_id,
            export_id=working_map.export_id,
            canvas_width=working_map.canvas_width,
            canvas_height=working_map.canvas_height,
            artist_save_id=working_map.artist_save_id,
            pending_command_id=working_map.pending_command_id,
            layers=working_map.layers + (record,),
        )
        self._host.write_annotation(document, encode_working_map(updated))
        return updated, plan


__all__ = ["HostPort", "PageWorkflow", "PageWorkflowError"]
