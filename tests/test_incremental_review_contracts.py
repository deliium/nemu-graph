"""Version-bound review and edit contract validation."""

from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic import ValidationError

from nemu_graph.domain.incremental_review import (
    ArtistPaintEditV1,
    ConceptReviewTargetV1,
    DialoguePlacementEditV1,
    LayoutEditV1,
    PageReviewTargetV1,
    PanelRegenerationEditV1,
    PanelReviewTargetV1,
    PromptOverrideV1,
    PublishedBaselineV1,
    RevisionDecisionV1,
    RevisionReviewStartV1,
    SceneReviewTargetV1,
    StoryBeatEditV1,
    normalized_intent_digest,
    review_digest,
)
from nemu_graph.domain.structural_nemu import NormalizedEdgesV1
from nemu_graph.domain.values import VersionRef

EDGES = NormalizedEdgesV1(
    x0_num=1, x1_num=5, x_den=10, y0_num=1, y1_num=5, y_den=10
)


def _decision(**values):
    base = {
        "decision_id": uuid4(),
        "review_id": uuid4(),
        "round": 0,
        "expected_creative_head": uuid4(),
        "candidate_id": uuid4(),
        "candidate_digest": "a" * 64,
        "actor_id": uuid4(),
        "action": "approve",
    }
    base.update(values)
    return RevisionDecisionV1(**base)


def test_start_targets_are_scoped_and_typed() -> None:
    entry = VersionRef(id=uuid4(), version=2)
    start = RevisionReviewStartV1(
        run_id=uuid4(),
        project_id=uuid4(),
        chapter_id=uuid4(),
        expected_creative_head=uuid4(),
        target=ConceptReviewTargetV1(
            slot="costume",
            entry=entry,
            approval=VersionRef(id=uuid4(), version=1),
            candidate_id=uuid4(),
        ),
        baseline=PublishedBaselineV1(
            direction_id="d" * 64, layout_id="b" * 64
        ),
        requester_id=uuid4(),
        retry_budget=3,
    )
    assert start.target.kind == "concept"
    assert start.retry_budget == 3


def test_page_and_panel_targets_preserve_parent_identity() -> None:
    page_id = uuid4()
    panel_id = uuid4()
    target = PanelReviewTargetV1(page_id=page_id, panel_id=panel_id)
    assert target.page_id == page_id
    assert PageReviewTargetV1(page_id=page_id).page_id == page_id
    assert SceneReviewTargetV1(scene_id="scene-1").scene_id == "scene-1"


def test_decision_action_edit_pairing() -> None:
    edit = DialoguePlacementEditV1(
        page_id=uuid4(),
        panel_id=uuid4(),
        text_id=uuid4(),
        box=EDGES,
        anchor="left",
    )
    assert _decision(action="approve").edit is None
    assert _decision(action="revise", edit=edit).edit == edit
    with pytest.raises(ValidationError):
        _decision(action="approve", edit=edit)
    with pytest.raises(ValidationError):
        _decision(action="revise")
    with pytest.raises(ValidationError):
        _decision(action="revise", edit=edit, round=2)


def test_edit_variants_require_changes_and_owned_scope() -> None:
    with pytest.raises(ValidationError):
        PanelRegenerationEditV1(
            page_id=uuid4(), panel_id=uuid4(), overrides=(), seed=None
        )
    with pytest.raises(ValidationError):
        ArtistPaintEditV1(
            scope="panel",
            page_id=uuid4(),
            page_slot="author",
            artist_save_id=uuid4(),
            png_path="krita/page.png",
            png_sha256="a" * 64,
        )
    paint = ArtistPaintEditV1(
        scope="page",
        page_id=uuid4(),
        page_slot="author",
        artist_save_id=uuid4(),
        png_path="krita/page.png",
        png_sha256="a" * 64,
    )
    assert paint.artist_layer_tag is None


def test_story_beat_requires_one_form_and_page_assignment() -> None:
    scene = "scene-1"
    beat = "beat-1"
    emphasis = StoryBeatEditV1(scene_id=scene, beat_id=beat, emphasis="high")
    assert emphasis.emphasis == "high"
    with pytest.raises(ValidationError):
        StoryBeatEditV1(scene_id=scene, beat_id=beat)
    with pytest.raises(ValidationError):
        StoryBeatEditV1(
            scene_id=scene,
            beat_id=beat,
            partition=(
                {"beat_id": "replacement", "event_ids": (1, 2)},
            ),
        )


def test_layout_crops_are_unique_and_bounded() -> None:
    panel_id = uuid4()
    edit = LayoutEditV1(
        page_id=uuid4(),
        template_id="grid_2x2",
        crops=({"panel_id": panel_id, "edges": EDGES},),
    )
    assert edit.crops[0].panel_id == panel_id
    with pytest.raises(ValidationError):
        LayoutEditV1(
            page_id=uuid4(),
            template_id="grid_2x2",
            crops=(
                {"panel_id": panel_id, "edges": EDGES},
                {"panel_id": panel_id, "edges": EDGES},
            ),
        )


def test_intent_and_command_digests_are_deterministic() -> None:
    edit = PanelRegenerationEditV1(
        page_id=uuid4(),
        panel_id=uuid4(),
        overrides=(PromptOverrideV1(field="action_focus", value="run"),),
    )
    first = _decision(action="revise", edit=edit)
    second = first.model_copy()
    assert review_digest(first) == review_digest(second)
    assert normalized_intent_digest(first) == normalized_intent_digest(second)
