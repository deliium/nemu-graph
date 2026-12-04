"""Executable-level acceptance for the installed V1 fixture journey."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID

import mvp_support
import support
from conftest import clean_environment

from nemu_graph.domain.editor_bindings import EditorBindingsV1
from nemu_graph.repositories.editor_bindings import EditorBindingsRepository
from nemu_graph.repositories.page_exports import PageExportRepository
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workspace import Workspace

REPO_ROOT = Path(__file__).resolve().parents[1]
NEMU_SCRIPT = Path(sys.executable).with_name("nemu")
WHEEL_VENV = os.environ.get("NEMU_INSTALLED_WHEEL") == "1"


def _child_environment() -> dict[str, str]:
    env = clean_environment()
    env.pop("PYTHONPATH", None)
    env["NEMU_LLM_PROVIDER"] = "disabled"
    env["NEMU_RENDER_BACKEND"] = "disabled"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _run(arguments: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    assert NEMU_SCRIPT.is_file(), f"installed nemu script is missing: {NEMU_SCRIPT}"
    return subprocess.run(
        [str(NEMU_SCRIPT), *arguments],
        cwd=cwd,
        env=_child_environment(),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def _json(result: subprocess.CompletedProcess[str], *, expected: int = 0) -> dict[str, object]:
    assert result.returncode == expected, (result.returncode, result.stdout, result.stderr)
    return json.loads(result.stdout)


def _assert_wheel_origin() -> None:
    if not WHEEL_VENV:
        return
    import nemu_graph

    location = Path(nemu_graph.__file__).resolve()
    assert location.is_relative_to(Path(sys.prefix).resolve()), location
    assert "site-packages" in location.parts, location


def _write_presets(root: Path) -> None:
    path = root / "scripts" / "presets.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "render_preset": {
                    "id": "baseline",
                    "recipe_id": "baseline-v1",
                    "model": "fixture",
                    "model_version": "v1",
                    "width": 512,
                    "height": 512,
                    "seed": 4242,
                },
                "export_preset": {
                    "id": "page",
                    "inputs_path": "scripts/page-export.json",
                },
            }
        ),
        encoding="utf-8",
    )


def test_installed_nemu_fixture_journey(tmp_path: Path) -> None:
    _assert_wheel_origin()
    work = tmp_path / "cwd"
    work.mkdir()
    root = tmp_path / "project"

    help_result = _run(["--help"], work)
    assert help_result.returncode == 0
    assert "usage: nemu" in help_result.stdout
    version = _run(["--version"], work)
    assert version.returncode == 0
    assert version.stdout.startswith("nemu ")

    init = _json(
        _run(
            [
                "init",
                "--project-root",
                str(root),
                "--title",
                "NemuGraph MVP",
                "--chapter-title",
                "The Last Bus",
            ],
            work,
        )
    )
    assert {"project_id", "chapter_id", "head_revision_id"} <= set(init)

    cold_script = mvp_support.copy_chapter(root, "cold.md")
    cold = _run(
        [
            "plan",
            "--project-root",
            str(root),
            "--chapter-id",
            str(init["chapter_id"]),
            "--revision-id",
            str(init["head_revision_id"]),
            "--run-id",
            "f0000000-aaaa-4aaa-8aaa-f00000000000",
            "--script",
            cold_script,
            "--max-pages",
            "12",
        ],
        work,
    )
    assert cold.returncode != 0
    assert "generation_not_configured" in cold.stderr
    assert not any((root / "pages" / "exported").rglob("*.json"))
    assert not any((root / "renders").rglob("*.png"))

    fixture_plan = mvp_support.plan_fixture(root, init)
    assert fixture_plan.status == "completed", fixture_plan
    assert fixture_plan.direction_id is not None

    replay = _json(
        _run(
            [
                "plan",
                "--project-root",
                str(root),
                "--chapter-id",
                str(init["chapter_id"]),
                "--revision-id",
                str(init["head_revision_id"]),
                "--run-id",
                str(fixture_plan.run_id),
                "--script",
                "scripts/chapter.md",
                "--max-pages",
                "12",
            ],
            work,
        )
    )
    assert replay["status"] == "completed"
    assert replay["direction_id"] == fixture_plan.direction_id

    built = _json(
        _run(
            [
                "build",
                "--project-root",
                str(root),
                "--mode",
                "structural",
                "--direction-id",
                str(fixture_plan.direction_id),
            ],
            work,
        )
    )
    manifest_id = str(built["manifest_id"])
    assert built["page_count"] == 4

    workspace = Workspace(root)
    structural = StructuralExportRepository(workspace)
    manifest = structural.read_manifest(manifest_id)
    assert manifest.reading_direction == "rtl"
    assert len(manifest.pages) == 4
    panel_total = 0
    svg_bytes: dict[int, bytes] = {}
    for ref in manifest.pages:
        layout = structural.read_page_layout(manifest_id, ref.page_number)
        panel_total += len(layout.panels)
        path = root / "pages/exported/structural-nemu/svg" / f"{ref.svg_sha256}.svg"
        data = path.read_bytes()
        assert hashlib.sha256(data).hexdigest() == ref.svg_sha256
        assert data.startswith(b"<svg")
        svg_bytes[ref.page_number] = data
    assert panel_total == 12

    rebuilt = _json(
        _run(
            [
                "build",
                "--project-root",
                str(root),
                "--mode",
                "structural",
                "--direction-id",
                str(fixture_plan.direction_id),
            ],
            work,
        )
    )
    assert rebuilt["manifest_id"] == manifest_id
    for ref in manifest.pages:
        path = root / "pages/exported/structural-nemu/svg" / f"{ref.svg_sha256}.svg"
        assert path.read_bytes() == svg_bytes[ref.page_number]

    support.write_page_export_request(workspace)
    exported = _json(
        _run(
            [
                "export",
                "--project-root",
                str(root),
                "--structural-manifest-id",
                manifest_id,
                "--inputs",
                "scripts/page-export.json",
            ],
            work,
        )
    )
    export_id = str(exported["export_id"])
    assert exported["page_count"] == 4
    exports = PageExportRepository(workspace)
    delivery, delivery_path = exports.read_verified(export_id)
    assert delivery_path.endswith(f"{export_id}.json")
    member_bytes: dict[tuple[str, int], bytes] = {}
    for page in delivery.pages:
        members = {member.kind: member for member in page.members}
        assert {"ora", "png", "pdf"} <= set(members)
        ora = exports.read_member(page.page_id, members["ora"])
        png = exports.read_member(page.page_id, members["png"])
        pdf = exports.read_member(page.page_id, members["pdf"])
        assert ora.startswith(b"PK")
        assert png.startswith(b"\x89PNG")
        assert pdf.startswith(b"%PDF")
        for kind in ("ora", "png", "pdf"):
            member_bytes[(kind, page.page_number)] = {
                "ora": ora,
                "png": png,
                "pdf": pdf,
            }[kind]

    reexported = _json(
        _run(
            [
                "export",
                "--project-root",
                str(root),
                "--structural-manifest-id",
                manifest_id,
                "--inputs",
                "scripts/page-export.json",
            ],
            work,
        )
    )
    assert reexported["export_id"] == export_id
    replay_delivery, _ = exports.read_verified(export_id)
    for page in replay_delivery.pages:
        members = {member.kind: member for member in page.members}
        for kind in ("ora", "png", "pdf"):
            assert (
                exports.read_member(page.page_id, members[kind])
                == member_bytes[(kind, page.page_number)]
            )

    sentinel = root / "krita" / "manual.kra"
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    sentinel.write_bytes(b"artist-owned-bytes")
    _write_presets(root)
    prepared = _json(
        _run(
            [
                "editor",
                "prepare",
                "--project-root",
                str(root),
                "--expected-head",
                str(init["head_revision_id"]),
                "--structural-manifest-id",
                manifest_id,
                "--export-id",
                export_id,
                "--bindings-out",
                "scripts/bindings.json",
                "--presets",
                "scripts/presets.json",
            ],
            work,
        )
    )
    assert prepared["structural_manifest_id"] == manifest_id
    assert prepared["export_id"] == export_id
    bindings = EditorBindingsRepository.load(workspace, bindings_path="scripts/bindings.json")
    assert isinstance(bindings.bindings, EditorBindingsV1)
    assert bindings.bindings.project_id == UUID(str(init["project_id"]))
    assert bindings.bindings.render_preset is not None
    assert bindings.bindings.render_preset.id == "baseline"
    assert bindings.bindings.render_preset.seed == 4242
    assert bindings.bindings.export_preset is not None
    assert bindings.bindings.export_preset.id == "page"
    assert bindings.bindings.chapters
    chapter_binding = bindings.bindings.chapters[0]
    assert chapter_binding.chapter_id == UUID(str(init["chapter_id"]))
    assert chapter_binding.structural_manifest_id == manifest_id
    assert chapter_binding.pages
    assert all(page.panels for page in chapter_binding.pages)
    assert sentinel.read_bytes() == b"artist-owned-bytes"
    assert not any((root / "renders").rglob("*.png"))

    before = sorted((root / "pages" / "exported").rglob("*"))
    rejected = _run(
        [
            "build",
            "--project-root",
            str(root),
            "--mode",
            "structural",
            "--direction-id",
            "0" * 64,
        ],
        work,
    )
    assert rejected.returncode != 0
    assert sorted((root / "pages" / "exported").rglob("*")) == before
