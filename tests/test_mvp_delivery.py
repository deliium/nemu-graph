"""Offline build, export, and editor-binding tests for the v1-14 journey."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import UUID, uuid4

import mvp_support
import pytest

from nemu_graph.errors import NemuError
from nemu_graph.repositories.editor_bindings import EditorBindingsRepository
from nemu_graph.repositories.page_exports import PageExportRepository
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.transport.mvp_editor import EditorPrepareOptions
from nemu_graph.transport.mvp_editor import prepare_editor as prepare_editor_projection


def test_full_structural_journey_publishes_rtl_pages_and_editor_bindings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import nemu_graph.transport.workflow_runtime as runtime

    def forbidden(*args, **kwargs):
        raise AssertionError("structural build must not open a provider service")

    monkeypatch.setattr(runtime, "open_workflow_service", forbidden)
    result = mvp_support.full_journey(tmp_path)
    root = result["root"]
    manifest = result["manifest_id"]

    store = StructuralExportRepository(Workspace(root))
    document = store.read_manifest(manifest)
    assert len(document.pages) >= 2
    assert document.reading_direction == "rtl"
    for page in document.pages:
        layout = store.read_page_layout(manifest, page.page_number)
        assert layout.reading_order == tuple(panel.panel_id for panel in layout.panels)

    exports = PageExportRepository(Workspace(root))
    exported, _ = exports.read_verified(result["export_id"])
    assert {page.page_id for page in exported.pages} == {page.page_id for page in document.pages}
    for page in exported.pages:
        members = {member.kind: member for member in page.members}
        assert {"ora", "png", "pdf", "layers", "text"} <= set(members)
        assert exports.read_member(page.page_id, members["png"])

    bindings = EditorBindingsRepository.load(
        Workspace(root), bindings_path=result["editor"].bindings_path
    )
    assert bindings is not None
    chapter = bindings.bindings.chapters[0]
    assert len(chapter.pages) == len(document.pages)
    for page in chapter.pages:
        assert page.creative_page_id == page.structural_page_id
        assert page.initial_export_id == result["export_id"]
        reference = next(item for item in document.pages if item.page_id == page.creative_page_id)
        layout = store.read_page_layout(manifest, reference.page_number)
        assert len(page.panels) == len(layout.panels)


def test_structural_build_replay_is_byte_identical(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init = mvp_support.init_project(root)
    plan = mvp_support.plan_fixture(root, init)
    assert plan.direction_id
    first = mvp_support.build_structural(root, plan.direction_id)
    before = sorted(
        path
        for path in (root / "pages" / "exported" / "structural-nemu").rglob("*")
        if path.is_file()
    )
    second = mvp_support.build_structural(root, plan.direction_id)
    after = sorted(
        path
        for path in (root / "pages" / "exported" / "structural-nemu").rglob("*")
        if path.is_file()
    )
    assert first == second
    assert before == after


def test_editor_prepare_is_idempotent_and_rejects_a_stale_manifest(
    tmp_path: Path,
) -> None:
    result = mvp_support.full_journey(tmp_path)
    root = result["root"]
    bindings_path = root / result["editor"].bindings_path
    before = bindings_path.read_bytes()
    replay = prepare_editor_projection(
        root,
        EditorPrepareOptions(
            expected_head=UUID(result["init"]["head_revision_id"]),
            structural_manifest_id=result["manifest_id"],
            export_id=result["export_id"],
            bindings_out=result["editor"].bindings_path,
        ),
    )
    assert replay == result["editor"]
    assert bindings_path.read_bytes() == before
    document = json.loads(before)
    assert document["creative_revision_id"] == str(replay.creative_revision_id)

    with pytest.raises(NemuError):
        prepare_editor_projection(
            root,
            EditorPrepareOptions(
                expected_head=uuid4(),
                structural_manifest_id=result["manifest_id"],
                export_id=result["export_id"],
                bindings_out="scripts/other-bindings.json",
            ),
        )
    assert not (root / "scripts" / "other-bindings.json").exists()


def test_krita_sentinel_survives_the_journey(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init = mvp_support.init_project(root)
    sentinel = root / "krita" / "page-001.kra"
    sentinel.write_bytes(b"artist-paint")
    digest = hashlib.sha256(sentinel.read_bytes()).hexdigest()
    plan = mvp_support.plan_fixture(root, init)
    assert plan.direction_id
    built = mvp_support.build_structural(root, plan.direction_id)
    export = mvp_support.export_base(root, str(built["manifest_id"]))
    mvp_support.prepare_editor(
        root,
        head=UUID(init["head_revision_id"]),
        manifest_id=str(built["manifest_id"]),
        export_id=export.export_id,
    )
    assert hashlib.sha256(sentinel.read_bytes()).hexdigest() == digest


def test_accepted_panel_export_replaces_only_the_selected_draft(tmp_path: Path) -> None:
    from uuid import UUID as _UUID

    import support
    from review_support import (
        decision_for,
        make_published_review_fixture,
        open_service,
        published_start_request,
    )

    from nemu_graph.domain.incremental_review import (
        PanelReviewTargetV1,
        PublishedBaselineV1,
        ReviewRenderOptionsV1,
    )
    from nemu_graph.transport.mvp_delivery import export_accepted_pages
    from nemu_graph.transport.review_baseline import build_published_review_baseline
    from nemu_graph.transport.review_stage_context import build_review_render_executor

    fixture = make_published_review_fixture(tmp_path)
    baseline = PublishedBaselineV1(
        direction_id=fixture.direction_id,
        layout_id=fixture.layout_id,
        export_id=fixture.export_id,
        preset="compact",
    )
    data = build_published_review_baseline(fixture.workspace.root, baseline)
    png = support.make_png(64, 64, color=(11, 22, 33))
    backend = support.FakeRenderJobBackend(png)
    service, repository = open_service(
        fixture.workspace,
        render_policy="deferred",
        allow_fixture_render=False,
        render_executor=build_review_render_executor(fixture.workspace.root, backend=backend),
    )
    request = published_start_request(
        fixture,
        PanelReviewTargetV1(page_id=fixture.page_ids[1], panel_id=fixture.panel_ids[1]),
        render=ReviewRenderOptionsV1(
            recipe_id="baseline-v1",
            model="fixture.safetensors",
            model_version="fixture-1",
            seed=7,
            width=64,
            height=64,
        ),
    )
    waiting = service.start(request, data)
    assert waiting.render_requirement_id is not None
    candidate = service.complete_render(request.run_id, _UUID(waiting.render_requirement_id))
    assert candidate.active_interrupt_id is not None
    accepted = service.decide(
        request.run_id,
        candidate.active_interrupt_id,
        decision_for(
            candidate,
            fixture.head,
            action="approve",
            parent=None,
        ),
    )
    assert accepted.status == "completed"
    pointer = repository.accepted(fixture.chapter_id)
    assert pointer is not None
    result = export_accepted_pages(
        fixture.workspace.root,
        structural_manifest_id=fixture.layout_id,
        inputs_path="scripts/page-export.json",
        accepted_review_id=pointer.revision_id,
        accepted_manifest_sha256=pointer.manifest_digest,
        page_number=None,
    )
    from nemu_graph.repositories.page_exports import PageExportRepository

    exports = PageExportRepository(fixture.workspace)
    manifest, _ = exports.read_verified(result.export_id)
    assert len(manifest.pages) == len(fixture.page_ids)
    changed = [page for page in manifest.pages if page.drafts]
    assert len(changed) == 1
    assert changed[0].drafts[0].media_id
