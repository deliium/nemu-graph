"""Verified narrative, continuity, and visual evidence for panel direction."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import pytest
import support

from nemu_graph.domain.continuity import (
    decode_continuity_input,
    encode_continuity_artifact,
)
from nemu_graph.domain.panel_direction import (
    design_text_digest,
    encode_direction_seed,
)
from nemu_graph.domain.revision_bundle import ProjectRevision
from nemu_graph.errors import InvalidDataError
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.services import panel_direction as direction_module
from nemu_graph.services.panel_direction import build_direction_seed
from nemu_graph.services.workflow_runs import StartWorkflow
from nemu_graph.transport.workflow_runtime import (
    build_continuity_run_inputs,
    open_workflow_service,
    read_continuity,
    read_story_plan,
)

RUN_ID = UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd")


def _revision(workspace: Workspace, revision_id: UUID) -> ProjectRevision:
    reader = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
    return reader.load_project_revision(revision_id)


def _prepare(tmp_path: Path, fixture: str = "chapter-story-plan.md"):
    workspace, revision_id, plan_result, plan_run_id = support.publish_story_plan_fixture(
        tmp_path, fixture
    )
    document = support.materialize_continuity_document(
        support.continuity_template(), plan_result.plan, plan_result.plan_id
    )
    path = workspace.root / "scripts" / "chapter-continuity.json"
    path.write_bytes(json.dumps(document, ensure_ascii=False).encode("utf-8"))
    inputs = build_continuity_run_inputs(
        workspace.root,
        story_plan_run_id=plan_run_id,
        continuity_input_path="scripts/chapter-continuity.json",
    )
    service = open_workflow_service(workspace.root)
    status = service.start(
        StartWorkflow(
            run_id=RUN_ID,
            project_id=support.PROJECT_ID,
            chapter_id=support.CHAPTER_ID,
            revision_id=revision_id,
            generation_mode="visual-continuity",
            continuity=inputs,
        ),
        continuity_input_path="scripts/chapter-continuity.json",
    )
    assert status.status == "completed"
    revision = _revision(workspace, revision_id)
    plan = read_story_plan(workspace.root, run_id=plan_run_id).plan
    continuity = read_continuity(workspace.root, run_id=RUN_ID)
    raw = path.read_bytes()
    document = decode_continuity_input(raw)
    return workspace, revision, plan, continuity, raw, document


def _seed(tmp_path: Path, fixture: str = "chapter-story-plan.md"):
    workspace, revision, plan, continuity, raw, document = _prepare(tmp_path, fixture)
    plan_source = (workspace.root / "scripts" / "chapter.md").read_bytes()
    plan_id = read_story_plan(workspace.root, run_id=_plan_run_id(workspace)).plan_id
    bundle = build_direction_seed(
        plan,
        plan_id,
        plan_source,
        continuity.artifact,
        continuity.continuity_id,
        document,
        raw,
        revision,
        revision,
        lambda base, child: base == child,
    )
    return workspace, revision, plan, continuity, raw, document, bundle


def _plan_run_id(workspace: Workspace) -> UUID:
    # The helper publishes the plan with a fixed run identifier.
    return UUID("12345678-1234-4234-8234-123456789012")


def test_seeds_cover_every_page_with_verbatim_text(tmp_path: Path) -> None:
    workspace, _, plan, continuity, _, document, bundle = _seed(tmp_path)
    assert [page.page_number for page in bundle.pages] == list(range(1, len(plan.pages) + 1))
    assert bundle.pages[0].page_turn is False
    assert bundle.pages[-1].page_turn is (len(plan.pages) > 1)
    assert bundle.pages[0].story_plan_id == read_story_plan(
        workspace.root, run_id=_plan_run_id(workspace)
    ).plan_id
    assert bundle.pages[0].continuity_id == continuity.continuity_id

    payloads = {
        (line.event_id, line.payload)
        for page in bundle.pages
        for line in page.text_ledger
    }
    assert {(line.event_id, line.payload) for line in plan.dialogue} == payloads
    for page in bundle.pages:
        for line in page.text_ledger:
            assert line.sha256 == next(
                item.sha256 for item in plan.dialogue if item.event_id == line.event_id
            )
    assert len(document.facts) == len(decode_continuity_input(
        (workspace.root / "scripts" / "chapter-continuity.json").read_bytes()
    ).facts)


def test_sfx_marker_is_classified_without_rewriting(tmp_path: Path) -> None:
    _, _, plan, _, _, _, bundle = _seed(tmp_path, "chapter-story-plan-sfx.md")
    sfx = [
        line
        for page in bundle.pages
        for line in page.text_ledger
        if line.kind == "sfx"
    ]
    assert sfx and sfx[0].payload == "ザアア"
    assert sfx[0].speaker == "SFX"


def test_beat_end_continuity_does_not_leak_later_facts(tmp_path: Path) -> None:
    _, _, plan, _, _, _, bundle = _seed(tmp_path)
    if len(bundle.pages) < 2:
        pytest.skip("fixture produced a single page")
    first = bundle.pages[0]
    later = bundle.pages[1]
    assert max(item.event_id for item in first.continuity) <= max(
        event_id for beat in plan.beats for event_id in beat.event_ids if beat.beat_id in {
            beat_id for page in plan.pages[:1] for beat_id in page.beat_ids
        }
    )
    assert {item.event_id for item in first.continuity}.isdisjoint(
        {item.event_id for item in later.continuity}
    )
    assert first.continuity[0].state.confirmed or first.continuity[0].state.missing


def test_mixed_visual_evidence_uses_approval_and_textual_fallback(tmp_path: Path) -> None:
    _, _, _, _, _, _, bundle = _seed(tmp_path)
    page = bundle.pages[0]
    assert any(pin.kind == "character" for pin in page.design_pins)
    assert any(
        text.kind == "appearance" and text.origin == "catalog" for text in page.design_text
    )
    assert any(text.kind == "location" and text.origin == "catalog" for text in page.design_text)
    assert any(text.origin == "declaration" for text in page.design_text)
    assert not any(text.origin == "approved" for text in page.design_text)


def test_continuity_publication_bytes_are_unchanged(tmp_path: Path) -> None:
    workspace, _, _, continuity, _, _, _ = _seed(tmp_path)
    again = read_continuity(workspace.root, run_id=RUN_ID)
    assert encode_continuity_artifact(again.artifact) == encode_continuity_artifact(
        continuity.artifact
    )


def test_mismatched_or_oversized_inputs_fail_closed(tmp_path: Path, monkeypatch) -> None:
    workspace, revision, plan, continuity, raw, document = _prepare(tmp_path)
    plan_source = (workspace.root / "scripts" / "chapter.md").read_bytes()
    plan_id = read_story_plan(workspace.root, run_id=_plan_run_id(workspace)).plan_id
    with pytest.raises(InvalidDataError):
        build_direction_seed(
            plan,
            "f" * 64,
            plan_source,
            continuity.artifact,
            continuity.continuity_id,
            document,
            raw,
            revision,
            revision,
            lambda base, child: base == child,
        )
    with pytest.raises(InvalidDataError):
        build_direction_seed(
            plan,
            plan_id,
            plan_source,
            continuity.artifact,
            "f" * 64,
            document,
            raw,
            revision,
            revision,
            lambda base, child: base == child,
        )
    monkeypatch.setattr(direction_module, "MAX_SEED_BYTES", 1)
    with pytest.raises(InvalidDataError):
        build_direction_seed(
            plan,
            plan_id,
            plan_source,
            continuity.artifact,
            continuity.continuity_id,
            document,
            raw,
            revision,
            revision,
            lambda base, child: base == child,
        )


def test_seed_encoding_is_deterministic(tmp_path: Path) -> None:
    _, _, _, continuity, _, _, bundle = _seed(tmp_path)
    first = encode_direction_seed(bundle.pages[0])
    second = encode_direction_seed(bundle.pages[0])
    assert first == second
    assert continuity.artifact.schema_version == 1


def test_segments_bind_one_capture_and_isolate_staged_evidence(tmp_path: Path) -> None:
    _, _, _, _, _, _, bundle = _seed(tmp_path)
    page = next(
        item
        for item in bundle.pages
        if len(item.segments) >= 2
        and any(not segment.design_pin_sha256 for segment in item.segments)
        and any(segment.design_pin_sha256 for segment in item.segments)
    )
    assert len(page.segments) == len(page.continuity)
    assert [segment.alias for segment in page.segments] == list(
        range(1, len(page.segments) + 1)
    )
    first, second = page.segments[0], page.segments[1]
    assert set(first.subject_keys) != set(second.subject_keys)
    assert "c0000000-0000-4000-8000-000000000002" not in second.subject_keys

    ren_text = next(text for text in page.design_text if text.text.startswith("Ren"))
    ren_digest = design_text_digest(ren_text)
    assert ren_digest in first.design_text_sha256
    assert ren_digest not in second.design_text_sha256
    assert second.design_pin_sha256 and not first.design_pin_sha256
    assert any(text.kind == "character" for text in page.design_text)
    assert {snapshot.beat_id for snapshot in page.continuity} == {
        beat.beat_id for beat in page.beats
    }


def test_segments_keep_locations_separate_across_a_page(tmp_path: Path) -> None:
    _, _, _, _, _, _, bundle = _seed(tmp_path)
    page = bundle.pages[-1]
    locations = {
        segment.alias: segment.location_name
        for segment in page.segments
        if segment.location_name is not None
    }
    assert len(set(locations.values())) > 1
    for segment in page.segments:
        assert segment.capture_event_id in {
            event_id for beat in page.beats for event_id in beat.event_ids
        }
