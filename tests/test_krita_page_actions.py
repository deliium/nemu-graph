"""Sync planning and additive generated-draft tests."""

from __future__ import annotations

import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "krita"))

from nemugraph.ora import VerifiedLayer  # noqa: E402
from nemugraph.page_actions import (  # noqa: E402
    NativeLayer,
    generated_drafts_group,
    plan_draft_append,
    plan_sync,
    rgba_to_bgra,
)
from nemugraph.page_workflow import PageWorkflow  # noqa: E402
from nemugraph.working_map import LayerRecord, WorkingMapV1  # noqa: E402

HEAD = str(uuid4())
SAVE = str(uuid4())


def _working_map() -> WorkingMapV1:
    group = str(uuid4())
    leaf = str(uuid4())
    return WorkingMapV1(
        document_id=str(uuid4()),
        project_id=str(uuid4()),
        page_id=str(uuid4()),
        creative_revision_id=HEAD,
        structural_manifest_id="1" * 64,
        structural_page_id=str(uuid4()),
        export_id="2" * 64,
        canvas_width=100,
        canvas_height=100,
        artist_save_id=None,
        layers=(
            LayerRecord(
                tag_id=group,
                node_uuid=group,
                export_layer_id=str(uuid4()),
                creative_panel_id=str(uuid4()),
                owner="artist",
                kind="group",
                display_label="Panel",
            ),
            LayerRecord(
                tag_id=leaf,
                node_uuid=leaf,
                creative_panel_id=str(uuid4()),
                owner="artist",
                kind="layer",
                parent_uuid=group,
                display_label="Ink",
            ),
        ),
    )


def _native(working_map: WorkingMapV1) -> list:
    return [
        NativeLayer(
            uuid=record.node_uuid,
            name=record.display_label,
            kind=record.kind,
            parent_uuid=record.parent_uuid,
        )
        for record in working_map.layers
    ]


def test_clean_mapping_builds_a_sync_request() -> None:
    working_map = _working_map()
    plan = plan_sync(
        working_map,
        _native(working_map),
        document_path="krita/page.kra",
        modified=False,
        expected_head=HEAD,
        current_head=HEAD,
        artist_save_id=SAVE,
        previous_artist_save_id=None,
    )
    assert plan.can_sync
    assert plan.request is not None
    assert len(plan.request["layers"]) == 2
    assert plan.request["path"] == "krita/page.kra"


def test_dirty_renamed_removed_and_moved_are_reported() -> None:
    working_map = _working_map()
    native = _native(working_map)
    dirty = plan_sync(
        working_map,
        native,
        document_path="krita/page.kra",
        modified=True,
        expected_head=HEAD,
        current_head=HEAD,
        artist_save_id=SAVE,
        previous_artist_save_id=None,
    )
    assert not dirty.can_sync
    assert any(issue.code == "dirty_document" for issue in dirty.issues)

    renamed_native = list(native)
    renamed_native[1] = NativeLayer(
        uuid=renamed_native[1].uuid,
        name="Ink revised",
        kind="layer",
        parent_uuid=renamed_native[1].parent_uuid,
    )
    renamed = plan_sync(
        working_map,
        renamed_native,
        document_path="krita/page.kra",
        modified=False,
        expected_head=HEAD,
        current_head=HEAD,
        artist_save_id=SAVE,
        previous_artist_save_id=None,
    )
    assert renamed.can_sync
    assert renamed.renamed

    removed = plan_sync(
        working_map,
        native[:1],
        document_path="krita/page.kra",
        modified=False,
        expected_head=HEAD,
        current_head=HEAD,
        artist_save_id=SAVE,
        previous_artist_save_id=None,
    )
    assert not removed.can_sync
    assert any(issue.code == "removed_layers" for issue in removed.issues)

    moved_native = list(native)
    moved_native[1] = NativeLayer(
        uuid=moved_native[1].uuid,
        name=moved_native[1].name,
        kind="layer",
        parent_uuid=None,
    )
    moved = plan_sync(
        working_map,
        moved_native,
        document_path="krita/page.kra",
        modified=False,
        expected_head=HEAD,
        current_head=HEAD,
        artist_save_id=SAVE,
        previous_artist_save_id=None,
    )
    assert not moved.can_sync
    assert any(issue.code == "moved_layers" for issue in moved.issues)


def test_draft_append_converts_rgba_to_bgra_and_bounds() -> None:
    working_map = _working_map()
    group = working_map.layers[0]
    export_group = uuid4()
    recorded = LayerRecord(
        tag_id=group.tag_id,
        node_uuid=group.node_uuid,
        export_layer_id=str(export_group),
        creative_panel_id=group.creative_panel_id,
        owner="generated",
        kind="group",
        display_label="Generated Drafts",
    )
    mapped = WorkingMapV1(
        document_id=working_map.document_id,
        project_id=working_map.project_id,
        page_id=working_map.page_id,
        creative_revision_id=working_map.creative_revision_id,
        structural_manifest_id=working_map.structural_manifest_id,
        structural_page_id=working_map.structural_page_id,
        export_id=working_map.export_id,
        canvas_width=working_map.canvas_width,
        canvas_height=working_map.canvas_height,
        layers=(recorded, working_map.layers[1]),
    )
    role = VerifiedLayer(
        export_id=export_group,
        parent_id=None,
        kind="group",
        name="Generated Drafts",
        visible=True,
        x=0,
        y=0,
        png=None,
        role="generated_drafts",
        owner="generated",
        panel_id=None,
    )
    assert generated_drafts_group(mapped, [role]) == group.node_uuid
    rgba = bytes([1, 2, 3, 4]) * (2 * 2)
    png_header = (
        b"\x89PNG\r\n\x1a\n"
        + (13).to_bytes(4, "big")
        + b"IHDR"
        + (2).to_bytes(4, "big")
        + (2).to_bytes(4, "big")
        + b"\x08\x06\x00\x00\x00"
    )
    plan = plan_draft_append(
        working_map=mapped,
        group_uuid=group.node_uuid,
        draft_id=str(uuid4()),
        panel_id=str(uuid4()),
        export_layer_id=str(uuid4()),
        png=png_header,
        x=3,
        y=4,
        rgba=rgba,
    )
    assert plan.can_append
    assert plan.pixels_bgra[:4] == bytes([3, 2, 1, 4])
    assert (plan.x, plan.y, plan.width, plan.height) == (3, 4, 2, 2)

    outside = plan_draft_append(
        working_map=mapped,
        group_uuid=group.node_uuid,
        draft_id=str(uuid4()),
        panel_id=str(uuid4()),
        export_layer_id=str(uuid4()),
        png=png_header,
        x=99,
        y=99,
        rgba=rgba,
    )
    assert not outside.can_append
    assert outside.issue is not None
    assert outside.issue.code == "layer_out_of_bounds"

    assert rgba_to_bgra(bytes([9, 8, 7, 6])) == bytes([7, 8, 9, 6])


class FakeHost:
    def __init__(self, working_map):
        self._map = working_map
        self.annotations = []
        self.layers = []
        self.added = []

    def inspect(self, document):
        from types import SimpleNamespace

        return SimpleNamespace(
            nodes=[
                SimpleNamespace(
                    uuid=record.node_uuid,
                    name=record.display_label,
                    kind=record.kind,
                    parent_uuid=record.parent_uuid,
                    visible=True,
                )
                for record in self._map.layers
            ]
        )

    def write_annotation(self, document, data):
        self.annotations.append(data)

    def add_layer(self, document, **kwargs):
        self.added.append(kwargs)
        return str(uuid4())


class FakeController:
    def __init__(self):
        self.commands = []

    def reserve(self, command):
        self.commands.append(("reserve", command))

    def execute(self, command):
        self.commands.append(("execute", command))


def test_page_workflow_writes_pending_and_appends_additively() -> None:
    working_map = _working_map()
    host = FakeHost(working_map)
    controller = FakeController()
    workflow = PageWorkflow(host, controller)
    plan = workflow.sync_page(
        object(),
        working_map,
        expected_head=HEAD,
        current_head=HEAD,
        artist_save_id=SAVE,
        previous_artist_save_id=None,
        document_path="krita/page.kra",
        modified=False,
    )
    assert plan.can_sync
    assert host.annotations
    assert [item[0] for item in controller.commands] == ["reserve", "execute"]
    assert controller.commands[0][1]["kind"] == "page_sync"

    group = working_map.layers[0]
    rgba = bytes([1, 2, 3, 255]) * 4
    png_header = (
        b"\x89PNG\r\n\x1a\n"
        + (13).to_bytes(4, "big")
        + b"IHDR"
        + (2).to_bytes(4, "big")
        + (2).to_bytes(4, "big")
        + b"\x08\x06\x00\x00\x00"
    )
    updated, append = workflow.append_generated_draft(
        object(),
        working_map,
        group_uuid=group.node_uuid,
        draft_id=str(uuid4()),
        panel_id=str(uuid4()),
        export_layer_id=str(uuid4()),
        png=png_header,
        x=0,
        y=0,
        rgba=rgba,
    )
    assert append.can_append
    assert len(updated.layers) == len(working_map.layers) + 1
    assert updated.layers[-1].owner == "generated"
    assert host.added[0]["pixels_bgra"][:4] == bytes([3, 2, 1, 255])


def test_dirty_page_workflow_never_writes_or_dispatches() -> None:
    working_map = _working_map()
    host = FakeHost(working_map)
    controller = FakeController()
    workflow = PageWorkflow(host, controller)
    plan = workflow.sync_page(
        object(),
        working_map,
        expected_head=HEAD,
        current_head=HEAD,
        artist_save_id=SAVE,
        previous_artist_save_id=None,
        document_path="krita/page.kra",
        modified=True,
    )
    assert not plan.can_sync
    assert not host.annotations
    assert not controller.commands


class SubmitController:
    def __init__(self):
        self.commands = []

    def submit(self, command):
        self.commands.append(command)


def test_page_workflow_uses_one_submit_path_after_writing_pending() -> None:
    working_map = _working_map()
    host = FakeHost(working_map)
    controller = SubmitController()
    workflow = PageWorkflow(host, controller)
    plan = workflow.sync_page(
        object(),
        working_map,
        expected_head=HEAD,
        current_head=HEAD,
        artist_save_id=SAVE,
        previous_artist_save_id=None,
        document_path="krita/page.kra",
        modified=False,
    )
    assert plan.can_sync
    assert len(host.annotations) == 1
    assert len(controller.commands) == 1
    assert controller.commands[0]["command_id"] == SAVE
    assert controller.commands[0]["kind"] == "page_sync"
