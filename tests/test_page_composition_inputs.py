"""Verified pinned inputs for layered page composition."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from uuid import UUID

import pytest
import support

from nemu_graph.domain.page_composition import (
    PAGE_EXPORT_MAX_SELECTIONS_PER_PAGE,
    PageExportDraftSelectionRequestV1,
    PageExportOverlayRequestV1,
    PageExportPageRequestV1,
    PageExportRequestV1,
)
from nemu_graph.domain.render_drafts import ArtFrameV1, RenderProvenanceV1
from nemu_graph.domain.structural_nemu import chapter_input_fingerprint
from nemu_graph.errors import PageExportError, StorageError
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.transport.page_export_runtime import load_page_composition_inputs
from nemu_graph.transport.render_runtime import _verified_render_references
from nemu_graph.transport.workflow_runtime import export_structural_nemu

DRAFT_ONE = UUID("aaaaaaaa-0000-4000-8000-000000000001")
DRAFT_TWO = UUID("aaaaaaaa-0000-4000-8000-000000000002")
OVERLAY_ID = UUID("bbbbbbbb-0000-4000-8000-000000000001")


def _fixture(
    tmp_path: Path,
    fixture: str = "chapter-story-plan-sfx.md",
    *,
    published_project=None,
):
    ctx = support.publish_structural_direction_fixture(
        tmp_path, fixture, published_project=published_project
    )
    root = ctx["workspace"].root
    result = export_structural_nemu(root, direction_id=ctx["direction_id"], preset="compact")
    support.write_page_export_request(ctx["workspace"])
    session = load_page_composition_inputs(
        root,
        structural_manifest_id=result.manifest_id,
        inputs_path="scripts/page-export.json",
    )
    return ctx, result, session


def _request(session, payload: dict[str, object]) -> PageExportRequestV1:
    path = session.root / "scripts" / "page-export.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document.update(payload)
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return load_page_composition_inputs(
        session.root,
        structural_manifest_id=session.structural_manifest_id,
        inputs_path="scripts/page-export.json",
    )


def _draft_provenance(session, page_number: int, panel_id: UUID) -> RenderProvenanceV1:
    composition, _ = session.load_page(page_number)
    page = session.published.page(page_number)
    panel = next(item for item in composition.layout.panels if item.panel_id == panel_id)
    reference = session.published.manifest.pages[page_number - 1]
    return RenderProvenanceV1(
        target_kind="panel",
        project_id=session.manifest.project_id,
        chapter_id=session.manifest.chapter_id,
        visual_revision_id=composition.visual_revision_id,
        direction_id=session.manifest.direction_id,
        page_sha256=reference.page_sha256,
        seed_sha256=reference.seed_sha256,
        continuity_id=page.continuity_id,
        structural_manifest_id=session.structural_manifest_id,
        layout_sha256=session.manifest.pages[page_number - 1].layout_sha256,
        panel_art_frame=ArtFrameV1(
            x=panel.art.x,
            y=panel.art.y,
            width=panel.art.width,
            height=panel.art.height,
        ),
        source_sha256="1" * 64,
        prompt_sha256="2" * 64,
        logical_target=f"panel:{session.manifest.direction_id}:{page_number}:{panel_id}",
    )


def test_structural_page_inputs_are_exact_and_do_not_relayout(tmp_path: Path) -> None:
    ctx, result, session = _fixture(tmp_path)
    assert session.page_numbers == (1, 2, 3)
    first, _ = session.load_page(1)
    second, _ = session.load_page(2)
    third, _ = session.load_page(3)

    assert [item.text for item in second.text.items] == [
        "「待った？」",
        "The rain answers for her.",
    ]
    assert [item.text for item in third.text.items] == ["ザアア", "「また明日」"]
    assert first.text.items == ()
    assert [item.text_id for item in second.text.items] == [
        text.text_id for page in second.layout.panels for text in page.texts
    ]
    for item in (*second.text.items, *third.text.items):
        assert hashlib.sha256(item.text.encode("utf-8")).hexdigest() == item.sha256
        assert item.lines
        assert item.lines[0].display_text
    assert first.layout.reading_order == tuple(panel.panel_id for panel in first.layout.panels)

    import nemu_graph.layout.structural_layout as layout_module

    original = layout_module.layout_page
    layout_module.layout_page = lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AssertionError("page export must not relayout")
    )
    try:
        session.load_page(2)
    finally:
        layout_module.layout_page = original


def test_verified_input_and_asset_events_are_emitted(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _ctx, _result, session = _fixture(tmp_path)
    with caplog.at_level(logging.DEBUG, logger="nemu_graph.transport.page_export_runtime"):
        session.load_page(3)
    events = {getattr(record, "event", None) for record in caplog.records}
    assert "page_export_input_verified" in events
    assert "page_export_assets_verified" in events


def test_wrong_projected_input_fingerprint_fails_closed(tmp_path: Path) -> None:
    _ctx, result, session = _fixture(tmp_path)
    repository = StructuralExportRepository(Workspace(session.root))
    manifest = repository.read_manifest(result.manifest_id)
    pages = list(manifest.pages)
    pages[0] = pages[0].model_copy(update={"input_sha256": "0" * 64})
    tampered = manifest.model_copy(update={"pages": tuple(pages)})
    tampered = tampered.model_copy(update={"input_sha256": chapter_input_fingerprint(tampered)})
    from nemu_graph.domain.structural_nemu import (
        encode_structural_manifest,
        structural_manifest_digest,
    )

    data = encode_structural_manifest(tampered)
    target = (
        session.root
        / "pages/exported/structural-nemu/manifests"
        / f"{structural_manifest_digest(data)}.json"
    )
    target.write_bytes(data)
    with pytest.raises(StorageError):
        load_page_composition_inputs(
            session.root,
            structural_manifest_id=structural_manifest_digest(data),
            inputs_path="scripts/page-export.json",
        )


def test_unknown_page_and_duplicate_selectors_are_rejected(tmp_path: Path) -> None:
    _ctx, _result, session = _fixture(tmp_path)
    with pytest.raises(ValueError):
        PageExportRequestV1(
            pages=(
                PageExportPageRequestV1(page_id=support.PAGE_1),
                PageExportPageRequestV1(page_id=support.PAGE_1),
            )
        )
    with pytest.raises(ValueError):
        PageExportPageRequestV1(
            page_id=support.PAGE_1,
            drafts=(
                PageExportDraftSelectionRequestV1(panel_id=support.PANEL_LEFT, draft_id=DRAFT_ONE),
                PageExportDraftSelectionRequestV1(panel_id=support.PANEL_LEFT, draft_id=DRAFT_TWO),
            ),
        )
    with pytest.raises(ValueError):
        PageExportPageRequestV1(
            page_id=support.PAGE_1,
            overlays=tuple(
                PageExportOverlayRequestV1(
                    overlay_id=UUID(int=index + 1),
                    path="scripts/overlay.png",
                    sha256="0" * 64,
                )
                for index in range(PAGE_EXPORT_MAX_SELECTIONS_PER_PAGE + 1)
            ),
        )
    with pytest.raises(PageExportError) as error:
        _request(
            session,
            {"pages": [{"page_id": str(UUID(int=999)), "drafts": [], "overlays": []}]},
        )
    assert error.value.code == "invalid_data"


def test_selected_draft_is_published_and_exactly_bound(tmp_path: Path) -> None:
    _ctx, _result, session = _fixture(tmp_path)
    composition, _ = session.load_page(3)
    panel_id = composition.layout.reading_order[0]
    page = session.published.page(3)
    references = _verified_render_references(
        page, panel_id, session.revision, Workspace(session.root)
    )
    provenance = _draft_provenance(session, 3, panel_id)
    support.publish_bound_draft(
        Workspace(session.root),
        draft_id=DRAFT_ONE,
        provenance=provenance,
        references=references,
        png=support.make_png(64, 64),
    )
    support.publish_bound_draft(
        Workspace(session.root),
        draft_id=DRAFT_TWO,
        provenance=provenance,
        references=references,
        png=support.make_png(64, 64, color=(3, 4, 5)),
    )
    updated = _request(
        session,
        {
            "pages": [
                {
                    "page_id": str(composition.page_id),
                    "drafts": [{"panel_id": str(panel_id), "draft_id": str(DRAFT_TWO)}],
                    "overlays": [],
                }
            ]
        },
    )
    resolved, assets = updated.load_page(3)
    assert [item.draft_id for item in resolved.drafts] == [DRAFT_TWO]
    assert [item[0] for item in assets.draft_png] == [panel_id]
    assert resolved.drafts[0].media_id == hashlib.sha256(assets.draft_png[0][1]).hexdigest()


def test_mixed_approvals_keep_only_applicable_approved_references(tmp_path: Path) -> None:
    published = support.publish_example_project_with_mixed_approvals(tmp_path)
    _ctx, _result, session = _fixture(tmp_path, published_project=published)
    composition, _ = session.load_page(1)
    assert composition.references
    assert all(reference.approval.version == 1 for reference in composition.references)


def test_draft_bound_to_a_different_structural_preset_is_rejected(tmp_path: Path) -> None:
    _ctx, _result, session = _fixture(tmp_path)
    composition, _ = session.load_page(3)
    panel_id = composition.layout.reading_order[0]
    page = session.published.page(3)
    references = _verified_render_references(
        page, panel_id, session.revision, Workspace(session.root)
    )
    wrong = _draft_provenance(session, 3, panel_id).model_copy(
        update={"structural_manifest_id": "0" * 64, "layout_sha256": "1" * 64}
    )
    support.publish_bound_draft(
        Workspace(session.root),
        draft_id=DRAFT_ONE,
        provenance=wrong,
        references=references,
        png=support.make_png(64, 64),
    )
    updated = _request(
        session,
        {
            "pages": [
                {
                    "page_id": str(composition.page_id),
                    "drafts": [{"panel_id": str(panel_id), "draft_id": str(DRAFT_ONE)}],
                }
            ]
        },
    )
    with pytest.raises(PageExportError) as error:
        updated.load_page(3)
    assert error.value.code == "storage_error"
    assert error.value.findings[0]["code"] == "draft_mismatch"


def test_bad_overlay_and_unpublished_draft_are_reported(tmp_path: Path) -> None:
    _ctx, _result, session = _fixture(tmp_path)
    composition, _ = session.load_page(2)
    overlay = session.root / "scripts" / "overlay.png"
    overlay.write_bytes(support.make_alpha_png(960, 1440))
    digest = hashlib.sha256(overlay.read_bytes()).hexdigest()
    updated = _request(
        session,
        {
            "pages": [
                {
                    "page_id": str(composition.page_id),
                    "overlays": [
                        {
                            "overlay_id": str(OVERLAY_ID),
                            "panel_id": None,
                            "path": "scripts/overlay.png",
                            "sha256": digest,
                        }
                    ],
                }
            ]
        },
    )
    resolved, assets = updated.load_page(2)
    assert [item.overlay_id for item in resolved.overlays] == [OVERLAY_ID]
    assert assets.overlay_png[0][1] == overlay.read_bytes()

    overlay.write_bytes(support.make_alpha_png(960, 1440, color=(0, 0, 0, 64)))
    with pytest.raises(PageExportError) as error:
        updated.load_page(2)
    assert error.value.findings[0]["code"] == "overlay_mismatch"

    panel_id = composition.layout.reading_order[0]
    with pytest.raises(PageExportError) as missing:
        _request(
            session,
            {
                "pages": [
                    {
                        "page_id": str(composition.page_id),
                        "drafts": [{"panel_id": str(panel_id), "draft_id": str(DRAFT_ONE)}],
                    }
                ]
            },
        ).load_page(2)
    assert missing.value.code == "not_found"


def test_symlinked_overlay_is_rejected(tmp_path: Path) -> None:
    _ctx, _result, session = _fixture(tmp_path)
    composition, _ = session.load_page(2)
    real = session.root / "scripts" / "real.png"
    real.write_bytes(support.make_alpha_png(960, 1440))
    link = session.root / "scripts" / "link.png"
    link.symlink_to(real)
    updated = _request(
        session,
        {
            "pages": [
                {
                    "page_id": str(composition.page_id),
                    "overlays": [
                        {
                            "overlay_id": str(OVERLAY_ID),
                            "panel_id": None,
                            "path": "scripts/link.png",
                            "sha256": hashlib.sha256(real.read_bytes()).hexdigest(),
                        }
                    ],
                }
            ]
        },
    )
    with pytest.raises(PageExportError) as error:
        updated.load_page(2)
    assert error.value.findings[0]["code"] == "overlay_mismatch"
