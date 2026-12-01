"""Real offline CLI acceptance for deterministic structural nemu export."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import support

from nemu_graph.cli import main
from nemu_graph.domain.structural_nemu import (
    LayoutDiagnosticV1,
    StructuralPageResultV1,
)
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workspace import Workspace


def _run(root: Path, direction_id: str, *extra: str) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = main(
            [
                "structural-nemu",
                "--project-root",
                str(root),
                "--direction-id",
                direction_id,
                *extra,
            ]
        )
    return code, stdout.getvalue(), stderr.getvalue()


def _manifest_files(root: Path) -> list[Path]:
    base = root / "pages" / "exported" / "structural-nemu" / "manifests"
    return sorted(base.glob("*.json")) if base.exists() else []


def _all_export_files(root: Path) -> list[Path]:
    base = root / "pages" / "exported" / "structural-nemu"
    return sorted(path for path in base.rglob("*") if path.is_file()) if base.exists() else []


def _exported(root: Path, direction_id: str, preset: str = "manga"):
    code, stdout, stderr = _run(root, direction_id, "--preset", preset)
    assert code == 0, stderr
    payload = json.loads(stdout)
    store = StructuralExportRepository(Workspace(root))
    return payload, store.read_manifest(payload["manifest_id"]), store


def test_cli_repeat_is_byte_identical_and_reuses_pages(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path, "chapter-story-plan-sfx.md")
    root = ctx["workspace"].root
    first_code, first_stdout, first_stderr = _run(root, ctx["direction_id"])
    assert first_code == 0, first_stderr
    first = json.loads(first_stdout)
    files_before = _all_export_files(root)
    second_code, second_stdout, second_stderr = _run(root, ctx["direction_id"])
    assert second_code == 0, second_stderr
    assert second_stdout == first_stdout
    assert _all_export_files(root) == files_before
    assert first["page_count"] >= 2
    assert Path(root, first["manifest_path"]).is_file()


def test_cli_redirect_changes_one_page_and_preserves_siblings(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path, redirect_page=2)
    root = ctx["workspace"].root
    _payload, parent, _store = _exported(root, ctx["direction_id"])
    _payload, child, _store = _exported(root, ctx["redirected_direction_id"])
    assert parent.pages[1] != child.pages[1]
    assert parent.pages[0] == child.pages[0]
    assert parent.pages[2] == child.pages[2]


def test_cli_preset_changes_fingerprints_not_source_identity(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    root = ctx["workspace"].root
    _payload, manga, _store = _exported(root, ctx["direction_id"], "manga")
    _payload, compact, _store = _exported(root, ctx["direction_id"], "compact")
    assert [page.page_id for page in manga.pages] == [page.page_id for page in compact.pages]
    assert all(
        left.input_sha256 != right.input_sha256
        for left, right in zip(manga.pages, compact.pages, strict=True)
    )


def test_cli_svg_order_matches_direction_and_ledger(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path, "chapter-story-plan-sfx.md")
    root = ctx["workspace"].root
    _payload, manifest, _store = _exported(root, ctx["direction_id"])
    from nemu_graph.transport.workflow_runtime import load_structural_inputs

    chapter = load_structural_inputs(
        root,
        direction_id=ctx["direction_id"],
        preset="manga",
    )
    for ref in manifest.pages:
        svg_path = root / "pages" / "exported" / "structural-nemu" / "svg" / f"{ref.svg_sha256}.svg"
        root_node = ET.fromstring(svg_path.read_bytes())
        panel_nodes = [
            node
            for node in root_node.iter()
            if node.tag.endswith("g") and node.attrib.get("id", "").startswith("panel-")
        ]
        assert [int(node.attrib["data-rtl-ordinal"]) for node in panel_nodes] == list(
            range(1, len(panel_nodes) + 1)
        )
        descriptions = [node.text or "" for node in root_node.iter() if node.tag.endswith("desc")]
        projected = next(page for page in chapter.pages if page.page_number == ref.page_number)
        assert descriptions == [text.text for panel in projected.panels for text in panel.texts]
        source = next(
            item for item in ctx["direction"].manifest.pages if item.page_number == ref.page_number
        )
        assert source.page_sha256 == ref.source_page_sha256
    assert len(chapter.pages) == len(manifest.pages)


def test_cli_log_level_emits_allowlisted_structural_events(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    root = ctx["workspace"].root
    code, _stdout, stderr = _run(root, ctx["direction_id"], "--log-level", "DEBUG")
    assert code == 0, stderr
    events = [json.loads(line)["event"] for line in stderr.splitlines()]
    assert "structural_input_verified" in events
    assert "structural_page_cache" in events
    assert "structural_svg_rendered" in events
    assert "structural_manifest_published" in events

    quiet_code, _quiet_stdout, quiet_stderr = _run(root, ctx["direction_id"])
    assert quiet_code == 0
    assert quiet_stderr == ""


def test_cli_layout_failure_emits_one_event_and_one_diagnostic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    root = ctx["workspace"].root
    import nemu_graph.transport.workflow_runtime as runtime

    real_layout = runtime.layout_page

    def failing(page):
        if page.page_number == 2:
            return StructuralPageResultV1(
                findings=(
                    LayoutDiagnosticV1(
                        code="page_overfull",
                        severity="blocking",
                        page_number=2,
                        message="page cannot fit all panels and lettering",
                        remedy="choose the manga preset or revise page size",
                        capacity_unit="panels",
                        required=9,
                        available=8,
                    ),
                )
            )
        return real_layout(page)

    monkeypatch.setattr(runtime, "layout_page", failing)
    code, stdout, stderr = _run(root, ctx["direction_id"], "--log-level", "ERROR")
    assert code == 2
    assert stdout == ""
    lines = stderr.splitlines()
    assert len(lines) == 2
    records = [json.loads(line) for line in lines]
    assert records[0]["event"] == "structural_nemu_failed"
    assert records[0]["error_code"] == "invalid_data"
    assert records[1]["error_code"] == "invalid_data"
    assert records[1]["failed_pages"][0]["page_number"] == 2


def test_cli_verified_cache_hit_skips_layout_and_rendering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    root = ctx["workspace"].root
    _payload, _manifest, _store = _exported(root, ctx["direction_id"])

    import nemu_graph.transport.workflow_runtime as runtime

    def forbidden(*args, **kwargs):
        raise AssertionError("layout or SVG generation ran for a verified cache hit")

    monkeypatch.setattr(runtime, "layout_page", forbidden)
    monkeypatch.setattr(runtime, "render_structural_svg", forbidden)
    code, stdout, stderr = _run(root, ctx["direction_id"])
    assert code == 0, stderr
    assert json.loads(stdout)["page_count"] >= 2


def test_cli_overfull_page_emits_bounded_diagnostic_without_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    root = ctx["workspace"].root
    import nemu_graph.transport.workflow_runtime as runtime

    real_layout = runtime.layout_page

    def failing(page):
        if page.page_number == 2:
            return StructuralPageResultV1(
                findings=(
                    LayoutDiagnosticV1(
                        code="page_overfull",
                        severity="blocking",
                        page_number=2,
                        message="page cannot fit all panels and lettering",
                        remedy="choose the manga preset or revise page size",
                        capacity_unit="panels",
                        required=9,
                        available=8,
                    ),
                )
            )
        return real_layout(page)

    monkeypatch.setattr(runtime, "layout_page", failing)
    code, stdout, stderr = _run(root, ctx["direction_id"])
    assert code == 2
    assert stdout == ""
    payload = json.loads(stderr.strip().splitlines()[-1])
    assert payload["error_code"] == "invalid_data"
    assert payload["failed_pages"][0]["page_number"] == 2
    assert payload["failed_pages"][0]["findings"][0]["code"] == "page_overfull"
    assert _manifest_files(root) == []
    assert _all_export_files(root) == []


def test_cli_fixed_error_before_writes_for_tampered_seed(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    root = ctx["workspace"].root
    from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository

    repository = WorkflowRuntimeRepository(root)
    # Mutate one stored seed without updating the manifest pin.
    import sqlite3

    with sqlite3.connect(repository.paths.effects) as connection:
        connection.execute(
            "UPDATE workflow_direction_seed SET payload = ? WHERE run_id = ? AND page_number = ?",
            (b"{}\n", str(support.STRUCTURAL_DIRECTION_RUN_ID), 2),
        )
    code, stdout, stderr = _run(root, ctx["direction_id"])
    assert code == 1
    assert stdout == ""
    assert "nemu: storage_error" in stderr
    assert _manifest_files(root) == []


def test_cli_unknown_direction_is_a_validation_error(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    code, stdout, stderr = _run(ctx["workspace"].root, "f" * 64)
    assert code == 2
    assert stdout == ""
    assert "nemu: not_found" in stderr
    assert _manifest_files(ctx["workspace"].root) == []


def test_cli_unready_direction_is_a_validation_error(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    root = ctx["workspace"].root
    import sqlite3

    from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository

    repository = WorkflowRuntimeRepository(root)
    with sqlite3.connect(repository.paths.effects) as connection:
        connection.execute(
            "DELETE FROM workflow_effect WHERE run_id = ?",
            (str(support.STRUCTURAL_DIRECTION_RUN_ID),),
        )
    code, stdout, stderr = _run(root, ctx["direction_id"])
    assert code == 2
    assert stdout == ""
    assert "nemu: direction_not_ready" in stderr
    assert _manifest_files(root) == []


def test_cli_does_not_touch_editor_or_workflow_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    root = ctx["workspace"].root
    editor = next(root.glob("storyboard/revisions/*/editor-map.json"))
    before = hashlib.sha256(editor.read_bytes()).hexdigest()
    import nemu_graph.transport.workflow_runtime as runtime

    def forbidden(*args, **kwargs):
        raise AssertionError("provider or workflow service was used")

    monkeypatch.setattr(runtime, "open_workflow_service", forbidden)
    monkeypatch.setattr(runtime, "build_llm_provider", forbidden)
    code, _stdout, stderr = _run(root, ctx["direction_id"])
    assert code == 0, stderr
    assert hashlib.sha256(editor.read_bytes()).hexdigest() == before


def test_module_help_smoke() -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    completed = subprocess.run(
        [sys.executable, "-m", "nemu_graph", "structural-nemu", "--help"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert completed.returncode == 0
    assert "--direction-id" in completed.stdout
    assert "--preset" in completed.stdout
