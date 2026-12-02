"""Offline CLI acceptance for layered page composition and export."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from uuid import UUID

import pytest
import support

from nemu_graph.cli import main
from nemu_graph.domain.render_drafts import ArtFrameV1, RenderProvenanceV1
from nemu_graph.errors import PageExportError
from nemu_graph.repositories.page_exports import PageExportRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.transport.page_export_runtime import load_page_composition_inputs
from nemu_graph.transport.render_runtime import _verified_render_references
from nemu_graph.transport.workflow_runtime import export_structural_nemu

DRAFT_ID = UUID("aaaaaaaa-0000-4000-8000-000000000001")
OVERLAY_ID = UUID("bbbbbbbb-0000-4000-8000-000000000001")


def _published(tmp_path: Path, *, font: bool = True):
    ctx = support.publish_structural_direction_fixture(tmp_path, "chapter-story-plan-sfx.md")
    root = ctx["workspace"].root
    structural = export_structural_nemu(root, direction_id=ctx["direction_id"], preset="compact")
    support.write_page_export_request(ctx["workspace"], font=font)
    return ctx, root, structural


def _run(*arguments: str) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = main(list(arguments))
    return code, stdout.getvalue(), stderr.getvalue()


def _prepare_page_three(root: Path, structural) -> None:
    session = load_page_composition_inputs(
        root,
        structural_manifest_id=structural.manifest_id,
        inputs_path="scripts/page-export.json",
    )
    composition, _ = session.load_page(3)
    panel_id = composition.layout.reading_order[0]
    page = session.published.page(3)
    references = _verified_render_references(page, panel_id, session.revision, Workspace(root))
    panel = next(item for item in composition.layout.panels if item.panel_id == panel_id)
    reference = session.published.manifest.pages[2]
    provenance = RenderProvenanceV1(
        target_kind="panel",
        project_id=session.manifest.project_id,
        chapter_id=session.manifest.chapter_id,
        visual_revision_id=composition.visual_revision_id,
        direction_id=session.manifest.direction_id,
        page_sha256=reference.page_sha256,
        seed_sha256=reference.seed_sha256,
        continuity_id=page.continuity_id,
        structural_manifest_id=session.structural_manifest_id,
        layout_sha256=session.manifest.pages[2].layout_sha256,
        panel_art_frame=ArtFrameV1(
            x=panel.art.x,
            y=panel.art.y,
            width=panel.art.width,
            height=panel.art.height,
        ),
        source_sha256="1" * 64,
        prompt_sha256="2" * 64,
        logical_target=f"panel:{session.manifest.direction_id}:3:{panel_id}",
    )
    support.publish_bound_draft(
        Workspace(root),
        draft_id=DRAFT_ID,
        provenance=provenance,
        references=references,
        png=support.make_png(64, 64),
    )
    overlay = root / "scripts" / "overlay.png"
    overlay.write_bytes(
        support.make_alpha_png(panel.rect.width, panel.rect.height, color=(20, 120, 220, 120))
    )
    document = json.loads((root / "scripts/page-export.json").read_text(encoding="utf-8"))
    document["pages"] = [
        {
            "page_id": str(composition.page_id),
            "drafts": [{"panel_id": str(panel_id), "draft_id": str(DRAFT_ID)}],
            "overlays": [
                {
                    "overlay_id": str(OVERLAY_ID),
                    "panel_id": str(panel_id),
                    "path": "scripts/overlay.png",
                    "sha256": hashlib.sha256(overlay.read_bytes()).hexdigest(),
                }
            ],
        }
    ]
    (root / "scripts/page-export.json").write_text(json.dumps(document), encoding="utf-8")


def test_cli_exports_all_pages_and_page_three_has_seven_groups(tmp_path: Path) -> None:
    _ctx, root, structural = _published(tmp_path)
    _prepare_page_three(root, structural)
    code, stdout, stderr = _run(
        "page-export",
        "--project-root",
        str(root),
        "--structural-manifest-id",
        structural.manifest_id,
        "--inputs",
        "scripts/page-export.json",
    )
    assert code == 0, stderr
    payload = json.loads(stdout)
    assert payload["page_count"] == 3
    repository = PageExportRepository(Workspace(root))
    manifest, path = repository.read_verified(payload["export_id"])
    assert path == payload["manifest_path"]
    page_three = manifest.pages[2]
    assert page_three.drafts and page_three.overlays
    layers = next(member for member in page_three.members if member.kind == "layers")
    layer_map = repository.read_page_map(page_three.page_id, layers)
    roles = {row.role for row in layer_map.rows if row.kind == "group"}
    assert roles == {
        "author_overlays",
        "sfx",
        "balloons_and_captions",
        "panel_borders",
        "structural_guides",
        "generated_drafts",
        "paper",
    }
    author = [row for row in layer_map.rows if row.owner == "artist"]
    assert author and all(row.role == "author_overlays" for row in author)
    ora_member = next(member for member in page_three.members if member.kind == "ora")
    ora_path = (
        root
        / "pages/layered/page-composition"
        / str(page_three.page_id)
        / f"{ora_member.sha256}.ora"
    )
    with zipfile.ZipFile(ora_path) as archive:
        stack = ET.fromstring(archive.read("stack.xml")).find("stack")
        assert stack is not None
        visibility = {group.attrib["name"]: group.attrib["visibility"] for group in stack}
    assert visibility["Author Overlays"] == "visible"
    assert visibility["Structural Guides"] == "hidden"
    text_member = next(member for member in page_three.members if member.kind == "text")
    text = repository.read_page_text(page_three.page_id, text_member)
    assert [item.text for item in text.items] == ["ザアア", "「また明日」"]
    assert text.items[0].lines[0].display_text


def test_cli_repeat_is_identical_and_selected_page_is_scoped(tmp_path: Path) -> None:
    _ctx, root, structural = _published(tmp_path)
    first = _run(
        "page-export",
        "--project-root",
        str(root),
        "--structural-manifest-id",
        structural.manifest_id,
        "--inputs",
        "scripts/page-export.json",
    )
    second = _run(
        "page-export",
        "--project-root",
        str(root),
        "--structural-manifest-id",
        structural.manifest_id,
        "--inputs",
        "scripts/page-export.json",
    )
    assert first == second
    selected = _run(
        "page-export",
        "--project-root",
        str(root),
        "--structural-manifest-id",
        structural.manifest_id,
        "--inputs",
        "scripts/page-export.json",
        "--page",
        "2",
    )
    assert selected[0] == 0, selected[2]
    payload = json.loads(selected[1])
    assert payload["page_count"] == 1


def test_text_free_page_exports_without_a_font(tmp_path: Path) -> None:
    _ctx, root, structural = _published(tmp_path, font=False)
    code, stdout, stderr = _run(
        "page-export",
        "--project-root",
        str(root),
        "--structural-manifest-id",
        structural.manifest_id,
        "--inputs",
        "scripts/page-export.json",
        "--page",
        "1",
    )
    assert code == 0, stderr
    payload = json.loads(stdout)
    manifest, _path = PageExportRepository(Workspace(root)).read_verified(payload["export_id"])
    assert manifest.pages[0].font is None
    assert manifest.pages[0].page_number == 1


def test_text_page_without_font_fails_with_bounded_diagnostic(tmp_path: Path) -> None:
    _ctx, root, structural = _published(tmp_path, font=False)
    code, stdout, stderr = _run(
        "page-export",
        "--project-root",
        str(root),
        "--structural-manifest-id",
        structural.manifest_id,
        "--inputs",
        "scripts/page-export.json",
        "--page",
        "2",
        "--log-level",
        "DEBUG",
    )
    assert code == 2
    assert stdout == ""
    diagnostic = json.loads(stderr.splitlines()[-1])
    assert diagnostic["error_code"] == "invalid_data"
    assert diagnostic["findings"][0]["code"] == "font_required"
    assert "page_export_failed" in stderr


def test_malformed_overlay_reports_one_diagnostic(tmp_path: Path) -> None:
    _ctx, root, structural = _published(tmp_path)
    session = load_page_composition_inputs(
        root,
        structural_manifest_id=structural.manifest_id,
        inputs_path="scripts/page-export.json",
    )
    composition, _ = session.load_page(2)
    bad = root / "scripts" / "bad.png"
    bad.write_bytes(b"not a png")
    document = json.loads((root / "scripts/page-export.json").read_text(encoding="utf-8"))
    document["pages"] = [
        {
            "page_id": str(composition.page_id),
            "overlays": [
                {
                    "overlay_id": str(OVERLAY_ID),
                    "panel_id": None,
                    "path": "scripts/bad.png",
                    "sha256": hashlib.sha256(bad.read_bytes()).hexdigest(),
                }
            ],
        }
    ]
    (root / "scripts/page-export.json").write_text(json.dumps(document), encoding="utf-8")
    code, stdout, stderr = _run(
        "page-export",
        "--project-root",
        str(root),
        "--structural-manifest-id",
        structural.manifest_id,
        "--inputs",
        "scripts/page-export.json",
        "--page",
        "2",
    )
    assert code == 2
    assert stdout == ""
    diagnostic = json.loads(stderr.splitlines()[-1])
    assert diagnostic["findings"][0]["code"] == "invalid_layer_png"


def test_missing_export_codecs_exit_two_and_help_still_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ctx, root, structural = _published(tmp_path)
    from nemu_graph.cli import _build_parser

    assert "page-export" in _build_parser().format_help()
    monkeypatch.setitem(sys.modules, "PIL", None)
    session_error = PageExportError("invalid_data", "page export codecs are unavailable")
    assert session_error.code == "invalid_data"
    code, stdout, stderr = _run(
        "page-export",
        "--project-root",
        str(root),
        "--structural-manifest-id",
        structural.manifest_id,
        "--inputs",
        "scripts/page-export.json",
    )
    assert code == 2
    assert stdout == ""
    assert "invalid_data" in stderr


def test_missing_export_codecs_in_subprocess_keep_help_and_exit_two(tmp_path: Path) -> None:
    script = """
import sys

class Blocker:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "PIL" or fullname.startswith("PIL.") or fullname == "fontTools" or fullname.startswith("fontTools."):
            raise ModuleNotFoundError(fullname)
        return None

sys.meta_path.insert(0, Blocker())
from nemu_graph.cli import main
raise SystemExit(
    main(
        [
            "page-export",
            "--project-root",
            sys.argv[1],
            "--structural-manifest-id",
            "0" * 64,
            "--inputs",
            "scripts/page-export.json",
        ]
    )
)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 2, result.stderr
    assert "invalid_data" in result.stderr

    help_script = """
import sys

class Blocker:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "PIL" or fullname.startswith("PIL.") or fullname == "fontTools" or fullname.startswith("fontTools."):
            raise ModuleNotFoundError(fullname)
        return None

sys.meta_path.insert(0, Blocker())
from nemu_graph.cli import main
raise SystemExit(main(["page-export", "--help"]))
"""
    help_result = subprocess.run(
        [sys.executable, "-c", help_script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert help_result.returncode == 0, help_result.stderr
    assert "page-export" in help_result.stdout


def test_krita_acceptance_package(tmp_path: Path) -> None:
    """Write the exact acceptance manifest and ORA paths for manual Krita open."""

    _ctx, root, structural = _published(tmp_path)
    _prepare_page_three(root, structural)
    code, stdout, stderr = _run(
        "page-export",
        "--project-root",
        str(root),
        "--structural-manifest-id",
        structural.manifest_id,
        "--inputs",
        "scripts/page-export.json",
        "--page",
        "3",
    )
    assert code == 0, stderr
    payload = json.loads(stdout)
    manifest, _path = PageExportRepository(Workspace(root)).read_verified(payload["export_id"])
    page = manifest.pages[0]
    ora = next(member for member in page.members if member.kind == "ora")
    target = root / "pages/layered/page-composition" / str(page.page_id) / f"{ora.sha256}.ora"
    assert target.is_file()
    receipt = root / "page-export-acceptance.json"
    receipt.write_text(
        json.dumps(
            {
                "workspace": str(root),
                "export_id": payload["export_id"],
                "page": page.page_number,
                "ora": str(target),
                "png": str(
                    root
                    / "pages/exported/page-composition"
                    / str(page.page_id)
                    / f"{next(member for member in page.members if member.kind == 'png').sha256}.png"
                ),
            }
        ),
        encoding="utf-8",
    )
    assert json.loads(receipt.read_text(encoding="utf-8"))["ora"] == str(target)
