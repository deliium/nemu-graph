"""Composition schema, grounding, identity, and approval contracts."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import composition_support as compose
import pytest

from nemu_graph.domain.panel_composition import (
    CompositionBBoxV1,
    CompositionElementV1,
    CompositionGuideV1,
    CompositionRelationV1,
    PanelCompositionV1,
    composition_digest,
    decode_composition,
    encode_composition,
)
from nemu_graph.domain.panel_direction import (
    DirectionBeatV1,
    PageDirectionV1,
    PanelDirectionV1,
    RegionV1,
)
from nemu_graph.domain.structural_nemu import RectPx
from nemu_graph.errors import (
    CompositionInvalidError,
    CompositionStaleError,
    CompositionUnapprovedError,
)
from nemu_graph.services.composition_plans import (
    approval_status,
    authorize_composition,
    composition_prompt_fragments,
    validate_composition_against_direction,
)


def _page_and_panel() -> tuple[PageDirectionV1, PanelDirectionV1]:
    panel = PanelDirectionV1(
        id=compose.PANEL_ID,
        beat_ids=("beat-1",),
        role="story",
        shot_scale="establishing",
        camera_angle="eye_level",
        action_focus=compose.ACTION,
        emotional_intent="Wide establishing shot of the bus at the curb.",
        emphasis="normal",
        pacing="steady",
        incoming_transition="start",
        axis="neutral",
        regions=(RegionV1(ordinal=1, kind="visual_focus"),),
    )
    page = PageDirectionV1(
        project_id=compose.PROJECT_ID,
        chapter_id=compose.CHAPTER_ID,
        base_revision_id=compose.UUID("b0000000-0000-4000-8000-000000000001"),
        visual_revision_id=compose.UUID("b0000000-0000-4000-8000-000000000002"),
        story_plan_id="f" * 64,
        continuity_id="1" * 64,
        page_number=2,
        page_count=2,
        page_turn=True,
        beats=(
            DirectionBeatV1(
                alias=1,
                beat_id="beat-1",
                scene_id="scene-1",
                event_ids=(1,),
                excerpt=compose.ACTION,
            ),
        ),
        panels=(panel,),
    )
    return page, panel


def _layout() -> SimpleNamespace:
    return SimpleNamespace(art=RectPx(x=108, y=156, width=984, height=1536))


def _validate(plan: PanelCompositionV1) -> None:
    page, panel = _page_and_panel()
    validate_composition_against_direction(
        plan,
        page=page,
        panel=panel,
        layout_panel=_layout(),  # type: ignore[arg-type]
        direction_id=compose.DIRECTION_ID,
        page_sha256=compose.PAGE_SHA,
        seed_sha256=compose.SEED_SHA,
        layout_sha256=compose.LAYOUT_SHA,
        grounding_texts=(compose.ACTION,),
    )


def test_bbox_permille_bounds_are_strict() -> None:
    with pytest.raises(ValueError):
        CompositionBBoxV1(x0=10, y0=10, x1=10, y1=20)
    with pytest.raises(ValueError):
        CompositionBBoxV1(x0=0, y0=0, x1=1001, y1=20)
    with pytest.raises(ValueError):
        CompositionBBoxV1(x0=0, y0=20, x1=10, y1=20)


def test_unknown_geometry_is_valid_and_non_character_objects_are_supported() -> None:
    element = CompositionElementV1(
        key="traffic_light",
        label="traffic light",
        type="street_furniture",
        role="environment",
        depth="background",
        bbox=None,
        grounding="artist",
    )
    plan, _ = compose.make_plan()
    payload = plan.model_dump(mode="python")
    payload["elements"] = (*payload["elements"], element.model_dump(mode="python"))
    expanded = PanelCompositionV1.model_validate(payload)
    assert plan.element("bus").type == "vehicle"
    assert expanded.element("traffic_light").bbox is None
    assert {"vehicle", "door", "curb", "road"} <= {item.type for item in expanded.elements}


def test_object_parts_use_a_single_explicit_parent_relation() -> None:
    plan, _ = compose.make_plan()
    assert plan.element("left_door").key in {
        relation.subject for relation in plan.relations if relation.predicate == "part_of"
    }
    payload = plan.model_dump(mode="python")
    payload["relations"] = (
        *payload["relations"],
        CompositionRelationV1(
            subject="left_door",
            predicate="part_of",
            object="curb",
        ).model_dump(mode="python"),
    )
    with pytest.raises(ValueError):
        PanelCompositionV1.model_validate(payload)


def test_relations_must_reference_known_distinct_elements() -> None:
    plan, _ = compose.make_plan()
    payload = plan.model_dump(mode="python")
    payload["relations"] = (
        CompositionRelationV1(subject="bus", predicate="at", object="curb").model_dump(
            mode="python"
        ),
    )
    PanelCompositionV1.model_validate(payload)
    with pytest.raises(ValueError):
        CompositionRelationV1(subject="bus", predicate="at", object="bus")
    payload["relations"] = (
        CompositionRelationV1(subject="bus", predicate="at", object="missing").model_dump(
            mode="python"
        ),
    )
    with pytest.raises(ValueError):
        PanelCompositionV1.model_validate(payload)


def test_confirmed_elements_require_grounded_source_text() -> None:
    plan, _ = compose.make_plan()
    page, panel = _page_and_panel()
    with pytest.raises(CompositionInvalidError) as error:
        validate_composition_against_direction(
            plan,
            page=page,
            panel=panel,
            layout_panel=_layout(),  # type: ignore[arg-type]
            direction_id=compose.DIRECTION_ID,
            page_sha256=compose.PAGE_SHA,
            seed_sha256=compose.SEED_SHA,
            layout_sha256=compose.LAYOUT_SHA,
            grounding_texts=("A quiet empty street.",),
        )
    assert error.value.reason == "ungrounded_element"


def test_inferred_elements_cannot_be_confirmed_or_primary() -> None:
    with pytest.raises(ValueError):
        CompositionElementV1(
            key="crowd",
            label="crowd",
            type="other",
            role="background",
            depth="background",
            grounding="llm_inferred",
            confidence="confirmed",
        )
    with pytest.raises(ValueError):
        CompositionElementV1(
            key="crowd",
            label="crowd",
            type="other",
            role="primary_subject",
            depth="background",
            grounding="llm_inferred",
            confidence="inferred",
        )


def test_shot_and_angle_must_match_the_pinned_direction() -> None:
    plan, _ = compose.make_plan()
    page, panel = _page_and_panel()
    changed = plan.model_copy(update={"camera_angle": "low"})
    with pytest.raises(CompositionInvalidError) as error:
        validate_composition_against_direction(
            changed,
            page=page,
            panel=panel,
            layout_panel=_layout(),  # type: ignore[arg-type]
            direction_id=compose.DIRECTION_ID,
            page_sha256=compose.PAGE_SHA,
            seed_sha256=compose.SEED_SHA,
            layout_sha256=compose.LAYOUT_SHA,
            grounding_texts=(compose.ACTION,),
        )
    assert error.value.reason == "direction_mismatch"


def test_composition_digest_is_canonical_and_changes_with_geometry() -> None:
    plan, _ = compose.make_plan()
    assert encode_composition(plan) == encode_composition(
        decode_composition(encode_composition(plan))
    )
    assert composition_digest(plan) == composition_digest(
        decode_composition(encode_composition(plan))
    )
    moved = plan.model_copy(
        update={
            "elements": (
                plan.elements[0].model_copy(
                    update={"bbox": CompositionBBoxV1(x0=70, y0=260, x1=920, y1=760)}
                ),
                *plan.elements[1:],
            )
        }
    )
    assert composition_digest(moved) != composition_digest(plan)


def test_approval_is_exact_and_stale_approval_is_rejected() -> None:
    plan, _ = compose.make_plan()
    approval = compose.approve(plan)
    assert authorize_composition(plan, (approval,)) == approval
    assert approval_status(plan, (approval,)) == "approved"
    stale = compose.approve(plan, guide_sha256="f" * 64)
    with pytest.raises(CompositionStaleError):
        authorize_composition(plan, (stale,))
    assert approval_status(plan, (stale,)) == "stale"
    with pytest.raises(CompositionUnapprovedError):
        authorize_composition(plan, ())


def test_prompt_fragments_name_objects_and_relations() -> None:
    plan, _ = compose.make_plan()
    fragments = composition_prompt_fragments(plan)
    assert "bus (vehicle)" in fragments
    assert "curb" in fragments
    assert "wet asphalt (road)" in fragments
    assert "doors part of bus" in fragments


def test_guide_identity_is_bound_to_the_plan() -> None:
    plan, guide = compose.make_plan()
    assert plan.guide.sha256 == hashlib.sha256(guide).hexdigest()
    assert isinstance(plan.guide, CompositionGuideV1)
