"""Immutable page-scoped publication, isolation and verified reads."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from uuid import UUID

import pytest
import support

from nemu_graph.errors import PageExportError, StorageError
from nemu_graph.repositories.page_exports import PageExportRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.transport.workflow_runtime import export_pages, export_structural_nemu

OVERLAY_TWO = UUID("bbbbbbbb-0000-4000-8000-000000000002")
OVERLAY_THREE = UUID("bbbbbbbb-0000-4000-8000-000000000003")
MISSING_DRAFT = UUID("aaaaaaaa-0000-4000-8000-000000000099")


def _base(tmp_path: Path):
    ctx = support.publish_structural_direction_fixture(tmp_path, "chapter-story-plan-sfx.md")
    root = ctx["workspace"].root
    structural = export_structural_nemu(root, direction_id=ctx["direction_id"], preset="compact")
    support.write_page_export_request(ctx["workspace"])
    return ctx, root, structural


def _request_with_overlays(root: Path, structural) -> list[dict[str, object]]:
    from nemu_graph.transport.page_export_runtime import load_page_composition_inputs

    session = load_page_composition_inputs(
        root, structural_manifest_id=structural.manifest_id, inputs_path="scripts/page-export.json"
    )
    pages = []
    for number in (2, 3):
        composition, _ = session.load_page(number)
        path = root / "scripts" / f"overlay-{number}.png"
        path.write_bytes(support.make_alpha_png(960, 1440, color=(20 * number, 40, 60, 128)))
        pages.append(
            {
                "page_id": str(composition.page_id),
                "overlays": [
                    {
                        "overlay_id": str(OVERLAY_TWO if number == 2 else OVERLAY_THREE),
                        "panel_id": None,
                        "path": f"scripts/overlay-{number}.png",
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    }
                ],
            }
        )
    document = json.loads((root / "scripts/page-export.json").read_text(encoding="utf-8"))
    document["pages"] = pages
    (root / "scripts/page-export.json").write_text(json.dumps(document), encoding="utf-8")
    return pages


def _snapshot(root: Path, page_id: UUID) -> dict[str, tuple[bytes, int]]:
    paths = list((root / "pages/exported/page-composition" / str(page_id)).glob("*"))
    paths += list((root / "pages/layered/page-composition" / str(page_id)).glob("*"))
    return {
        str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in paths
        if path.is_file()
    }


def test_failure_before_manifest_leaves_no_visible_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ctx, root, structural = _base(tmp_path)
    before = set((root / "pages/exported/page-composition/manifests").glob("*.json"))
    original = PageExportRepository.publish_manifest

    def failing(self, manifest):
        raise StorageError("injected manifest failure")

    monkeypatch.setattr(PageExportRepository, "publish_manifest", failing)
    with pytest.raises(StorageError):
        export_pages(
            root,
            structural_manifest_id=structural.manifest_id,
            inputs_path="scripts/page-export.json",
        )
    after = set((root / "pages/exported/page-composition/manifests").glob("*.json"))
    assert after == before
    monkeypatch.setattr(PageExportRepository, "publish_manifest", original)


def test_tampered_and_missing_members_fail_verified_reads(tmp_path: Path) -> None:
    _ctx, root, structural = _base(tmp_path)
    result = export_pages(
        root,
        structural_manifest_id=structural.manifest_id,
        inputs_path="scripts/page-export.json",
    )
    repository = PageExportRepository(Workspace(root))
    manifest, _path = repository.read_verified(result.export_id)
    page = manifest.pages[0]
    png = next(member for member in page.members if member.kind == "png")
    target = root / "pages/exported/page-composition" / str(page.page_id) / (png.sha256 + ".png")
    original = target.read_bytes()
    target.write_bytes(original + b"tampered")
    with pytest.raises(StorageError):
        repository.read_verified(result.export_id)
    target.write_bytes(original)
    target.unlink()
    with pytest.raises(StorageError):
        repository.read_verified(result.export_id)
    target.write_bytes(original)
    repository.read_verified(result.export_id)


def test_single_page_export_does_not_touch_siblings(tmp_path: Path) -> None:
    _ctx, root, structural = _base(tmp_path)
    pages = _request_with_overlays(root, structural)
    first = export_pages(
        root,
        structural_manifest_id=structural.manifest_id,
        inputs_path="scripts/page-export.json",
    )
    manifest, _ = PageExportRepository(Workspace(root)).read_verified(first.export_id)
    page_two = manifest.pages[1]
    page_three = manifest.pages[2]
    sibling_before = _snapshot(root, page_three.page_id)
    kra = root / "krita" / "page-001.kra"
    kra.write_bytes(b"artist-owned-kra")
    database = (root / ".nemu/state.sqlite3").read_bytes()

    changed = root / "scripts" / "overlay-2.png"
    changed.write_bytes(support.make_alpha_png(960, 1440, color=(200, 10, 10, 128)))
    document = json.loads((root / "scripts/page-export.json").read_text(encoding="utf-8"))
    for row in document["pages"]:
        if row["page_id"] == str(page_two.page_id):
            row["overlays"][0]["sha256"] = hashlib.sha256(changed.read_bytes()).hexdigest()
    (root / "scripts/page-export.json").write_text(json.dumps(document), encoding="utf-8")

    before_paths = set((root / "pages/exported/page-composition/manifests").glob("*.json"))
    second = export_pages(
        root,
        structural_manifest_id=structural.manifest_id,
        inputs_path="scripts/page-export.json",
        page_number=2,
    )
    assert second.page_count == 1
    after_paths = set((root / "pages/exported/page-composition/manifests").glob("*.json"))
    assert len(after_paths - before_paths) == 1
    assert _snapshot(root, page_three.page_id) == sibling_before
    assert kra.read_bytes() == b"artist-owned-kra"
    assert (root / ".nemu/state.sqlite3").read_bytes() == database
    del pages


def test_selected_page_survives_corrupt_sibling_output(tmp_path: Path) -> None:
    _ctx, root, structural = _base(tmp_path)
    _request_with_overlays(root, structural)
    result = export_pages(
        root,
        structural_manifest_id=structural.manifest_id,
        inputs_path="scripts/page-export.json",
    )
    manifest, _ = PageExportRepository(Workspace(root)).read_verified(result.export_id)
    page_two = manifest.pages[1]
    page_three = manifest.pages[2]
    png = next(member for member in page_three.members if member.kind == "png")
    sibling = (
        root / "pages/exported/page-composition" / str(page_three.page_id) / (png.sha256 + ".png")
    )
    sibling.write_bytes(b"corrupt")
    second = export_pages(
        root,
        structural_manifest_id=structural.manifest_id,
        inputs_path="scripts/page-export.json",
        page_number=2,
    )
    assert second.page_count == 1
    assert sibling.read_bytes() == b"corrupt"
    assert page_two.page_id in {
        page.page_id
        for page in PageExportRepository(Workspace(root)).read_verified(second.export_id)[0].pages
    }


def test_all_page_run_fails_on_invalid_sibling_optional_input(tmp_path: Path) -> None:
    _ctx, root, structural = _base(tmp_path)
    pages = _request_with_overlays(root, structural)
    (root / "scripts" / "overlay-3.png").unlink()
    with pytest.raises(PageExportError) as error:
        export_pages(
            root,
            structural_manifest_id=structural.manifest_id,
            inputs_path="scripts/page-export.json",
        )
    assert error.value.code == "invalid_data"
    assert error.value.findings[0]["code"] == "overlay_mismatch"
    assert pages


def test_repeat_export_reuses_members_and_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _ctx, root, structural = _base(tmp_path)
    export_pages(
        root,
        structural_manifest_id=structural.manifest_id,
        inputs_path="scripts/page-export.json",
    )
    with caplog.at_level(logging.DEBUG, logger="nemu_graph.transport.page_export_runtime"):
        export_pages(
            root,
            structural_manifest_id=structural.manifest_id,
            inputs_path="scripts/page-export.json",
        )
    events = [getattr(record, "event", None) for record in caplog.records]
    assert "page_export_member_reused" in events


def test_selected_and_all_exports_share_common_members(tmp_path: Path) -> None:
    _ctx, root, structural = _base(tmp_path)
    all_result = export_pages(
        root,
        structural_manifest_id=structural.manifest_id,
        inputs_path="scripts/page-export.json",
    )
    selected_result = export_pages(
        root,
        structural_manifest_id=structural.manifest_id,
        inputs_path="scripts/page-export.json",
        page_number=2,
    )
    repository = PageExportRepository(Workspace(root))
    all_manifest, _ = repository.read_verified(all_result.export_id)
    selected_manifest, _ = repository.read_verified(selected_result.export_id)
    all_members = {member.kind: member for member in all_manifest.pages[1].members}
    selected_members = {member.kind: member for member in selected_manifest.pages[0].members}
    assert all_members == selected_members


def test_selected_page_skips_invalid_sibling_optional_input(tmp_path: Path) -> None:
    _ctx, root, structural = _base(tmp_path)
    _request_with_overlays(root, structural)
    (root / "scripts" / "overlay-3.png").unlink()
    result = export_pages(
        root,
        structural_manifest_id=structural.manifest_id,
        inputs_path="scripts/page-export.json",
        page_number=2,
    )
    assert result.page_count == 1


def test_unknown_draft_selector_is_reported_without_output(tmp_path: Path) -> None:
    _ctx, root, structural = _base(tmp_path)
    from nemu_graph.transport.page_export_runtime import load_page_composition_inputs

    session = load_page_composition_inputs(
        root, structural_manifest_id=structural.manifest_id, inputs_path="scripts/page-export.json"
    )
    composition, _ = session.load_page(2)
    panel_id = composition.layout.reading_order[0]
    document = json.loads((root / "scripts/page-export.json").read_text(encoding="utf-8"))
    document["pages"] = [
        {
            "page_id": str(composition.page_id),
            "drafts": [{"panel_id": str(panel_id), "draft_id": str(MISSING_DRAFT)}],
        }
    ]
    (root / "scripts/page-export.json").write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(PageExportError) as error:
        export_pages(
            root,
            structural_manifest_id=structural.manifest_id,
            inputs_path="scripts/page-export.json",
        )
    assert error.value.code == "not_found"
