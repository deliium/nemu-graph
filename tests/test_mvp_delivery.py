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

    import zipfile
    from io import BytesIO

    members = {member.kind: member for member in changed[0].members}
    assert {"ora", "png", "pdf", "layers", "text"} <= set(members)
    ora = exports.read_member(changed[0].page_id, members["ora"])
    with zipfile.ZipFile(BytesIO(ora)) as archive:
        names = set(archive.namelist())
        assert {"mimetype", "stack.xml", "mergedimage.png"} <= names
        stack = archive.read("stack.xml")
        assert b"<stack" in stack and b'name="' in stack
    png = exports.read_member(changed[0].page_id, members["png"])
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    pdf = exports.read_member(changed[0].page_id, members["pdf"])
    assert pdf.startswith(b"%PDF-") and pdf.rstrip().endswith(b"%%EOF")

    baseline, _ = exports.read_verified(fixture.export_id)
    baseline_pages = {
        page.page_id: {member.kind: member.sha256 for member in page.members}
        for page in baseline.pages
    }
    accepted_pages = {
        page.page_id: {member.kind: member.sha256 for member in page.members}
        for page in manifest.pages
    }
    changed_page_id = changed[0].page_id
    for page_id, members_by_kind in baseline_pages.items():
        if page_id == changed_page_id:
            assert accepted_pages[page_id]["ora"] != members_by_kind["ora"]
        else:
            assert accepted_pages[page_id] == members_by_kind


def test_accepted_pointer_recheck_rejects_a_changed_pointer() -> None:
    from types import SimpleNamespace
    from uuid import uuid4

    import pytest

    from nemu_graph.errors import PageExportError
    from nemu_graph.transport.mvp_delivery import _require_accepted_pointer

    pointer = SimpleNamespace(revision_id=uuid4(), manifest_digest="a" * 64)

    class Reviews:
        def accepted(self, chapter_id):
            del chapter_id
            return pointer

    _require_accepted_pointer(Reviews(), uuid4(), pointer.revision_id, pointer.manifest_digest)
    with pytest.raises(PageExportError) as conflict:
        _require_accepted_pointer(Reviews(), uuid4(), uuid4(), pointer.manifest_digest)
    assert conflict.value.code == "workflow_conflict"


def test_export_publish_hooks_run_inside_the_mutation_gate(tmp_path: Path) -> None:
    import pytest

    from nemu_graph.transport.page_export_runtime import export_pages

    journey = mvp_support.full_journey(tmp_path)
    events: list[str] = []

    class Gate:
        def __enter__(self):
            events.append("gate-enter")

        def __exit__(self, *args):
            events.append("gate-exit")
            return False

    def reject() -> None:
        events.append("before-publish")
        raise RuntimeError("stop before publish")

    with pytest.raises(RuntimeError):
        export_pages(
            journey["root"],
            structural_manifest_id=journey["manifest_id"],
            inputs_path="scripts/page-export.json",
            before_publish=reject,
            publish_gate=lambda: Gate(),
        )
    assert events == ["gate-enter", "before-publish", "gate-exit"]


def test_two_successive_accepted_reviews_preserve_both_panels(tmp_path: Path) -> None:
    import support
    from review_support import (
        decision_for,
        make_published_review_fixture,
        open_service,
        published_start_request,
    )

    from nemu_graph.domain.incremental_review import (
        AcceptedBaselineV1,
        PanelReviewTargetV1,
        PublishedBaselineV1,
        ReviewRenderOptionsV1,
        RevisionReviewStartV1,
    )
    from nemu_graph.transport.mvp_delivery import export_accepted_pages
    from nemu_graph.transport.review_baseline import build_published_review_baseline
    from nemu_graph.transport.review_stage_context import build_review_render_executor

    fixture = make_published_review_fixture(tmp_path)
    layouts = StructuralExportRepository(fixture.workspace)
    manifest = layouts.read_manifest(fixture.layout_id)
    layout = next(
        candidate
        for page in manifest.pages
        if len((candidate := layouts.read_page_layout(fixture.layout_id, page.page_number)).panels)
        >= 2
    )
    page_id = layout.page_id
    first_panel = layout.panels[0].panel_id
    second_panel = layout.panels[1].panel_id
    baseline = PublishedBaselineV1(
        direction_id=fixture.direction_id,
        layout_id=fixture.layout_id,
        export_id=fixture.export_id,
        preset="compact",
    )
    data = build_published_review_baseline(fixture.workspace.root, baseline)
    first_backend = support.FakeRenderJobBackend(support.make_png(64, 64, color=(11, 22, 33)))
    service, repository = open_service(
        fixture.workspace,
        render_policy="deferred",
        allow_fixture_render=False,
        render_executor=build_review_render_executor(fixture.workspace.root, backend=first_backend),
    )
    first_render = ReviewRenderOptionsV1(
        recipe_id="baseline-v1",
        model="fixture.safetensors",
        model_version="first",
        seed=7,
        width=64,
        height=64,
    )
    first_request = published_start_request(
        fixture,
        PanelReviewTargetV1(page_id=page_id, panel_id=first_panel),
        render=first_render,
    )
    first_waiting = service.start(first_request, data)
    first_requirement_id = UUID(str(first_waiting.render_requirement_id))
    first_candidate = service.complete_render(first_request.run_id, first_requirement_id)
    first_requirement = repository.get_requirement(first_requirement_id)
    assert first_requirement is not None and first_requirement.media_digest is not None
    first_accepted = service.decide(
        first_request.run_id,
        first_candidate.active_interrupt_id or "",
        decision_for(first_candidate, fixture.head, action="approve"),
    )
    assert first_accepted.status == "completed"
    first_pointer = repository.accepted(fixture.chapter_id)
    assert first_pointer is not None

    first_manifest, _ = repository.get_candidate(first_pointer.revision_id)  # type: ignore[misc]
    accepted_data = repository.read_member(first_manifest.candidate_id, "snapshot")
    second_backend = support.FakeRenderJobBackend(support.make_png(64, 64, color=(44, 55, 66)))
    second_service, _ = open_service(
        fixture.workspace,
        render_policy="deferred",
        allow_fixture_render=False,
        render_executor=build_review_render_executor(
            fixture.workspace.root, backend=second_backend
        ),
    )
    second_request = RevisionReviewStartV1(
        run_id=uuid4(),
        project_id=fixture.workspace.descriptor().project_id,
        chapter_id=fixture.chapter_id,
        expected_creative_head=fixture.head,
        accepted_incremental_revision_id=first_pointer.revision_id,
        target=PanelReviewTargetV1(page_id=page_id, panel_id=second_panel),
        baseline=AcceptedBaselineV1(
            accepted_revision_id=first_pointer.revision_id,
            manifest_digest=first_pointer.manifest_digest,
        ),
        requester_id=uuid4(),
        retry_budget=1,
        render=ReviewRenderOptionsV1(
            recipe_id="baseline-v1",
            model="fixture.safetensors",
            model_version="second",
            seed=11,
            width=64,
            height=64,
        ),
    )
    second_waiting = second_service.start(second_request, accepted_data)
    second_requirement_id = UUID(str(second_waiting.render_requirement_id))
    second_candidate = second_service.complete_render(second_request.run_id, second_requirement_id)
    second_requirement = repository.get_requirement(second_requirement_id)
    assert second_requirement is not None and second_requirement.media_digest is not None
    second_accepted = second_service.decide(
        second_request.run_id,
        second_candidate.active_interrupt_id or "",
        decision_for(
            second_candidate,
            fixture.head,
            action="approve",
            parent=first_pointer.revision_id,
        ),
    )
    assert second_accepted.status == "completed"
    second_pointer = repository.accepted(fixture.chapter_id)
    assert second_pointer is not None
    assert second_pointer.revision_id != first_pointer.revision_id

    selection = json.loads(repository.read_member(second_pointer.revision_id, "delivery-selection"))
    changed = {(entry["page_id"], entry["panel_id"]): entry for entry in selection["changed"]}
    assert changed[(str(page_id), str(first_panel))]["media_sha256"] == (
        first_requirement.media_digest
    )
    assert changed[(str(page_id), str(second_panel))]["media_sha256"] == (
        second_requirement.media_digest
    )

    result = export_accepted_pages(
        fixture.workspace.root,
        structural_manifest_id=fixture.layout_id,
        inputs_path="scripts/page-export.json",
        accepted_review_id=second_pointer.revision_id,
        accepted_manifest_sha256=second_pointer.manifest_digest,
    )
    exports = PageExportRepository(fixture.workspace)
    exported, _ = exports.read_verified(result.export_id)
    changed_page = next(page for page in exported.pages if page.drafts)
    assert {draft.panel_id for draft in changed_page.drafts} == {first_panel, second_panel}

    original, _ = exports.read_verified(fixture.export_id)
    original_members = {
        page.page_id: {member.kind: member.sha256 for member in page.members}
        for page in original.pages
        if page.page_id != changed_page.page_id
    }
    exported_members = {
        page.page_id: {member.kind: member.sha256 for member in page.members}
        for page in exported.pages
        if page.page_id != changed_page.page_id
    }
    assert exported_members == original_members
