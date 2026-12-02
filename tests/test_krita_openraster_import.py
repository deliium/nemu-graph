"""Real-export OpenRaster verification and native-ID binding tests."""

from __future__ import annotations

import hashlib
import io
import sys
import zipfile
from pathlib import Path
from uuid import UUID, uuid5

import pytest
from local_api_support import publish_api_fixture

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "krita"))

from nemugraph.ora import (  # noqa: E402
    HostNode,
    ImportExpectation,
    OraImportError,
    bind_imported_nodes,
    marker_for,
    prepare_marked_ora,
    verify_ora,
)
from nemugraph.page_workflow import PageWorkflow  # noqa: E402
from nemugraph.working_map import LayerRecord, WorkingMapV1, decode_working_map  # noqa: E402

from nemu_graph.repositories.page_exports import PageExportRepository  # noqa: E402
from nemu_graph.repositories.structural_exports import (  # noqa: E402
    StructuralExportRepository,
)
from nemu_graph.transport.page_export_runtime import export_pages  # noqa: E402


def _page_artifacts(fixture):
    structural = StructuralExportRepository(fixture.workspace)
    manifest = structural.read_manifest(fixture.structural_manifest_id)
    page_number = next(
        page.page_number for page in manifest.pages if page.page_id == fixture.structural_page_id
    )
    result = export_pages(
        fixture.workspace.root,
        structural_manifest_id=fixture.structural_manifest_id,
        inputs_path="scripts/page-export.json",
        page_number=page_number,
    )
    repository = PageExportRepository(fixture.workspace)
    export, _ = repository.read_verified(result.export_id)
    page = export.pages[0]
    ora_member = next(member for member in page.members if member.kind == "ora")
    layers_member = next(member for member in page.members if member.kind == "layers")
    ora_bytes = repository.read_member(page.page_id, ora_member)
    layer_map = repository.read_page_map(page.page_id, layers_member)
    return page, ora_bytes, layer_map


def test_verified_ora_matches_sidecar_and_binds_native_nodes(tmp_path: Path) -> None:
    fixture = publish_api_fixture(tmp_path)
    page, ora_bytes, layer_map = _page_artifacts(fixture)
    expectation = ImportExpectation(
        sha256=hashlib.sha256(ora_bytes).hexdigest(),
        size_bytes=len(ora_bytes),
        page_id=page.page_id,
    )
    verified = verify_ora(ora_bytes, expectation, layer_map.model_dump(mode="json"))
    assert verified.width > 0 and verified.height > 0
    assert verified.sha256 == expectation.sha256
    roles = {layer.role for layer in verified.layers if layer.kind == "group"}
    assert {"panel_borders", "structural_guides", "paper"} <= roles
    assert any(layer.kind == "layer" for layer in verified.layers)

    marked = prepare_marked_ora(ora_bytes, verified)
    with zipfile.ZipFile(io.BytesIO(marked)) as archive:
        stack = archive.read("stack.xml").decode("utf-8")
    assert "NEMU-IMPORT:" in stack
    assert stack.count("NEMU-IMPORT:") == len(verified.layers) * 1
    assert "Paper [" not in stack

    nodes = []
    native: dict[UUID, str] = {}
    for layer in verified.layers:
        node_uuid = str(uuid5(UUID(int=1), str(layer.export_id)))
        parent = None if layer.parent_id is None else native[layer.parent_id]
        native[layer.export_id] = node_uuid
        nodes.append(
            HostNode(
                uuid=node_uuid,
                name=marker_for(layer.export_id),
                kind="group" if layer.kind == "group" else "layer",
                parent_uuid=parent,
            )
        )
    result = bind_imported_nodes(verified, nodes)
    assert len(result.bindings) == len(verified.layers)
    assert result.display_names


def test_tampered_digest_page_and_markers_fail_closed(tmp_path: Path) -> None:
    fixture = publish_api_fixture(tmp_path)
    page, ora_bytes, layer_map = _page_artifacts(fixture)
    good = ImportExpectation(
        sha256=hashlib.sha256(ora_bytes).hexdigest(),
        size_bytes=len(ora_bytes),
        page_id=page.page_id,
    )
    verified = verify_ora(ora_bytes, good, layer_map.model_dump(mode="json"))
    with pytest.raises(OraImportError) as digest:
        verify_ora(
            ora_bytes,
            ImportExpectation(sha256="0" * 64, size_bytes=len(ora_bytes), page_id=page.page_id),
            layer_map.model_dump(mode="json"),
        )
    assert digest.value.code == "digest_mismatch"

    with pytest.raises(OraImportError) as page_error:
        verify_ora(
            ora_bytes,
            ImportExpectation(
                sha256=good.sha256,
                size_bytes=good.size_bytes,
                page_id=UUID("00000000-0000-4000-8000-000000000000"),
            ),
            layer_map.model_dump(mode="json"),
        )
    assert page_error.value.code == "page_mismatch"

    nodes = [
        HostNode(
            uuid=str(uuid5(UUID(int=2), str(layer.export_id))),
            name=marker_for(layer.export_id),
            kind="group" if layer.kind == "group" else "layer",
            parent_uuid=None,
        )
        for layer in verified.layers
        if layer.parent_id is None
    ]
    with pytest.raises(OraImportError) as marker_error:
        bind_imported_nodes(verified, nodes)
    assert marker_error.value.code == "marker_mismatch"

    garbage = b"not a zip"
    garbage_map = dict(layer_map.model_dump(mode="json"))
    garbage_map["ora_sha256"] = hashlib.sha256(garbage).hexdigest()
    with pytest.raises(OraImportError) as archive_error:
        verify_ora(
            garbage,
            ImportExpectation(
                sha256=hashlib.sha256(garbage).hexdigest(),
                size_bytes=len(garbage),
                page_id=page.page_id,
            ),
            garbage_map,
        )
    assert archive_error.value.code == "invalid_archive"


class FakeImportHost:
    def __init__(self, nodes):
        self._nodes = nodes
        self.annotations = []
        self.selected = []
        self.documents = []

    def open(self, path):
        document = object()
        self.documents.append((path, document))
        return document

    def inspect(self, document):
        from types import SimpleNamespace

        return SimpleNamespace(nodes=self._nodes)

    def write_annotation(self, document, data):
        self.annotations.append(data)

    def select(self, document, node_uuid):
        self.selected.append(node_uuid)
        return node_uuid

    def add_layer(self, document, **kwargs):
        return "unused"


def test_import_page_persists_working_identity_and_selects_safely(tmp_path: Path) -> None:
    fixture = publish_api_fixture(tmp_path)
    page, ora_bytes, layer_map = _page_artifacts(fixture)
    verified = verify_ora(
        ora_bytes,
        ImportExpectation(
            sha256=hashlib.sha256(ora_bytes).hexdigest(),
            size_bytes=len(ora_bytes),
            page_id=page.page_id,
        ),
        layer_map.model_dump(mode="json"),
    )
    marked = prepare_marked_ora(ora_bytes, verified)
    with zipfile.ZipFile(io.BytesIO(marked)) as archive:
        stack = archive.read("stack.xml").decode("utf-8")

    nodes = []
    native = {}
    for layer in verified.layers:
        node_uuid = str(uuid5(UUID(int=11), str(layer.export_id)))
        parent = None if layer.parent_id is None else native[layer.parent_id]
        native[layer.export_id] = node_uuid
        nodes.append(
            HostNode(
                uuid=node_uuid,
                name=marker_for(layer.export_id),
                kind="group" if layer.kind == "group" else "layer",
                parent_uuid=parent,
            )
        )
    assert "NEMU-IMPORT:" in stack
    host = FakeImportHost(nodes)
    workflow = PageWorkflow(host)
    document, working_map = workflow.import_page(
        verified,
        marked_path="marked.ora",
        document_id=str(uuid5(UUID(int=12), "document")),
        project_id=str(fixture.project_id),
        page_id=str(fixture.creative_page_id),
        creative_revision_id=str(fixture.revision_id),
        structural_manifest_id=fixture.structural_manifest_id,
        structural_page_id=str(fixture.structural_page_id),
        export_id=hashlib.sha256(marked).hexdigest(),
    )
    assert len(working_map.layers) == len(verified.layers)
    assert host.annotations
    assert decode_working_map(host.annotations[0]) == working_map

    panel_records = [
        record for record in working_map.layers if record.creative_panel_id is not None
    ]
    if panel_records:
        selection = workflow.select_panel(document, working_map, panel_records[0].creative_panel_id)
        assert selection.status in {"selected", "choose", "manual"}

    duplicate = WorkingMapV1(
        document_id=working_map.document_id,
        project_id=working_map.project_id,
        page_id=working_map.page_id,
        creative_revision_id=working_map.creative_revision_id,
        structural_manifest_id=working_map.structural_manifest_id,
        structural_page_id=working_map.structural_page_id,
        export_id=working_map.export_id,
        canvas_width=working_map.canvas_width,
        canvas_height=working_map.canvas_height,
        layers=working_map.layers
        + (
            LayerRecord(
                tag_id=str(uuid5(UUID(int=13), "tag")),
                node_uuid=str(uuid5(UUID(int=13), "node")),
                creative_panel_id=panel_records[0].creative_panel_id
                if panel_records
                else str(uuid5(UUID(int=13), "panel")),
                owner="artist",
                kind="layer",
                display_label="Second",
            ),
        ),
    )
    choose = workflow.select_panel(
        document,
        duplicate,
        duplicate.layers[-1].creative_panel_id or "",
    )
    assert choose.status in {"choose", "selected"}
