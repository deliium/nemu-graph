"""Versioned fixture matrix through installed CLI and composed runtime."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import pytest
import support
from test_concept_workflow import _invoke
from test_continuity_workflow import prepare, request_for

from nemu_graph.domain.concepts import concept_digest
from nemu_graph.domain.revisions import ProjectDescriptor
from nemu_graph.domain.storyboard import Storyboard
from nemu_graph.domain.visual_bible import Prop
from nemu_graph.generation.models import StructuredLLMResult
from nemu_graph.integrations.fixtures import FixtureConceptRenderBackend, FixtureLLMProvider
from nemu_graph.repositories.concept_sqlite import CONCEPT_TABLES
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.transport import workflow_runtime as transport
from nemu_graph.transport.workflow_runtime import (
    ConceptStartOptions,
    open_workflow_service,
    read_concept_command,
    read_concept_media,
    read_concept_package,
    read_continuity,
    start_concept_workflow,
)

FIXTURES = Path(__file__).parent / "fixtures/visual_bible/v1"
HISTORICAL_V1 = Path(__file__).parent / "fixtures/example-project"
UMBRELLA_CATALOG = UUID("80000000-0000-4000-8000-000000000999")


@pytest.fixture
def sample_project(tmp_path):
    workspace, base = support.publish_example_project(tmp_path)
    blobs = FilesystemArtifactStore(workspace)
    projects = SQLiteProjectStore.open(workspace, blobs)
    parent = projects.load_project_revision(base)
    revision = uuid4()
    assets = parent.assets.model_copy(deep=True, update={"revision_id": revision})
    assets.visual_bible.props = (
        Prop(
            id=UMBRELLA_CATALOG,
            version=1,
            source=support.source(),
            name="Umbrella",
            description="Curved handle",
        ),
    )
    support.publish_fixture_revision(
        projects,
        blobs,
        parent.project,
        assets,
        parent.editor_map.model_copy(update={"revision_id": revision}),
        revision,
        base,
    )
    workspace, _, story, _ = support.publish_story_plan_fixture(
        tmp_path,
        published_project=(workspace, revision),
    )
    target = workspace.root / "visual_bible"
    shutil.copytree(FIXTURES / "inputs", target / "inputs")
    shutil.copytree(FIXTURES / "media", target / "media")
    for track in ("costume", "location", "prop", "style"):
        path = target / "inputs" / f"{track}.json"
        raw = json.loads(path.read_text())
        raw["story_plan_id"] = story.plan_id
        path.write_text(json.dumps(raw))
    return workspace, projects, revision, story


def _options(project, track, planner, media):
    _, _, revision, story = project
    prefix = "visual_bible/inputs/"
    return ConceptStartOptions(
        uuid4(),
        story.plan.project_id,
        story.plan.chapter_id,
        revision,
        story.plan_id,
        planner,
        media,
        concept_input=f"{prefix}{track}.json",
        fixture_replies=(
            f"{prefix}{'artist' if media == 'artist' else track}-replies.json"
            if planner == "fixture"
            else None
        ),
        media_input=f"{prefix}costume-media.json" if media == "artist" else None,
    )


def _start_cli(root, options):
    args = [
        "--run-id",
        str(options.run_id),
        "--project-id",
        str(options.project_id),
        "--chapter-id",
        str(options.chapter_id),
        "--revision-id",
        str(options.revision_id),
        "--generation",
        "visual-development",
        "--story-plan-id",
        options.story_plan_id,
        "--planner",
        options.planner,
        "--media",
        options.media,
        "--concept-input",
        options.concept_input,
        "--fixture-replies",
        options.fixture_replies,
    ]
    if options.media_input is not None:
        args.extend(("--media-input", options.media_input))
    return _invoke(root, "start", *args)


@pytest.fixture
def continuity_project(tmp_path):
    ctx, inputs = prepare(tmp_path)
    workspace, revision, story, plan_run_id = ctx
    run = request_for(ctx, inputs)
    service = open_workflow_service(workspace.root)
    assert (
        service.start(run, continuity_input_path="scripts/chapter-continuity.json").status
        == "completed"
    )
    return workspace, revision, story, plan_run_id, run


def _install_concept_inputs(workspace, track, story_plan_id):
    target = workspace.root / "visual_bible"
    shutil.copytree(FIXTURES / "inputs", target / "inputs")
    shutil.copytree(FIXTURES / "media", target / "media")
    for name in ("costume", "location", "prop", "style"):
        path = target / "inputs" / f"{name}.json"
        raw = json.loads(path.read_text())
        raw["story_plan_id"] = story_plan_id
        path.write_text(json.dumps(raw))
    return f"visual_bible/inputs/{track}.json"


def _start_and_review(workspace, options, capsysbinary):
    assert _start_cli(workspace.root, options) == 0
    status = json.loads(capsysbinary.readouterr().out)
    assert status["status"] == "interrupted"
    package = read_concept_package(workspace.root, options.run_id)
    return status["concept_review"], package


def _approve(workspace, run_id, review, candidate, capsysbinary):
    path = workspace.root / "visual_bible/inputs/decision.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "decision_id": str(uuid4()),
                "review_id": review["review_id"],
                "expected_head": review["expected_head"],
                "expected_entry": review["expected_entry"],
                "candidate": candidate,
                "action": "approve",
                "reviewer_id": str(uuid4()),
                "note": None,
            }
        )
    )
    assert (
        _invoke(
            workspace.root,
            "concept-decide",
            str(run_id),
            "--interrupt-id",
            review["interrupt_id"],
            "--decision-file",
            "visual_bible/inputs/decision.json",
        )
        == 0
    )
    return json.loads(capsysbinary.readouterr().out)


def _cli_visual(workspace, run_id, revision, panel_id, *extra):
    return _invoke(
        workspace.root,
        "visual-context",
        str(run_id),
        "--visual-revision",
        str(revision),
        "--panel",
        str(panel_id),
        *extra,
    )


def test_cli_reapproval_after_artist_import_marks_only_dependent_visual_outputs_stale(
    continuity_project, capsysbinary
) -> None:
    workspace, base, story, _, run = continuity_project
    continuity = read_continuity(workspace.root, run_id=run.run_id)
    panels = [item for item in continuity.artifact.snapshots if item.panel_id is not None]
    first = next(
        item
        for item in panels
        if any(subject.costume_catalog_ref is not None for subject in item.scope_subjects)
    )
    costume = next(
        subject.costume_catalog_ref
        for subject in first.scope_subjects
        if subject.costume_catalog_ref is not None
    )
    other = next(
        item
        for item in panels
        if all(subject.costume_catalog_ref != costume for subject in item.scope_subjects)
    )
    concept_input = _install_concept_inputs(workspace, "costume", story.plan_id)
    prefix = "visual_bible/inputs/"
    first_options = ConceptStartOptions(
        uuid4(),
        support.PROJECT_ID,
        support.CHAPTER_ID,
        base,
        story.plan_id,
        "fixture",
        "fixture",
        concept_input=concept_input,
        fixture_replies=f"{prefix}costume-replies.json",
    )
    review, package = _start_and_review(workspace, first_options, capsysbinary)
    approved = _approve(
        workspace, first_options.run_id, review, package["candidates"][0]["ref"], capsysbinary
    )
    first_revision = UUID(approved["revision_id"])

    unrelated = _invoke(
        workspace.root,
        "visual-context",
        str(run.run_id),
        "--visual-revision",
        str(first_revision),
        "--panel",
        str(other.panel_id),
    )
    assert unrelated == 0
    unrelated_artifact = json.loads(capsysbinary.readouterr().out)

    directed = _cli_visual(
        workspace,
        run.run_id,
        first_revision,
        first.panel_id,
        "--include-references",
        "--fixture-render",
    )
    assert directed == 0
    direction = json.loads(capsysbinary.readouterr().out)
    assert direction["render"]["projection"]["kind"] == "panel_render"
    assert direction["projection"]["dependencies"]

    artist_root = workspace.root / "visual_bible/media/costume-a.png"
    original = artist_root.read_bytes()
    artist_options = ConceptStartOptions(
        uuid4(),
        support.PROJECT_ID,
        support.CHAPTER_ID,
        first_revision,
        story.plan_id,
        "fixture",
        "artist",
        concept_input=concept_input,
        fixture_replies=f"{prefix}artist-replies.json",
        media_input=f"{prefix}costume-media.json",
    )
    artist_review, artist_package = _start_and_review(workspace, artist_options, capsysbinary)
    artist_root.write_bytes(b"artist replacement")
    asset = artist_package["assets"][0]
    assert (
        read_concept_media(
            workspace.root,
            artist_options.run_id,
            0,
            UUID(asset["id"]),
            asset["version"],
        )
        == original
    )
    replacement = _approve(
        workspace,
        artist_options.run_id,
        artist_review,
        artist_package["candidates"][0]["ref"],
        capsysbinary,
    )
    replacement_revision = UUID(replacement["revision_id"])

    assert (
        _invoke(
            workspace.root,
            "visual-freshness",
            direction["artifact_id"],
            "--against",
            str(replacement_revision),
        )
        == 0
    )
    stale = json.loads(capsysbinary.readouterr().out)
    assert stale["status"] == "stale"
    assert stale["changed_slots"] == [{"kind": "appearance", "id": str(costume.id)}]
    assert (
        _invoke(
            workspace.root,
            "visual-freshness",
            direction["render"]["artifact_id"],
            "--against",
            str(replacement_revision),
        )
        == 0
    )
    assert json.loads(capsysbinary.readouterr().out)["status"] == "stale"
    assert (
        _invoke(
            workspace.root,
            "visual-freshness",
            unrelated_artifact["artifact_id"],
            "--against",
            str(replacement_revision),
        )
        == 0
    )
    assert json.loads(capsysbinary.readouterr().out)["status"] == "fresh"

    refreshed = _cli_visual(workspace, run.run_id, replacement_revision, first.panel_id)
    assert refreshed == 0
    capsysbinary.readouterr()
    after = read_continuity(workspace.root, run_id=run.run_id)
    assert after.continuity_id == continuity.continuity_id
    assert open_workflow_service(workspace.root).registered_request(run.run_id) == run


def _concept_row_counts(root: Path) -> dict[str, int]:
    connection = sqlite3.connect(root / ".nemu" / "workflow-effects.sqlite3")
    try:
        return {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in CONCEPT_TABLES
        }
    finally:
        connection.close()


def test_structural_runs_stay_offline_for_both_historical_fixtures(tmp_path, capsysbinary) -> None:
    workspace_v1 = Workspace(tmp_path / "v1-project")
    workspace_v1.initialize(
        ProjectDescriptor.model_validate_json((HISTORICAL_V1 / "project.json").read_text())
    )
    store_v1 = SQLiteProjectStore.open(workspace_v1, FilesystemArtifactStore(workspace_v1))
    v1_revision = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    store_v1.revision_transaction(None).commit(
        v1_revision,
        Storyboard.model_validate_json((HISTORICAL_V1 / "storyboard.json").read_text()),
        [],
    )

    workspace_v2, v2_revision = support.publish_example_project(tmp_path / "v2-root")
    v1_chapter = uuid5(support.PROJECT_ID, "nemu:storyboard:v1:chapter")
    for root, revision, chapter_id in (
        (workspace_v1.root, v1_revision, v1_chapter),
        (workspace_v2.root, v2_revision, support.CHAPTER_ID),
    ):
        run_id = str(uuid4())
        assert (
            _invoke(
                root,
                "start",
                "--run-id",
                run_id,
                "--project-id",
                str(support.PROJECT_ID),
                "--chapter-id",
                str(chapter_id),
                "--revision-id",
                str(revision),
            )
            == 0
        )
        status = json.loads(capsysbinary.readouterr().out)
        assert status["status"] == "completed"
        assert status["mode"] == "structural"
        assert status["stage_statuses"]["concept"] == "skipped"
        assert status["stage_statuses"]["render"] == "skipped"
        assert set(_concept_row_counts(root).values()) == {0}
        assert not (root / "visual_bible").exists()


@pytest.mark.parametrize(
    ("planner", "media"),
    [
        ("fixture", "fixture"),
        ("fixture", "artist"),
        ("structured", "fixture"),
        ("structured", "artist"),
    ],
)
def test_planner_and_media_modes_are_independent(
    sample_project, monkeypatch, capsys, planner, media
) -> None:
    workspace, _, _, _ = sample_project
    options = _options(sample_project, "costume", planner, media)
    dispatches = []

    class Renderer(FixtureConceptRenderBackend):
        def render(self, request):
            dispatches.append(request)
            return super().render(request)

    monkeypatch.setattr(transport, "FixtureConceptRenderBackend", Renderer)
    if planner == "fixture":
        assert _start_cli(workspace.root, options) == 0
        assert json.loads(capsys.readouterr().out)["status"] == "interrupted"
    else:
        monkeypatch.setenv("NEMU_GENERATION_INPUT_TOKEN_CEILING", "16384")
        filename = "artist-replies.json" if media == "artist" else "costume-replies.json"
        reply = json.loads((FIXTURES / "inputs" / filename).read_text())["rounds"][0]
        provider = FixtureLLMProvider(
            [
                StructuredLLMResult(text=json.dumps(reply), finish_reason="stop"),
            ]
        )
        service = open_workflow_service(workspace.root, provider_factory=lambda: provider)
        assert start_concept_workflow(workspace.root, options, service).status == "interrupted"
        from dataclasses import replace

        second = replace(options, run_id=uuid4())
        assert start_concept_workflow(workspace.root, second, service).status == "interrupted"
        assert provider.call_count == 1
        assert service.usage(second.run_id).units[0].usage.cache_hit
    assert len(dispatches) == (2 if media == "fixture" else 0)
    package = read_concept_package(workspace.root, options.run_id)
    assert len(package["candidates"]) == 2
    assert {item["status"] for item in package["candidates"]} == {"candidate"}
    if media == "artist":
        variants = {item["id"]: item for item in package["variants"]}
        first = next(item for item in variants.values() if item["label"] == "Artist study A")
        asset = first["concept_assets"][0]
        original = FIXTURES / "media/costume-a.png"
        (workspace.root / "visual_bible/media/costume-a.png").write_bytes(b"artist replacement")
        assert (
            read_concept_media(
                workspace.root, options.run_id, 0, UUID(asset["id"]), asset["version"]
            )
            == original.read_bytes()
        )


@pytest.mark.parametrize("track", ["location", "prop", "style"])
def test_remaining_track_samples_pause_with_complete_sheets(sample_project, capsys, track) -> None:
    workspace, _, _, _ = sample_project
    options = _options(sample_project, track, "fixture", "fixture")
    assert _start_cli(workspace.root, options) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "interrupted"
    package = read_concept_package(workspace.root, options.run_id)
    assert package["brief"]["design"]["track"] == track
    assert package["candidates"][0]["status"] == "candidate"


def test_editor_example_matches_snapshot_and_stale_command_is_rejected(
    sample_project, capsys
) -> None:
    workspace, _, _, _ = sample_project
    options = _options(sample_project, "costume", "fixture", "artist")
    assert _start_cli(workspace.root, options) == 0
    status = json.loads(capsys.readouterr().out)
    board = json.loads((FIXTURES / "board.example.json").read_text())
    sheet = board["candidates"][0]["sheets"][0]
    data = (FIXTURES / "media/costume-a.png").read_bytes()
    assert (sheet["sha256"], sheet["size_bytes"]) == (concept_digest(data), len(data))
    path = "visual_bible/inputs/decision.json"
    shutil.copyfile(FIXTURES / "decision.example.json", workspace.root / path)
    assert str(read_concept_command(workspace.root, path).review_id) == board["review_id"]
    assert (
        _invoke(
            workspace.root,
            "concept-decide",
            str(options.run_id),
            "--interrupt-id",
            status["concept_review"]["interrupt_id"],
            "--decision-file",
            path,
        )
        == 2
    )
    assert b"artist-owned" == (workspace.root / "krita/page-001.kra").read_bytes()
