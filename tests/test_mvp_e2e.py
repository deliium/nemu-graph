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
