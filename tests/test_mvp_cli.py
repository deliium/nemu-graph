"""Offline public-command tests for v1-14 project initialization and planning."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import UUID, uuid4

import mvp_support
import support

from nemu_graph.domain.assets import AssetManifest
from nemu_graph.domain.project_codec import encode_json
from nemu_graph.domain.values import SourceProvenance
from nemu_graph.domain.visual_bible import Character, VisualBible
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.workspace import Workspace


def _write_assets(root: Path, payload: AssetManifest) -> str:
    relative = "scripts/assets.json"
    path = root / relative
    path.write_bytes(encode_json(payload))
    return relative


def _empty_manifest(project_id: str, revision_id: str, **kwargs: object) -> AssetManifest:
    character = Character(
        id=uuid4(),
        version=1,
        source=SourceProvenance(kind="authored"),
        name="Aoi",
        description="Rain-soaked student.",
    )
    visual = kwargs.pop("visual_bible", VisualBible(characters=(character,)))
    return AssetManifest(
        schema_version=1,
        project_id=project_id,  # type: ignore[arg-type]
        revision_id=revision_id,  # type: ignore[arg-type]
        visual_bible=visual,  # type: ignore[arg-type]
        **kwargs,  # type: ignore[arg-type]
    )


def test_init_is_deterministic_and_repeat_is_a_noop(tmp_path: Path) -> None:
    root = tmp_path / "project"
    first = mvp_support.init_project(root)
    project_file = (root / "project.json").read_bytes()
    database_before = hashlib.sha256((root / ".nemu/state.sqlite3").read_bytes()).hexdigest()
    second = mvp_support.init_project(root)
    assert first == second
    assert (root / "project.json").read_bytes() == project_file
    assert hashlib.sha256((root / ".nemu/state.sqlite3").read_bytes()).hexdigest() == (
        database_before
    )
    store = SQLiteProjectStore.open_existing(
        Workspace(root), FilesystemArtifactStore(Workspace(root))
    )
    revision = store.load_project_revision(UUID(first["revision_id"]))
    assert str(revision.project.id) == first["project_id"]
    assert str(revision.project.chapters[0].id) == first["chapter_id"]
    assert revision.project.chapters[0].pages == ()


def test_init_rejects_nonproject_and_unsafe_inputs(tmp_path: Path) -> None:
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "notes.txt").write_text("not a project")
    code, _payload, stderr = mvp_support.run_cli(
        "init",
        "--project-root",
        str(occupied),
        "--title",
        "Title",
        "--chapter-title",
        "Chapter",
    )
    assert code == 2
    assert "invalid_data" in stderr

    code, _payload, stderr = mvp_support.run_cli(
        "init",
        "--project-root",
        str(tmp_path / "blank"),
        "--title",
        "   ",
        "--chapter-title",
        "Chapter",
    )
    assert code == 2
    assert "invalid_data" in stderr


def test_init_rejects_conflicting_identity_and_preserves_krita(tmp_path: Path) -> None:
    root = tmp_path / "project"
    first = mvp_support.init_project(root)
    code, _payload, stderr = mvp_support.run_cli(
        "init",
        "--project-root",
        str(root),
        "--title",
        "Another title",
        "--chapter-title",
        "The Last Bus",
    )
    assert code == 2
    assert "workflow_conflict" in stderr
    assert first["project_id"]

    sentinel = root / "krita" / "artist.kra"
    sentinel.write_bytes(b"artist-owned")
    digest = hashlib.sha256(sentinel.read_bytes()).hexdigest()
    mvp_support.init_project(root)
    assert hashlib.sha256(sentinel.read_bytes()).hexdigest() == digest


def test_catalog_bootstrap_publishes_one_child_and_replays(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init = mvp_support.init_project(root)
    manifest = _empty_manifest(init["project_id"], init["head_revision_id"])
    relative = _write_assets(root, manifest)
    project_before = (root / "project.json").read_bytes()
    editor_path = next(root.glob("storyboard/revisions/*/editor-map.json"))
    editor_before = editor_path.read_bytes()

    code, payload, stderr = mvp_support.run_cli(
        "catalog",
        "bootstrap",
        "--project-root",
        str(root),
        "--expected-head",
        init["head_revision_id"],
        "--assets",
        relative,
    )
    assert code == 0, stderr
    assert isinstance(payload, dict)
    assert payload["revision_id"] != init["revision_id"]
    assert payload["head_revision_id"] == payload["revision_id"]
    assert (root / "project.json").read_bytes() == project_before
    assert editor_path.read_bytes() == editor_before

    code, replay, stderr = mvp_support.run_cli(
        "catalog",
        "bootstrap",
        "--project-root",
        str(root),
        "--expected-head",
        init["head_revision_id"],
        "--assets",
        relative,
    )
    assert code == 0, stderr
    assert replay == payload

    competing = _empty_manifest(init["project_id"], str(payload["revision_id"]))
    _write_assets(root, competing)
    code, _payload, stderr = mvp_support.run_cli(
        "catalog",
        "bootstrap",
        "--project-root",
        str(root),
        "--expected-head",
        str(payload["revision_id"]),
        "--assets",
        relative,
    )
    assert code == 2
    assert "workflow_conflict" in stderr


def test_catalog_bootstrap_rejects_imported_approvals(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init = mvp_support.init_project(root)
    manifest = _empty_manifest(
        init["project_id"],
        init["head_revision_id"],
        visual_bible=support.visual_bible_catalog(),
    )
    relative = _write_assets(root, manifest)
    code, _payload, stderr = mvp_support.run_cli(
        "catalog",
        "bootstrap",
        "--project-root",
        str(root),
        "--expected-head",
        init["head_revision_id"],
        "--assets",
        relative,
    )
    assert code == 2
    assert "invalid_data" in stderr


def test_plan_story_only_then_full_and_repeat(tmp_path: Path) -> None:
    root = tmp_path / "project"
    init = mvp_support.init_project(root)
    run_id = uuid4()
    story = mvp_support.plan_fixture(root, init, run_id=run_id, story_only=True)
    assert story.status == "completed"
    assert story.stage == "story_plan"
    assert story.story_plan_id is not None
    assert story.continuity_run_id is None

    full = mvp_support.plan_fixture(root, init, run_id=run_id)
    assert full.status == "completed", full
    assert full.stage == "direction"
    assert full.story_plan_id == story.story_plan_id
    assert full.direction_id is not None

    replay = mvp_support.plan_fixture(root, init, run_id=run_id)
    assert replay.to_dict() == full.to_dict()

    evidence = root / "scripts" / "nemu-generated" / "continuity" / f"{story.story_plan_id}.json"
    assert evidence.is_file()
    document = json.loads(evidence.read_text(encoding="utf-8"))
    assert document["story_plan_id"] == story.story_plan_id
    assert document["facts"] == []
