"""End-to-end contract over the real Core export and a fake Krita host."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from uuid import UUID, uuid5

from local_api_support import auth_headers, publish_api_fixture

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "krita"))

from nemugraph.ora import (  # noqa: E402
    HostNode,
    ImportExpectation,
    bind_imported_nodes,
    marker_for,
    verify_ora,
)

from nemu_graph.repositories.page_exports import PageExportRepository  # noqa: E402
from nemu_graph.transport.local_api import LocalApiApp  # noqa: E402

TOKEN = "end-to-end-token"
ACTOR = UUID("cccccccc-1111-4111-8111-cccccccccccc")
EXPORT_COMMAND = UUID("aaaaaaaa-7777-4777-8777-aaaaaaaaaaaa")
SYNC_COMMAND = UUID("dddddddd-7777-4777-8777-dddddddddddd")


def _post(app: LocalApiApp, path: str, payload: object) -> object:
    body = json.dumps(payload).encode("utf-8")
    headers = auth_headers(TOKEN) + [("Content-Length", str(len(body)))]
    return app.dispatch("POST", path, headers, body)


def test_export_import_sync_and_package(tmp_path: Path) -> None:
    fixture = publish_api_fixture(tmp_path)
    app = LocalApiApp(
        fixture.workspace.root,
        token=TOKEN,
        port=8765,
        commands=True,
        actor_id=ACTOR,
        bindings_path=fixture.bindings_path,
    )
    base = f"/v1/projects/{fixture.project_id}/editor-commands"
    export_command = {
        "kind": "page_export",
        "command_id": str(EXPORT_COMMAND),
        "expected_head": str(fixture.revision_id),
        "chapter_id": str(fixture.chapter_id),
        "page_id": str(fixture.creative_page_id),
        "drafts": [],
    }
    executed = _post(app, f"{base}/jobs/{EXPORT_COMMAND}/execute", export_command)
    assert executed.status == 200
    export_result = json.loads(executed.body)
    assert export_result["phase"] == "succeeded"
    export_id = export_result["result"]["export_id"]

    manifest_response = app.dispatch(
        "GET",
        f"/v1/projects/{fixture.project_id}/exports/{export_id}",
        auth_headers(TOKEN),
    )
    manifest = json.loads(manifest_response.body)
    exported_page = manifest["pages"][0]
    ora_member = next(member for member in exported_page["members"] if member["kind"] == "ora")
    ora_response = app.dispatch(
        "GET",
        (
            f"/v1/projects/{fixture.project_id}/exports/{export_id}"
            f"/pages/{exported_page['page_id']}/members/ora"
        ),
        auth_headers(TOKEN),
    )
    assert ora_response.status == 200
    assert ora_response.media_type == "image/openraster"
    assert ora_response.headers["X-Content-SHA256"] == hashlib.sha256(ora_response.body).hexdigest()

    repository = PageExportRepository(fixture.workspace)
    export, _ = repository.read_verified(export_id)
    layers_member = next(member for member in export.pages[0].members if member.kind == "layers")
    layer_map = repository.read_page_map(export.pages[0].page_id, layers_member)
    verified = verify_ora(
        ora_response.body,
        ImportExpectation(
            sha256=ora_member["sha256"],
            size_bytes=ora_member["size_bytes"],
            page_id=UUID(exported_page["page_id"]),
        ),
        layer_map.model_dump(mode="json"),
    )
    nodes = []
    native = {}
    for layer in verified.layers:
        node_uuid = str(uuid5(UUID(int=7), str(layer.export_id)))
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
    bound = bind_imported_nodes(verified, nodes)
    assert len(bound.bindings) == len(verified.layers)

    kra = fixture.workspace.root / "krita" / "end-to-end.kra"
    sentinel = b"artist-sentinel-pixels"
    kra.write_bytes(sentinel)
    sync_command = {
        "kind": "page_sync",
        "command_id": str(SYNC_COMMAND),
        "expected_head": str(fixture.revision_id),
        "page_id": str(fixture.creative_page_id),
        "previous_artist_save_id": None,
        "artist_save_id": str(SYNC_COMMAND),
        "path": "krita/end-to-end.kra",
        "layers": [
            {
                "panel_id": str(fixture.creative_panel_id),
                "tag_id": str(uuid5(UUID(int=8), "tag")),
                "target_kind": "layer",
                "owner": "artist",
                "parent_tag_id": None,
            }
        ],
    }
    synced = _post(app, f"{base}/jobs/{SYNC_COMMAND}/execute", sync_command)
    assert synced.status == 200
    synced_payload = json.loads(synced.body)
    assert synced_payload["phase"] == "succeeded"
    assert synced_payload["result"]["committed_revision_id"] != str(fixture.revision_id)
    assert kra.read_bytes() == sentinel


def test_package_is_installer_only_and_python39_compatible(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location(
        "package_plugin", ROOT / "plugins" / "krita" / "package_plugin.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    output = tmp_path / "nemugraph-krita.zip"
    summary = module.build(output)
    members = summary["members"]
    assert "nemugraph.desktop" in members
    assert all(name == "nemugraph.desktop" or name.startswith("nemugraph/") for name in members)
    assert not any("nemu_graph" in name or "tests" in name for name in members)
    assert not any(name.endswith(".whl") or name.endswith(".so") for name in members)
    for name in members:
        if not name.endswith(".py"):
            continue
        source = (ROOT / "plugins" / "krita" / name).read_text(encoding="utf-8")
        ast.parse(source, filename=name, feature_version=(3, 9))
