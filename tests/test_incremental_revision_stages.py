"""Scoped narrative and direction materialization without providers."""

from __future__ import annotations

import json
from dataclasses import replace
from uuid import uuid4

from review_support import make_review_fixture

from nemu_graph.domain.incremental_review import (
    PageReviewTargetV1,
    ReviewRunRecordV1,
    StoryBeatEditV1,
    review_digest,
)
from nemu_graph.services.incremental_stages import DeterministicReviewMaterializer
from nemu_graph.services.revision_dependencies import (
    ConceptSlotState,
    RevisionSnapshot,
    apply_concept_change,
    apply_edit,
)


def _run(fixture):
    return ReviewRunRecordV1(
        run_id=uuid4(),
        project_id=fixture.snapshot.project_id,
        chapter_id=fixture.chapter_id,
        request_digest="a" * 64,
        requester_id=uuid4(),
        target=PageReviewTargetV1(page_id=fixture.page_ids[0]),
        creative_head=fixture.head,
        accepted_parent=None,
        baseline_kind="published",
        retry_budget=1,
        status="running",
    )


def test_authored_story_edit_materializes_only_changed_scene(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    run = _run(fixture)
    materializer = DeterministicReviewMaterializer(
        baseline=fixture.snapshot,
        target=run.target,
        baseline_digest=review_digest(run),
    )
    baseline = materializer.prepare(run, 0, None, None)
    edited = materializer.prepare(
        run,
        1,
        baseline,
        StoryBeatEditV1(scene_id="scene-1", beat_id="beat-1", emphasis="high"),
    )
    required = set(edited.manifest.required_nodes)
    reused = set(edited.manifest.reused_nodes)
    assert "narrative:scene-1" in required
    assert "continuity:scene-1" in required
    assert f"direction:{fixture.page_ids[0]}" in required
    assert f"direction:{fixture.page_ids[1]}" in reused
    assert "narrative:scene-2" in reused
    preview = json.loads(edited.members["preview"])
    assert preview["round"] == 1
    assert preview["render_requirement"] is None


def test_changed_beat_does_not_touch_unrelated_page_snapshot(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    edited = apply_edit(
        fixture.snapshot,
        StoryBeatEditV1(scene_id="scene-1", beat_id="beat-1", emphasis="high"),
    )
    assert edited.pages[1] == fixture.snapshot.pages[1]
    assert edited.pages[2] == fixture.snapshot.pages[2]
    assert edited.scenes[1] == fixture.snapshot.scenes[1]


def test_watched_absence_slot_does_not_stale_unrelated_page(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    snapshot: RevisionSnapshot = replace(
        fixture.snapshot,
        concept_slots=(
            ConceptSlotState(
                slot="costume",
                version="1",
                digest="old",
                consumers=(str(fixture.page_ids[0]),),
            ),
        ),
        scenes=tuple(
            replace(scene, concept_slots=("costume",))
            if scene.scene_id == "scene-1"
            else scene
            for scene in fixture.snapshot.scenes
        ),
    )
    changed = apply_concept_change(
        snapshot, "costume", version="2", digest="new"
    )
    assert changed.pages[0] != snapshot.pages[0]
    assert changed.pages[1] == snapshot.pages[1]
    assert changed.pages[2] == snapshot.pages[2]


def test_absent_slot_is_a_typed_no_op(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    snapshot = replace(
        fixture.snapshot,
        concept_slots=(
            ConceptSlotState(slot="costume", version="1", digest="same"),
        ),
    )
    assert (
        apply_concept_change(snapshot, "costume", version="1", digest="same")
        == snapshot
    )
