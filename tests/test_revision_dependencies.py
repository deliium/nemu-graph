"""Exact scoped invalidation for every supported edit kind."""

from __future__ import annotations

from dataclasses import replace

from review_support import EDGES, make_review_fixture

from nemu_graph.domain.incremental_review import (
    ArtistPaintEditV1,
    BeatPartitionV1,
    CropWindowV1,
    DialoguePlacementEditV1,
    LayoutEditV1,
    PageAssignmentV1,
    PanelRegenerationEditV1,
    PromptOverrideV1,
    StoryBeatEditV1,
)
from nemu_graph.services.revision_dependencies import (
    ConceptSlotState,
    NodeKey,
    apply_concept_change,
    apply_edit,
    build_graph,
    plan_revision,
)


def _labels(nodes) -> set[str]:
    return {f"{node.stage}:{node.scope_id}" for node in nodes}


def test_baseline_requires_the_complete_inventory(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    graph = build_graph(fixture.snapshot)
    plan = plan_revision(None, fixture.snapshot)
    assert plan.required == graph.nodes
    assert not plan.reused
    assert {node.stage for node in graph.nodes} == {
        "narrative",
        "continuity",
        "direction",
        "geometry",
        "lettering",
        "generation",
        "composition",
        "export",
    }


def test_dialogue_placement_only_reflows_lettering_and_page_outputs(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    baseline = build_graph(fixture.snapshot)
    edit = DialoguePlacementEditV1(
        page_id=fixture.page_ids[0],
        panel_id=fixture.panel_ids[0],
        text_id=fixture.page_ids[0],
        box=EDGES,
        anchor="left",
    )
    candidate = apply_edit(fixture.snapshot, edit)
    plan = plan_revision(baseline, candidate)
    page = str(fixture.page_ids[0])
    assert _labels(plan.required) == {
        f"lettering:{page}",
        f"composition:{page}",
        f"export:{page}",
    }
    assert NodeKey("generation", str(fixture.panel_ids[0])) in plan.reused


def test_compatible_layout_reuses_generation(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    baseline = build_graph(fixture.snapshot)
    edit = LayoutEditV1(page_id=fixture.page_ids[0], template_id="grid_2x2")
    candidate = apply_edit(fixture.snapshot, edit)
    plan = plan_revision(baseline, candidate)
    page = str(fixture.page_ids[0])
    assert _labels(plan.required) == {
        f"geometry:{page}",
        f"lettering:{page}",
        f"composition:{page}",
        f"export:{page}",
    }
    assert NodeKey("generation", str(fixture.panel_ids[0])) in plan.reused


def test_incompatible_crop_requires_one_panel_generation(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    baseline = build_graph(fixture.snapshot)
    edit = LayoutEditV1(
        page_id=fixture.page_ids[0],
        template_id="grid_2x2",
        crops=(
            CropWindowV1(panel_id=fixture.panel_ids[0], edges=EDGES),
        ),
    )
    candidate = apply_edit(fixture.snapshot, edit)
    plan = plan_revision(baseline, candidate)
    page = str(fixture.page_ids[0])
    assert NodeKey("generation", str(fixture.panel_ids[0])) in plan.required
    assert NodeKey("generation", str(fixture.panel_ids[1])) in plan.reused
    assert _labels(plan.required) >= {
        f"composition:{page}",
        f"export:{page}",
    }


def test_panel_regeneration_leaves_siblings_and_geometry_alone(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    baseline = build_graph(fixture.snapshot)
    edit = PanelRegenerationEditV1(
        page_id=fixture.page_ids[0],
        panel_id=fixture.panel_ids[0],
        overrides=(PromptOverrideV1(field="action_focus", value="run"),),
    )
    candidate = apply_edit(fixture.snapshot, edit)
    plan = plan_revision(baseline, candidate)
    page = str(fixture.page_ids[0])
    assert _labels(plan.required) == {
        f"generation:{fixture.panel_ids[0]}",
        f"composition:{page}",
        f"export:{page}",
    }
    assert NodeKey("direction", page) in plan.reused
    assert NodeKey("geometry", page) in plan.reused


def test_story_beat_converges_before_unaffected_pages(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    baseline = build_graph(fixture.snapshot)
    edit = StoryBeatEditV1(
        scene_id="scene-1", beat_id="beat-1", emphasis="high"
    )
    candidate = apply_edit(fixture.snapshot, edit)
    plan = plan_revision(baseline, candidate)
    first_page = str(fixture.page_ids[0])
    second_page = str(fixture.page_ids[1])
    assert _labels(plan.required) == {
        "narrative:scene-1",
        "continuity:scene-1",
        f"direction:{first_page}",
        f"generation:{fixture.panel_ids[0]}",
        f"composition:{first_page}",
        f"export:{first_page}",
    }
    assert NodeKey("direction", second_page) in plan.reused
    assert NodeKey("narrative", "scene-2") in plan.reused


def test_story_beat_partition_carries_forward_continuity(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    baseline = build_graph(fixture.snapshot)
    edit = StoryBeatEditV1(
        scene_id="scene-1",
        beat_id="beat-1",
        partition=(
            BeatPartitionV1(beat_id="beat-1", event_ids=(1,)),
            BeatPartitionV1(beat_id="beat-2", event_ids=(2,)),
        ),
        page_assignments=(
            PageAssignmentV1(page_number=1, beat_ids=("beat-1",)),
            PageAssignmentV1(page_number=2, beat_ids=("beat-2",)),
        ),
    )
    candidate = apply_edit(fixture.snapshot, edit)
    plan = plan_revision(baseline, candidate)
    assert NodeKey("continuity", "scene-1") in plan.required
    assert NodeKey("continuity", "scene-2") in plan.required
    assert NodeKey("narrative", "scene-2") in plan.reused


def test_artist_paint_is_composition_only(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    baseline = build_graph(fixture.snapshot)
    edit = ArtistPaintEditV1(
        scope="page",
        page_id=fixture.page_ids[0],
        page_slot="author-page",
        artist_save_id=fixture.head,
        png_path="krita/page-001.png",
        png_sha256="c" * 64,
    )
    candidate = apply_edit(fixture.snapshot, edit)
    plan = plan_revision(baseline, candidate)
    page = str(fixture.page_ids[0])
    assert _labels(plan.required) == {
        f"composition:{page}",
        f"export:{page}",
    }


def test_concept_change_stales_only_consumers(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    snapshot = replace(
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
    baseline = build_graph(snapshot)
    candidate = apply_concept_change(
        snapshot, "costume", version="2", digest="new"
    )
    plan = plan_revision(baseline, candidate)
    assert NodeKey("concept", "costume") in plan.required
    assert NodeKey("direction", str(fixture.page_ids[0])) in plan.required
    assert NodeKey("direction", str(fixture.page_ids[1])) in plan.reused
    assert NodeKey("narrative", "scene-2") in plan.reused


def test_pin_change_invalidates_content_keys(tmp_path) -> None:
    fixture = make_review_fixture(tmp_path)
    baseline = build_graph(fixture.snapshot)
    candidate = replace(fixture.snapshot, pins=("recipe-v2",))
    plan = plan_revision(baseline, candidate)
    assert NodeKey("export", str(fixture.page_ids[0])) in plan.required
    assert NodeKey("narrative", "scene-1") not in plan.required
