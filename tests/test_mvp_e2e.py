"""Offline end-to-end acceptance for the v1-14 MVP journey."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import mvp_support

from nemu_graph.repositories.editor_bindings import EditorBindingsRepository
from nemu_graph.repositories.workspace import Workspace


def test_public_cli_journey_from_empty_root(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init = mvp_support.init_project(root)
    sentinel = root / "krita" / "manual.kra"
    sentinel.write_bytes(b"manual-paint")
    plan = mvp_support.plan_fixture(root, init)
    assert plan.status == "completed"
    assert plan.direction_id is not None

    code, built, stderr = mvp_support.run_cli(
        "build",
        "--project-root",
        str(root),
        "--mode",
        "structural",
        "--direction-id",
        plan.direction_id,
    )
    assert code == 0, stderr
    assert isinstance(built, dict)
    manifest_id = str(built["manifest_id"])
    assert int(built["page_count"]) >= 2

    import support

    support.write_page_export_request(Workspace(root))
    code, exported, stderr = mvp_support.run_cli(
        "export",
        "--project-root",
        str(root),
        "--structural-manifest-id",
        manifest_id,
        "--inputs",
        "scripts/page-export.json",
    )
    assert code == 0, stderr
    assert isinstance(exported, dict)
    export_id = str(exported["export_id"])

    code, prepared, stderr = mvp_support.run_cli(
        "editor",
        "prepare",
        "--project-root",
        str(root),
        "--expected-head",
        init["head_revision_id"],
        "--structural-manifest-id",
        manifest_id,
        "--export-id",
        export_id,
        "--bindings-out",
        "scripts/bindings.json",
    )
    assert code == 0, stderr
    assert isinstance(prepared, dict)
    assert prepared["structural_manifest_id"] == manifest_id
    assert prepared["export_id"] == export_id

    bindings = EditorBindingsRepository.load(Workspace(root), bindings_path="scripts/bindings.json")
    assert bindings is not None
    assert bindings.bindings.project_id == UUID(init["project_id"])
    assert sentinel.read_bytes() == b"manual-paint"

    payload = json.loads((root / "scripts" / "bindings.json").read_text(encoding="utf-8"))
    assert payload["creative_revision_id"] == prepared["creative_revision_id"]


def test_story_only_never_builds_or_renders(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init = mvp_support.init_project(root)
    story = mvp_support.plan_fixture(root, init, story_only=True)
    assert story.status == "completed"
    assert story.story_plan_id is not None
    assert story.direction_id is None
    assert not any((root / "pages" / "exported").rglob("*.json"))
    assert not any((root / "renders").rglob("*.png"))


def test_release_journey_reviews_exports_and_syncs_metadata(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from uuid import UUID, uuid4

    import support
    from local_api_support import auth_headers
    from review_support import (
        decision_for,
        open_service,
        published_start_request,
    )

    from nemu_graph.domain.incremental_review import (
        PanelReviewTargetV1,
        PublishedBaselineV1,
        ReviewRenderOptionsV1,
    )
    from nemu_graph.repositories.structural_exports import StructuralExportRepository
    from nemu_graph.repositories.workspace import Workspace
    from nemu_graph.transport.local_api import LocalApiApp
    from nemu_graph.transport.mvp_delivery import export_accepted_pages
    from nemu_graph.transport.review_baseline import build_published_review_baseline
    from nemu_graph.transport.review_stage_context import build_review_render_executor

    root = tmp_path / "project"
    init = mvp_support.init_project(root)
    plan = mvp_support.plan_fixture(root, init)
    assert plan.direction_id is not None
    built = mvp_support.build_structural(root, plan.direction_id)
    manifest_id = str(built["manifest_id"])
    base_export = mvp_support.export_base(root, manifest_id)
    workspace = Workspace(root)
    structural = StructuralExportRepository(workspace)
    manifest = structural.read_manifest(manifest_id)
    layout = structural.read_page_layout(manifest_id, 1)
    page_id = layout.page_id
    panel_id = layout.panels[0].panel_id

    baseline = PublishedBaselineV1(
        direction_id=manifest.direction_id,
        layout_id=manifest_id,
        export_id=base_export.export_id,
        preset="manga",
    )
    data = build_published_review_baseline(root, baseline)
    backend = support.FakeRenderJobBackend(support.make_png(64, 64))
    service, repository = open_service(
        workspace,
        render_policy="deferred",
        allow_fixture_render=False,
        render_executor=build_review_render_executor(root, backend=backend),
    )
    fixture = SimpleNamespace(
        workspace=workspace,
        chapter_id=UUID(init["chapter_id"]),
        head=UUID(init["head_revision_id"]),
        direction_id=manifest.direction_id,
        layout_id=manifest_id,
        export_id=base_export.export_id,
    )
    request = published_start_request(
        fixture,
        PanelReviewTargetV1(page_id=page_id, panel_id=panel_id),
        render=ReviewRenderOptionsV1(
            recipe_id="baseline-v1",
            model="fixture.safetensors",
            model_version="e2e-1",
            seed=7,
            width=64,
            height=64,
        ),
    )
    waiting = service.start(request, data)
    assert waiting.render_requirement_id is not None
    candidate = service.complete_render(request.run_id, UUID(waiting.render_requirement_id))
    assert candidate.active_interrupt_id is not None
    accepted = service.decide(
        request.run_id,
        candidate.active_interrupt_id,
        decision_for(candidate, fixture.head, action="approve", parent=None),
    )
    assert accepted.status == "completed", accepted
    pointer = repository.accepted(fixture.chapter_id)
    assert pointer is not None

    exported = export_accepted_pages(
        root,
        structural_manifest_id=manifest_id,
        inputs_path="scripts/page-export.json",
        accepted_review_id=pointer.revision_id,
        accepted_manifest_sha256=pointer.manifest_digest,
        page_number=None,
    )
    from nemu_graph.repositories.page_exports import PageExportRepository

    repository_exports = PageExportRepository(workspace)
    delivery, _ = repository_exports.read_verified(exported.export_id)
    changed = next(page for page in delivery.pages if page.drafts)
    members = {member.kind: member for member in changed.members}
    assert {"ora", "png", "pdf"} <= set(members)
    assert repository_exports.read_member(changed.page_id, members["ora"]).startswith(b"PK")
    assert repository_exports.read_member(changed.page_id, members["png"]).startswith(b"\x89PNG")
    assert repository_exports.read_member(changed.page_id, members["pdf"]).startswith(b"%PDF")

    editor = mvp_support.prepare_editor(
        root,
        head=UUID(init["head_revision_id"]),
        manifest_id=manifest_id,
        export_id=base_export.export_id,
    )
    token = "e2e-token"
    app = LocalApiApp(
        root,
        token=token,
        port=8765,
        commands=True,
        actor_id=uuid4(),
        bindings_path=editor.bindings_path,
    )
    health = app.dispatch("GET", "/v1/health", auth_headers(token), b"")
    assert health.status == 200
    capabilities = app.dispatch("GET", "/v1/capabilities", auth_headers(token), b"")
    assert json.loads(capabilities.body)["extensions"]["editor_commands"] == 1
    pages = app.dispatch(
        "GET",
        f"/v1/projects/{init['project_id']}/revisions/{editor.creative_revision_id}/pages",
        auth_headers(token),
        b"",
    )
    assert pages.status == 200
    assert len(json.loads(pages.body)["pages"]) >= 2

    sentinel = root / "krita" / "e2e.kra"
    sentinel.write_bytes(b"artist-owned-e2e")
    page_binding = json.loads((root / editor.bindings_path).read_text())["chapters"][0]["pages"][0]
    command_id = uuid4()
    command = {
        "kind": "page_sync",
        "command_id": str(command_id),
        "expected_head": str(editor.creative_revision_id),
        "page_id": page_binding["creative_page_id"],
        "previous_artist_save_id": None,
        "artist_save_id": str(uuid4()),
        "path": "krita/e2e.kra",
        "layers": [
            {
                "panel_id": page_binding["panels"][0]["creative_panel_id"],
                "tag_id": str(uuid4()),
                "target_kind": "layer",
                "owner": "artist",
                "parent_tag_id": None,
            }
        ],
    }
    command_body = json.dumps(command).encode()
    executed = app.dispatch(
        "POST",
        f"/v1/projects/{init['project_id']}/editor-commands/jobs/{command_id}/execute",
        auth_headers(token)
        + [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(command_body))),
        ],
        command_body,
    )
    assert executed.status == 200, executed.body
    assert json.loads(executed.body)["phase"] == "succeeded"
    assert sentinel.read_bytes() == b"artist-owned-e2e"

    stale_id = uuid4()
    stale = {
        **command,
        "command_id": str(stale_id),
        "artist_save_id": str(uuid4()),
        "expected_head": str(editor.creative_revision_id),
    }
    stale_body = json.dumps(stale).encode()
    rejected = app.dispatch(
        "POST",
        f"/v1/projects/{init['project_id']}/editor-commands/jobs/{stale_id}/execute",
        auth_headers(token)
        + [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(stale_body))),
        ],
        stale_body,
    )
    assert rejected.status in {200, 409}
    if rejected.status == 200:
        assert json.loads(rejected.body)["phase"] in {"conflict", "failed"}
