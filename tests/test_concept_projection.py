"""Scoped projections use fresh exact approval pins without rerunning continuity."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from test_continuity_workflow import prepare, request_for

from nemu_graph.domain.concepts import ConceptInputV1, ConceptReviewCommandV1, encode_concept
from nemu_graph.domain.values import VersionRef
from nemu_graph.domain.visual_bible import EntrySubject
from nemu_graph.errors import ConceptAncestryUnverifiedError, NotFoundError
from nemu_graph.integrations.fixtures import FixtureVisualRenderBackend
from nemu_graph.services.generation_context import build_panel_continuity_context
from nemu_graph.transport import workflow_runtime as transport
from nemu_graph.transport.workflow_runtime import (
    ConceptStartOptions,
    VisualSelector,
    open_workflow_service,
    publish_visual_context,
    read_concept_package,
    read_continuity,
    read_visual_freshness,
    start_concept_workflow,
)


@pytest.fixture
def continuity_project(tmp_path):
    context, inputs = prepare(tmp_path)
    workspace, revision_id, story, _ = context
    run = request_for(context, inputs)
    service = open_workflow_service(workspace.root)
    assert (
        service.start(run, continuity_input_path="scripts/chapter-continuity.json").status
        == "completed"
    )
    result = read_continuity(workspace.root, run_id=run.run_id)
    return workspace, revision_id, story, run, result


def _approve(project, revision, subject, track, sheet, *, title):
    workspace, _, story, run, _ = project
    directory = workspace.root / "visual_bible/inputs"
    directory.mkdir(parents=True, exist_ok=True)
    document = ConceptInputV1(
        story_plan_id=story.plan_id,
        track=track,
        subject=subject,
        sheet_kinds=(sheet,),
    )
    (directory / "brief.json").write_bytes(encode_concept(document))
    alternative = {"label": title, "pitch": "An exact visual study"}
    if track == "style":
        alternative["style_guide"] = {
            "ink": ["Dry ink"],
            "contrast": ["Deep blacks"],
            "screentone": ["Coarse"],
            "mood": ["Calm"],
        }
    fixture = {
        "schema_version": 1,
        "rounds": [
            {
                "schema_version": 1,
                "title": title,
                "summary": "Visual guidance",
                "alternatives": [alternative],
            }
        ],
    }
    (directory / "replies.json").write_text(json.dumps(fixture))
    service = open_workflow_service(workspace.root)
    options = ConceptStartOptions(
        uuid4(),
        run.project_id,
        run.chapter_id,
        revision,
        story.plan_id,
        "fixture",
        "fixture",
        concept_input="visual_bible/inputs/brief.json",
        fixture_replies="visual_bible/inputs/replies.json",
    )
    status = start_concept_workflow(workspace.root, options, service)
    prompt = status.concept_review
    assert prompt is not None
    contents = read_concept_package(workspace.root, options.run_id)
    candidate = VersionRef.model_validate(contents["candidates"][0]["ref"])
    result = service.concept_decide(
        options.run_id,
        prompt.interrupt_id,
        ConceptReviewCommandV1(
            decision_id=uuid4(),
            review_id=prompt.review_id,
            expected_head=revision,
            expected_entry=prompt.expected_entry,
            candidate=candidate,
            action="approve",
            reviewer_id=uuid4(),
        ),
    )
    return result.revision_id, contents["assets"][0]["blob"]["sha256"]


def test_costume_approval_replaces_historical_pin_and_invalidates_only_watched_panels(
    continuity_project, monkeypatch
) -> None:
    workspace, base, _, run, continuity = continuity_project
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
    requests = []

    class RecordingFixtureRenderer(FixtureVisualRenderBackend):
        def render(self, request):
            requests.append(request)
            return super().render(request)

    monkeypatch.setattr(transport, "FixtureVisualRenderBackend", RecordingFixtureRenderer)
    selector = VisualSelector(panel_id=first.panel_id)
    initial = publish_visual_context(
        workspace.root, run.run_id, base, selector, include_references=True, fixture_render=True
    )
    other_initial = publish_visual_context(
        workspace.root, run.run_id, base, VisualSelector(panel_id=other.panel_id)
    )
    legacy = build_panel_continuity_context(continuity.artifact, first.panel_id)
    assert legacy is not None
    assert len(requests) == 1
    assert (
        publish_visual_context(
            workspace.root, run.run_id, base, selector, include_references=True, fixture_render=True
        )["artifact_id"]
        == initial["artifact_id"]
    )
    assert len(requests) == 1

    child, new_hash = _approve(
        continuity_project,
        base,
        EntrySubject(kind="appearance", ref=costume),
        "character",
        "costume",
        title="New costume",
    )
    assert child is not None
    current = publish_visual_context(
        workspace.root, run.run_id, child, selector, include_references=True, fixture_render=True
    )
    assert current["artifact_id"] != initial["artifact_id"]
    assert requests[-1].continuity_references == ()
    assert new_hash in {item.sha256 for item in requests[-1].concept_references}
    assert read_visual_freshness(workspace.root, initial["artifact_id"], child)[
        "changed_slots"
    ] == [{"kind": "appearance", "id": str(costume.id)}]
    assert (
        read_visual_freshness(workspace.root, initial["render"]["artifact_id"], child)["status"]
        == "stale"
    )
    assert read_visual_freshness(workspace.root, initial["artifact_id"], base)["status"] == "fresh"
    assert (
        read_visual_freshness(workspace.root, other_initial["artifact_id"], child)["status"]
        == "fresh"
    )
    assert (
        publish_visual_context(
            workspace.root, run.run_id, child, VisualSelector(panel_id=other.panel_id)
        )["artifact_id"]
        == other_initial["artifact_id"]
    )

    text_only = publish_visual_context(
        workspace.root, run.run_id, child, selector, fixture_render=True
    )
    assert text_only["artifact_id"] != current["artifact_id"]
    assert requests[-1].continuity_references == requests[-1].concept_references == ()
    assert read_continuity(workspace.root, run_id=run.run_id) == continuity
    assert build_panel_continuity_context(continuity.artifact, first.panel_id) == legacy
    assert new_hash not in {asset.blob_sha256 for pin in legacy.references for asset in pin.assets}
    replacement, replacement_hash = _approve(
        continuity_project,
        child,
        EntrySubject(kind="appearance", ref=costume),
        "character",
        "costume",
        title="Second costume",
    )
    refreshed = publish_visual_context(
        workspace.root,
        run.run_id,
        replacement,
        selector,
        include_references=True,
        fixture_render=True,
    )
    assert refreshed["artifact_id"] != current["artifact_id"]
    assert {item.sha256 for item in requests[-1].concept_references} >= {replacement_hash}
    assert new_hash not in {item.sha256 for item in requests[-1].concept_references}
    assert (
        read_visual_freshness(workspace.root, current["artifact_id"], replacement)["status"]
        == "stale"
    )


def test_style_approval_affects_scene_entry_and_exit_without_narrative_work(
    continuity_project,
) -> None:
    workspace, base, _, run, artifact = continuity_project
    scene = artifact.artifact.snapshots[0].scene_id
    selector = VisualSelector(scene_id=scene)
    previous = publish_visual_context(workspace.root, run.run_id, base, selector)
    assert [item["snapshot"]["phase"] for item in previous["projection"]["snapshots"]] == [
        "entry",
        "exit",
    ]
    with pytest.raises(NotFoundError):
        publish_visual_context(workspace.root, run.run_id, base, VisualSelector(panel_id=uuid4()))
    child, _ = _approve(
        continuity_project,
        base,
        EntrySubject(kind="project_style"),
        "style",
        "style_sample",
        title="Ink tests",
    )
    assert child is not None
    assert read_visual_freshness(workspace.root, previous["artifact_id"], child)[
        "changed_slots"
    ] == [{"kind": "project_style", "id": None}]
    result = publish_visual_context(workspace.root, run.run_id, child, selector)
    assert "Dry ink" in result["projection"]["snapshots"][0]["guidance"]
    assert result["artifact_id"] != previous["artifact_id"]

    revision = open_workflow_service(workspace.root).registered_request(run.run_id)
    assert revision == run


def test_equal_story_without_approval_attestation_is_refused(continuity_project) -> None:
    from nemu_graph.repositories.filesystem import FilesystemArtifactStore
    from nemu_graph.repositories.sqlite import SQLiteProjectStore

    workspace, base, _, run, continuity = continuity_project
    files = FilesystemArtifactStore(workspace)
    projects = SQLiteProjectStore.open(workspace, files)
    parent = projects.load_project_revision(base)
    revision_id = uuid4()
    projects.project_revision_transaction(base, files).commit(
        revision_id,
        parent.project,
        parent.assets.model_copy(update={"revision_id": revision_id}),
        parent.editor_map.model_copy(update={"revision_id": revision_id}),
        origin="artist",
    )
    with pytest.raises(ConceptAncestryUnverifiedError):
        publish_visual_context(
            workspace.root,
            run.run_id,
            revision_id,
            VisualSelector(scene_id=continuity.artifact.snapshots[0].scene_id),
        )
