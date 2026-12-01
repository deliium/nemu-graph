"""Chapter export integration for structural Nemu inputs."""

from __future__ import annotations

from pathlib import Path

import support

from nemu_graph.domain.structural_nemu import chapter_input_fingerprint
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.transport.workflow_runtime import (
    export_structural_nemu,
    load_structural_inputs,
)


def test_no_approval_project_is_equally_valid(tmp_path: Path) -> None:
    workspace, revision_id = support.publish_example_project_without_approvals(tmp_path / "project")
    ctx = support.publish_structural_direction_fixture(
        tmp_path / "direction",
        published_project=(workspace, revision_id),
    )
    chapter = load_structural_inputs(
        workspace.root,
        direction_id=ctx["direction_id"],
        preset="manga",
    )
    assert len(chapter.pages) == 3
    assert any(
        text.text == "「待った？」"
        for page in chapter.pages
        for panel in page.panels
        for text in panel.texts
    )
    exported = export_structural_nemu(
        workspace.root,
        direction_id=ctx["direction_id"],
        preset="manga",
    )
    assert len(exported.manifest.pages) == len(chapter.pages)


def test_mixed_approval_project_is_equally_valid(tmp_path: Path) -> None:
    workspace, revision_id = support.publish_example_project_with_mixed_approvals(
        tmp_path / "mixed"
    )
    reader = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
    assets = reader.load_project_revision(revision_id).assets
    assert {entry.status for entry in assets.visual_bible.entries} == {"approved", "draft"}
    assert assets.visual_bible.approvals

    ctx = support.publish_structural_direction_fixture(
        tmp_path / "direction",
        published_project=(workspace, revision_id),
    )
    chapter = load_structural_inputs(
        workspace.root,
        direction_id=ctx["direction_id"],
        preset="manga",
    )
    assert len(chapter.pages) == 3
    exported = export_structural_nemu(
        workspace.root,
        direction_id=ctx["direction_id"],
        preset="manga",
    )
    assert len(exported.manifest.pages) == len(chapter.pages)


def test_chapter_fingerprint_is_stable_for_same_inputs(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    first = export_structural_nemu(
        ctx["workspace"].root,
        direction_id=ctx["direction_id"],
        preset="manga",
    )
    second = export_structural_nemu(
        ctx["workspace"].root,
        direction_id=ctx["direction_id"],
        preset="manga",
    )
    assert first.manifest_id == second.manifest_id
    assert chapter_input_fingerprint(first.manifest) == first.manifest.input_sha256
