"""Typed panel-direction contract: canonical identity, RTL order, validations."""

from __future__ import annotations

import hashlib
from uuid import UUID

import pytest
from pydantic import ValidationError

from nemu_graph.domain.continuity import ContinuityStateV1
from nemu_graph.domain.panel_direction import (
    BlockingEntryV1,
    DirectionBeatSnapshotV1,
    DirectionBeatV1,
    DirectionPageSeedV1,
    DirectionSegmentV1,
    EyelineEntryV1,
    PageDirectionV1,
    PageRefV1,
    PanelDirectionV1,
    RegionV1,
    TextAllocationV1,
    build_manifest,
    decode_page_direction,
    decode_panel_direction_manifest,
    direction_seed_digest,
    encode_direction_seed,
    encode_page_direction,
    page_direction_digest,
    panel_slot_id,
)

CHAPTER_ID = UUID("c0000000-0000-4000-8000-000000000001")
PROJECT_ID = UUID("a0000000-0000-4000-8000-000000000001")
REVISION_ID = UUID("b0000000-0000-4000-8000-000000000001")
STORY_PLAN_ID = "1" * 64
CONTINUITY_ID = "2" * 64


def _text(text: str) -> tuple[str, str]:
    return text, hashlib.sha256(text.encode("utf-8")).hexdigest()


def _beats() -> tuple[DirectionBeatV1, ...]:
    return (
        DirectionBeatV1(
            alias=1, beat_id="beat-a", scene_id="scene-a", event_ids=(1, 2), excerpt="Aoi waits."
        ),
        DirectionBeatV1(
            alias=2, beat_id="beat-b", scene_id="scene-a", event_ids=(3,), excerpt="The bus arrives."
        ),
    )


def _seed(page_number: int = 1, page_count: int = 2) -> DirectionPageSeedV1:
    return DirectionPageSeedV1(
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        base_revision_id=REVISION_ID,
        visual_revision_id=REVISION_ID,
        story_plan_id=STORY_PLAN_ID,
        continuity_id=CONTINUITY_ID,
        page_number=page_number,
        page_count=page_count,
        page_turn=page_number > 1,
        reveal_event_ids=(2,) if page_number == 2 else (),
        beats=_beats(),
        continuity=tuple(
            DirectionBeatSnapshotV1(
                beat_id=beat.beat_id,
                scene_id=beat.scene_id,
                event_id=beat.event_ids[-1],
                state=ContinuityStateV1(),
            )
            for beat in _beats()
        ),
    )


def _allocation(event_id: int, kind: str, text: str, region: int) -> TextAllocationV1:
    payload, digest = _text(text)
    return TextAllocationV1(
        event_id=event_id, kind=kind, text=payload, sha256=digest, region_ordinal=region
    )


def _panel(ordinal: int, *, reveal: str = "none") -> PanelDirectionV1:
    return PanelDirectionV1(
        id=panel_slot_id(CHAPTER_ID, STORY_PLAN_ID, 1, ordinal),
        beat_ids=("beat-a", "beat-b"),
        role="story",
        shot_scale="wide",
        camera_angle="eye_level",
        blocking=(
            BlockingEntryV1(subject_key="aoi", lane="left", depth="middle"),
            BlockingEntryV1(subject_key="ren", lane="right", depth="middle"),
        ),
        eyelines=(
            EyelineEntryV1(subject_key="aoi", look="right", target_subject_key="ren"),
            EyelineEntryV1(subject_key="ren", look="left", target_subject_key="aoi"),
        ),
        action_focus="Aoi waits under the rain.",
        emotional_intent="quiet resolve",
        emphasis="high",
        pacing="steady",
        incoming_transition="start",
        axis="establish",
        turn_out="hold",
        reveal=reveal,
        text_allocations=(
            _allocation(1, "dialogue", "待った？", 2),
            _allocation(2, "caption", "The rain answers.", 3),
            _allocation(3, "sfx", "ザアア", 4),
        ),
        regions=(
            RegionV1(ordinal=1, kind="visual_focus", preference="upper"),
            RegionV1(ordinal=2, kind="dialogue", preference="leading"),
            RegionV1(ordinal=3, kind="caption", preference="lower"),
            RegionV1(ordinal=4, kind="sfx", preference="trailing"),
        ),
    )


def _page(panels: tuple[PanelDirectionV1, ...] | None = None) -> PageDirectionV1:
    return PageDirectionV1(
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        base_revision_id=REVISION_ID,
        visual_revision_id=REVISION_ID,
        story_plan_id=STORY_PLAN_ID,
        continuity_id=CONTINUITY_ID,
        page_number=1,
        page_count=2,
        page_turn=False,
        reveal_event_ids=(),
        beats=_beats(),
        panels=panels or (_panel(1),),
    )


def test_canonical_round_trip_and_stable_slot_ids() -> None:
    page = _page()
    encoded = encode_page_direction(page)
    assert decode_page_direction(encoded) == page
    assert encode_page_direction(decode_page_direction(encoded)) == encoded
    assert page_direction_digest(encoded) == hashlib.sha256(encoded).hexdigest()

    slot = panel_slot_id(CHAPTER_ID, STORY_PLAN_ID, 1, 1)
    assert page.panels[0].id == slot
    assert slot == panel_slot_id(CHAPTER_ID, STORY_PLAN_ID, 1, 1)
    assert slot != panel_slot_id(CHAPTER_ID, STORY_PLAN_ID, 1, 2)

    seed = _seed()
    seed_bytes = encode_direction_seed(seed)
    assert direction_seed_digest(seed_bytes) == hashlib.sha256(seed_bytes).hexdigest()


def test_manifest_orders_pages_and_pins_identity() -> None:
    page = _page()
    page_bytes = encode_page_direction(page)
    manifest, direction_id, manifest_bytes = build_manifest(
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        base_revision_id=REVISION_ID,
        visual_revision_id=REVISION_ID,
        story_plan_id=STORY_PLAN_ID,
        continuity_id=CONTINUITY_ID,
        pages=(
            PageRefV1(
                page_number=1,
                page_sha256=page_direction_digest(page_bytes),
                seed_sha256=direction_seed_digest(encode_direction_seed(_seed())),
            ),
        ),
    )
    assert direction_id == hashlib.sha256(manifest_bytes).hexdigest()
    assert manifest.pages[0].page_number == 1
    assert manifest.pages[0].page_sha256 == page_direction_digest(page_bytes)


def test_reveal_is_first_panel_and_rtl_order_is_tuple_order() -> None:
    page = PageDirectionV1(
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        base_revision_id=REVISION_ID,
        visual_revision_id=REVISION_ID,
        story_plan_id=STORY_PLAN_ID,
        continuity_id=CONTINUITY_ID,
        page_number=2,
        page_count=2,
        page_turn=True,
        reveal_event_ids=(2,),
        beats=_beats(),
        panels=(_panel(1, reveal="reveal"),),
    )
    assert page.panels[0].reveal == "reveal"
    assert page.page_turn is True
    assert [panel.id for panel in page.panels] == [
        panel_slot_id(CHAPTER_ID, STORY_PLAN_ID, 1, 1)
    ]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda payload: payload["panels"][0].pop("regions"),
        lambda payload: payload["panels"][0]["regions"].pop(0),
        lambda payload: payload["panels"][0]["text_allocations"][0].update(region_ordinal=99),
        lambda payload: payload["panels"][0]["text_allocations"][1].update(region_ordinal=2),
        lambda payload: payload["panels"][0].update(geometry={"x": 0}),
        lambda payload: payload["panels"][0].update(prompt="render this"),
        lambda payload: payload.update(schema_version=True),
    ],
)
def test_invalid_page_shapes_are_rejected(mutate) -> None:
    payload = _page().model_dump(mode="json")
    mutate(payload)
    with pytest.raises((ValidationError, ValueError)):
        PageDirectionV1.model_validate(payload)


def test_silent_panel_has_no_text_regions() -> None:
    panel = _panel(1)
    payload = panel.model_dump()
    payload.update(
        role="silent",
        text_allocations=(),
        regions=(RegionV1(ordinal=1, kind="visual_focus"),),
        beat_ids=("beat-a",),
    )
    assert PanelDirectionV1.model_validate({**payload, "id": panel.id}).role == "silent"
    with pytest.raises(ValidationError):
        PanelDirectionV1.model_validate(
            {
                **payload,
                "id": panel.id,
                "regions": (
                    RegionV1(ordinal=1, kind="visual_focus"),
                    RegionV1(ordinal=2, kind="dialogue"),
                ),
            }
        )


def _v2_page() -> PageDirectionV1:
    segments = (
        DirectionSegmentV1(
            alias=1,
            beat_id="beat-a",
            scene_id="scene-a",
            capture_event_id=2,
            subject_keys=("aoi", "ren"),
        ),
        DirectionSegmentV1(
            alias=2,
            beat_id="beat-b",
            scene_id="scene-a",
            capture_event_id=3,
            subject_keys=("aoi", "ren"),
        ),
    )
    panel = _panel(1).model_copy(update={"segment": 1})
    return PageDirectionV1(
        schema_version=2,
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        base_revision_id=REVISION_ID,
        visual_revision_id=REVISION_ID,
        story_plan_id=STORY_PLAN_ID,
        continuity_id=CONTINUITY_ID,
        page_number=2,
        page_count=2,
        page_turn=True,
        reveal_event_ids=(),
        beats=_beats(),
        panels=(panel,),
        continuity=_seed(page_number=2).continuity,
        segments=segments,
    )


def test_canonical_v1_pages_keep_their_bytes_and_v2_adds_segments() -> None:
    v1 = _page()
    v1_bytes = encode_page_direction(v1)
    assert b'"segments"' not in v1_bytes
    assert b'"segment"' not in v1_bytes
    assert encode_page_direction(decode_page_direction(v1_bytes)) == v1_bytes

    v2 = _v2_page()
    v2_bytes = encode_page_direction(v2)
    assert b'"segments"' in v2_bytes
    decoded = decode_page_direction(v2_bytes)
    assert decoded.schema_version == 2
    assert decoded.panels[0].segment == 1
    assert encode_page_direction(decoded) == v2_bytes

    seed = _seed().model_copy(update={"segments": (), "schema_version": 1})
    seed_bytes = encode_direction_seed(seed)
    assert b'"segments"' not in seed_bytes


def test_manifest_accepts_mixed_v1_and_v2_page_references() -> None:
    v1 = _page()
    v2 = _v2_page()
    manifest, direction_id, payload = build_manifest(
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        base_revision_id=REVISION_ID,
        visual_revision_id=REVISION_ID,
        story_plan_id=STORY_PLAN_ID,
        continuity_id=CONTINUITY_ID,
        pages=(
            PageRefV1(
                page_number=1,
                page_sha256=page_direction_digest(encode_page_direction(v1)),
                seed_sha256=direction_seed_digest(encode_direction_seed(_seed())),
            ),
            PageRefV1(
                page_number=2,
                page_sha256=page_direction_digest(encode_page_direction(v2)),
                seed_sha256=direction_seed_digest(
                    encode_direction_seed(_seed(page_number=2))
                ),
            ),
        ),
    )
    decoded = decode_panel_direction_manifest(payload)
    assert decoded == manifest
    assert decoded.pages[0].page_sha256 != decoded.pages[1].page_sha256
    assert len(direction_id) == 64
