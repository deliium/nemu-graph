"""Shared builders for composition unit tests."""

from __future__ import annotations

from uuid import UUID

from nemu_graph.domain.panel_composition import (
    CompositionApprovalV1,
    CompositionBBoxV1,
    CompositionElementV1,
    CompositionFramingV1,
    CompositionRelationV1,
    PanelCompositionV1,
    composition_digest,
)
from nemu_graph.domain.render_drafts import ArtFrameV1
from nemu_graph.services.composition_plans import (
    CompositionAuthoringV1,
    build_composition,
)

PROJECT_ID = UUID("11111111-1111-4111-8111-111111111111")
CHAPTER_ID = UUID("10000000-0000-4000-8000-000000000001")
PANEL_ID = UUID("4ab1afd1-00f1-5ac8-b044-73c89881a1da")
REVIEWER_ID = UUID("c0000000-0000-4000-8000-000000000001")
DIRECTION_ID = "a" * 64
PAGE_SHA = "b" * 64
SEED_SHA = "c" * 64
STRUCTURAL_ID = "d" * 64
LAYOUT_SHA = "e" * 64
ACTION = "The last bus hisses to the curb. Its doors open, warm light onto wet asphalt."


def bus_authoring() -> CompositionAuthoringV1:
    return CompositionAuthoringV1(
        origin="fixture",
        framing=CompositionFramingV1(
            horizon_permille=620,
            frame_fill_permille=480,
            subject_axis="three_quarter_front",
            orientation="portrait",
        ),
        elements=(
            CompositionElementV1(
                key="bus",
                label="bus",
                type="vehicle",
                role="primary_subject",
                depth="middle",
                bbox=CompositionBBoxV1(x0=80, y0=260, x1=920, y1=760),
                grounding="direction",
            ),
            CompositionElementV1(
                key="left_door",
                label="doors",
                type="door",
                role="prop",
                depth="middle",
                bbox=CompositionBBoxV1(x0=560, y0=320, x1=670, y1=720),
                grounding="direction",
            ),
            CompositionElementV1(
                key="right_door",
                label="doors",
                type="door",
                role="prop",
                depth="middle",
                bbox=CompositionBBoxV1(x0=710, y0=320, x1=820, y1=720),
                grounding="direction",
            ),
            CompositionElementV1(
                key="curb",
                label="curb",
                type="curb",
                role="environment",
                depth="foreground",
                bbox=CompositionBBoxV1(x0=0, y0=760, x1=1000, y1=812),
                grounding="direction",
            ),
            CompositionElementV1(
                key="asphalt",
                label="wet asphalt",
                type="road",
                role="environment",
                depth="foreground",
                bbox=CompositionBBoxV1(x0=0, y0=792, x1=1000, y1=1000),
                grounding="direction",
            ),
        ),
        relations=(
            CompositionRelationV1(subject="bus", predicate="at", object="curb"),
            CompositionRelationV1(subject="left_door", predicate="in_front_of", object="bus"),
            CompositionRelationV1(subject="right_door", predicate="in_front_of", object="bus"),
            CompositionRelationV1(subject="left_door", predicate="part_of", object="bus"),
            CompositionRelationV1(subject="right_door", predicate="part_of", object="bus"),
        ),
    )


def make_plan(*, width: int = 128, height: int = 192) -> tuple[PanelCompositionV1, bytes]:
    return build_composition(
        authoring=bus_authoring(),
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        direction_id=DIRECTION_ID,
        page_number=2,
        page_sha256=PAGE_SHA,
        seed_sha256=SEED_SHA,
        structural_manifest_id=STRUCTURAL_ID,
        layout_sha256=LAYOUT_SHA,
        panel_id=PANEL_ID,
        panel_art_frame=ArtFrameV1(x=108, y=156, width=984, height=1536),
        action=ACTION,
        shot_scale="establishing",
        camera_angle="eye_level",
        width=width,
        height=height,
    )


def approve(
    plan: PanelCompositionV1,
    *,
    guide_sha256: str | None = None,
) -> CompositionApprovalV1:
    return CompositionApprovalV1(
        decision_id=UUID("d0000000-0000-4000-8000-000000000001"),
        composition_id=composition_digest(plan),
        guide_sha256=plan.guide.sha256 if guide_sha256 is None else guide_sha256,
        reviewer_id=REVIEWER_ID,
    )
