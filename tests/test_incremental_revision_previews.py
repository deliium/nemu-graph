"""Immutable previews, author overlays, and acceptance protection."""

from __future__ import annotations

import hashlib

import pytest
import support
from review_support import (
    EDGES,
    baseline_bytes,
    decision_for,
    make_review_fixture,
    open_service,
    start_request,
)

from nemu_graph.domain.incremental_review import (
    ArtistPaintEditV1,
    DialoguePlacementEditV1,
    PageReviewTargetV1,
    PanelRegenerationEditV1,
    PromptOverrideV1,
)
from nemu_graph.errors import StorageError


def _overlay_png(fixture) -> tuple[str, bytes, str]:
    data = support.make_alpha_png(48, 48)
    path = fixture.workspace.root / "krita" / "paint.png"
    path.write_bytes(data)
    return "krita/paint.png", data, hashlib.sha256(data).hexdigest()


def _start(fixture, loader):
    service, repository = open_service(fixture.workspace, overlay_loader=loader)
    request = start_request(
        fixture, PageReviewTargetV1(page_id=fixture.page_ids[0])
    )
    status = service.start(request, baseline_bytes(fixture))
    return service, repository, request, status


def test_preview_and_reject_leave_accepted_output_unchanged(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository, request, status = _start(fixture, None)
    manifest, data, media = service.preview(
        request.run_id, status.candidate_id
    )
    assert media == "application/json"
    assert manifest.candidate_id == status.candidate_id
    assert data
    decision = decision_for(status, fixture.head, action="reject")
    rejected = service.decide(
        request.run_id, status.active_interrupt_id or "", decision
    )
    assert rejected.status == "rejected"
    assert repository.accepted(fixture.chapter_id) is None
    assert service.preview(request.run_id, status.candidate_id)[1] == data


def test_artist_paint_is_sealed_and_inherited_by_later_ai_candidates(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    relative, data, digest = _overlay_png(fixture)

    def loader(edit):
        return (fixture.workspace.root / edit.png_path).read_bytes()

    service, repository, request, status = _start(fixture, loader)
    paint = ArtistPaintEditV1(
        scope="page",
        page_id=fixture.page_ids[0],
        page_slot="author-page",
        artist_save_id=fixture.head,
        png_path=relative,
        png_sha256=digest,
    )
    revised = decision_for(status, fixture.head, action="revise", edit=paint)
    second = service.decide(
        request.run_id, status.active_interrupt_id or "", revised
    )
    assert second.status == "interrupted"
    manifest, _ = service.preview(request.run_id, second.candidate_id)[:2]
    assert [overlay.slot for overlay in manifest.overlays] == ["author-page"]
    assert service.preview(
        request.run_id, second.candidate_id, "overlay:author-page"
    )[1] == data

    (fixture.workspace.root / "krita" / "paint.png").unlink()
    restarted, _ = open_service(fixture.workspace, overlay_loader=loader)
    regeneration = PanelRegenerationEditV1(
        page_id=fixture.page_ids[0],
        panel_id=fixture.panel_ids[0],
        overrides=(PromptOverrideV1(field="action_focus", value="run"),),
    )
    third_decision = decision_for(
        second, fixture.head, action="revise", edit=regeneration
    )
    third = restarted.decide(
        request.run_id, second.active_interrupt_id or "", third_decision
    )
    assert third.round == 2
    third_manifest, _ = restarted.preview(request.run_id, third.candidate_id)[:2]
    assert [overlay.slot for overlay in third_manifest.overlays] == ["author-page"]
    assert restarted.preview(
        request.run_id, third.candidate_id, "overlay:author-page"
    )[1] == data
    sentinel = fixture.workspace.root / "krita" / "page-001.kra"
    before = sentinel.read_bytes()
    approve = decision_for(third, fixture.head, action="approve")
    completed = restarted.decide(
        request.run_id, third.active_interrupt_id or "", approve
    )
    assert completed.status == "completed"
    assert sentinel.read_bytes() == before


def test_two_edits_survive_restart_and_accept_together(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository, request, status = _start(fixture, None)
    dialogue = DialoguePlacementEditV1(
        page_id=fixture.page_ids[0],
        panel_id=fixture.panel_ids[0],
        text_id=fixture.page_ids[0],
        box=EDGES,
        anchor="left",
    )
    second = service.decide(
        request.run_id,
        status.active_interrupt_id or "",
        decision_for(status, fixture.head, action="revise", edit=dialogue),
    )
    restarted, _ = open_service(fixture.workspace)
    regeneration = PanelRegenerationEditV1(
        page_id=fixture.page_ids[0],
        panel_id=fixture.panel_ids[0],
        overrides=(PromptOverrideV1(field="emphasis", value="high"),),
    )
    third = restarted.decide(
        request.run_id,
        second.active_interrupt_id or "",
        decision_for(second, fixture.head, action="revise", edit=regeneration),
    )
    completed = restarted.decide(
        request.run_id,
        third.active_interrupt_id or "",
        decision_for(third, fixture.head, action="approve"),
    )
    assert completed.status == "completed"
    accepted = repository.accepted(fixture.chapter_id)
    assert accepted is not None
    manifest = repository.get_candidate(accepted.revision_id)[0]
    assert manifest.materialization_parent is not None


def test_tampered_sealed_preview_fails_closed(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    service, repository, request, status = _start(fixture, None)
    manifest, _ = service.preview(request.run_id, status.candidate_id)[:2]
    preview = next(
        member for member in manifest.members if member.member_id == "preview"
    )
    path = fixture.workspace.root / ".nemu" / "revision-review" / "members" / (
        preview.sha256 + ".bin"
    )
    path.write_bytes(b"tampered")
    with pytest.raises(StorageError):
        service.preview(request.run_id, status.candidate_id)
