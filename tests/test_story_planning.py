"""Scene-sized decision validation and deterministic page allocation."""

from __future__ import annotations

from pathlib import Path

import pytest
import support

from nemu_graph.domain.story_plan import StoryPlanOptions
from nemu_graph.generation.stages import StageValidationError
from nemu_graph.generation.story_plan_stages import (
    SCENE_PLAN_SPEC,
    SEGMENTATION_SPEC,
    BeatDecision,
    SceneDecisionV1,
    ScenePlanDraftV1,
    SegmentationDraftV1,
    SegmentationRangeDraft,
)
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.services.script_markdown import parse_chapter_markdown
from nemu_graph.services.story_planning import (
    SceneDecisionResult,
    assemble_story_plan,
    build_scene_unit,
    build_segmentation_unit,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PROJECT_ID = support.PROJECT_ID
CHAPTER_ID = support.CHAPTER_ID
REVISION_ID = support.REVISION_ID


def fixture_raw() -> bytes:
    return (FIXTURES / "chapter-story-plan.md").read_bytes()


def revision_and_chapter(tmp_path: Path):
    workspace, revision_id = support.publish_example_project(tmp_path)
    store = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
    revision = store.load_project_revision(revision_id)
    chapter = revision.project.chapters[0]
    return revision, chapter


def scene_unit(parsed, revision, chapter, index: int):
    return build_scene_unit(
        revision,
        chapter,
        parsed,
        parsed.segments[index],
        ordinal=index + 1,
        input_ceiling=4096,
    )


def normalized_scene(parsed, revision, chapter, index: int, draft: ScenePlanDraftV1):
    unit = scene_unit(parsed, revision, chapter, index)
    return SCENE_PLAN_SPEC.normalize(draft, unit.stage_input)


def test_segmentation_validation(tmp_path: Path) -> None:
    parsed = parse_chapter_markdown(fixture_raw(), StoryPlanOptions())
    unit = build_segmentation_unit(parsed, parsed.segments[0], ordinal=1, input_ceiling=4096)
    assert unit is not None

    valid = SegmentationDraftV1(
        schema_version=1,
        ranges=(
            SegmentationRangeDraft(start_event=1, end_event=2),
            SegmentationRangeDraft(start_event=3, end_event=3),
        ),
    )
    decision = SEGMENTATION_SPEC.normalize(valid, unit.stage_input)
    assert [(item.start_event, item.end_event) for item in decision.ranges] == [(1, 2), (3, 3)]

    for ranges, code in (
        ((SegmentationRangeDraft(start_event=2, end_event=3),), "unordered_segmentation_range"),
        (
            (
                SegmentationRangeDraft(start_event=1, end_event=2),
                SegmentationRangeDraft(start_event=2, end_event=3),
            ),
            "unordered_segmentation_range",
        ),
        ((SegmentationRangeDraft(start_event=1, end_event=2),), "incomplete_segmentation_coverage"),
    ):
        with pytest.raises(StageValidationError) as caught:
            SEGMENTATION_SPEC.normalize(
                SegmentationDraftV1(schema_version=1, ranges=ranges), unit.stage_input
            )
        assert caught.value.validation_class == code

    ambiguous = SegmentationDraftV1(
        schema_version=1,
        ranges=(SegmentationRangeDraft(start_event=1, end_event=3),),
        ambiguous=(2,),
    )
    with pytest.raises(StageValidationError) as caught:
        SEGMENTATION_SPEC.normalize(ambiguous, unit.stage_input)
    assert caught.value.validation_class == "ambiguous_segmentation"


def test_oversized_unit_fails_without_truncation(tmp_path: Path) -> None:
    from nemu_graph.domain.story_plan import remediation_for
    from nemu_graph.errors import GenerationInputError

    revision, chapter = revision_and_chapter(tmp_path)
    parsed = parse_chapter_markdown(fixture_raw(), StoryPlanOptions())
    with pytest.raises(GenerationInputError):
        build_scene_unit(
            revision,
            chapter,
            parsed,
            parsed.segments[0],
            ordinal=1,
            input_ceiling=1,
        )
    with pytest.raises(GenerationInputError):
        build_segmentation_unit(
            parsed,
            parsed.segments[0],
            ordinal=1,
            input_ceiling=1,
        )
    assert remediation_for("source_limit") == "add_scene_heading_or_split_chapter"


def test_explicit_mode_has_no_segmentation_unit() -> None:
    parsed = parse_chapter_markdown(
        fixture_raw(), StoryPlanOptions(boundary_mode="explicit")
    )
    assert all(segment.deterministic for segment in parsed.segments)
    assert (
        build_segmentation_unit(parsed, parsed.segments[0], ordinal=1, input_ceiling=4096)
        is None
    )


def test_dropped_dialogue_and_local_id_errors(tmp_path: Path) -> None:
    revision, chapter = revision_and_chapter(tmp_path)
    parsed = parse_chapter_markdown(fixture_raw(), StoryPlanOptions())
    index = next(
        position
        for position, segment in enumerate(parsed.segments)
        if any(event.kind == "dialogue" for event in parsed.events_for(segment))
    )
    segment = parsed.segments[index]
    dialogue_local = next(
        local
        for local, event in enumerate(parsed.events_for(segment), start=1)
        if event.kind == "dialogue"
    )

    beats = tuple(
        {"event_ids": [local]} for local in range(1, segment.event_count + 1)
        if local != dialogue_local
    )
    with pytest.raises(StageValidationError) as caught:
        normalized_scene(
            parsed,
            revision,
            chapter,
            index,
            ScenePlanDraftV1.model_validate(
                {"schema_version": 1, "beats": [item for item in beats]}
            ),
        )
    assert caught.value.validation_class == "dropped_dialogue"

    duplicate = [{"event_ids": [1]}, {"event_ids": [1]}]
    with pytest.raises(StageValidationError) as caught:
        normalized_scene(
            parsed,
            revision,
            chapter,
            index,
            ScenePlanDraftV1.model_validate({"schema_version": 1, "beats": duplicate}),
        )
    assert caught.value.validation_class == "duplicate_event"


def test_dialogue_rewrite_is_rejected(tmp_path: Path) -> None:
    revision, chapter = revision_and_chapter(tmp_path)
    parsed = parse_chapter_markdown(fixture_raw(), StoryPlanOptions())
    segment = parsed.segments[0]
    draft = ScenePlanDraftV1(
        schema_version=1,
        beats=tuple(
            {"event_ids": [local]} for local in range(1, segment.event_count + 1)
        ),
        dialogue="rewritten line",
    )
    with pytest.raises(StageValidationError) as caught:
        normalized_scene(parsed, revision, chapter, 0, draft)
    assert caught.value.validation_class == "dialogue_rewrite"


def test_unsupported_claim_is_omitted_and_anchored(tmp_path: Path) -> None:
    revision, chapter = revision_and_chapter(tmp_path)
    parsed = parse_chapter_markdown(fixture_raw(), StoryPlanOptions())
    segment = parsed.segments[0]
    draft = ScenePlanDraftV1.model_validate(
        {
            "schema_version": 1,
            "beats": [{"event_ids": list(range(1, segment.event_count + 1))}],
            "mentions": [
                {
                    "kind": "character",
                    "event_ids": [1],
                    "label": "Dragon of the Void",
                    "catalog_ref": None,
                }
            ],
        }
    )
    decision = normalized_scene(parsed, revision, chapter, 0, draft)
    assert decision.mentions == ()
    assert decision.advisories[0].code == "unsupported_assumption"
    assert decision.advisories[0].local_event_ids == (1,)


def test_supported_catalog_and_literal_claims_are_kept(tmp_path: Path) -> None:
    revision, chapter = revision_and_chapter(tmp_path)
    parsed = parse_chapter_markdown(fixture_raw(), StoryPlanOptions())
    unit = scene_unit(parsed, revision, chapter, 1)
    fact = next(item for item in unit.stage_input.payload["facts"] if item["kind"] == "character")  # type: ignore[index]
    draft = ScenePlanDraftV1.model_validate(
        {
            "schema_version": 1,
            "beats": [{"event_ids": [1, 2]}],
            "mentions": [
                {
                    "kind": "character",
                    "event_ids": [1],
                    "label": fact["name"],
                    "catalog_ref": f"{fact['id']}@{fact['version']}",
                },
                {
                    "kind": "location",
                    "event_ids": [2],
                    "label": "rain",
                    "catalog_ref": None,
                },
            ],
        }
    )
    decision = SCENE_PLAN_SPEC.normalize(draft, unit.stage_input)
    assert {(item.kind, item.label) for item in decision.mentions} == {
        ("character", str(fact["name"])),
        ("location", "rain"),
    }


def test_allocation_is_deterministic_and_respects_caps() -> None:
    parsed = parse_chapter_markdown(fixture_raw(), StoryPlanOptions())
    decisions = []
    for segment in parsed.segments:
        beats = tuple(
            BeatDecision(
                local_event_ids=(local,),
                pacing_weight=1,
                break_after=local == 1,
                reveal_at_start=local == 2,
            )
            for local in range(1, segment.event_count + 1)
        )
        decisions.append(SceneDecisionResult(segment, SceneDecisionV1(beats=beats)))

    def build(cap: int):
        return assemble_story_plan(
            parsed,
            project_id=PROJECT_ID,
            chapter_id=CHAPTER_ID,
            base_revision_id=REVISION_ID,
            options=StoryPlanOptions(max_pages=cap),
            segments=parsed.segments,
            decisions=tuple(decisions),
        )

    small = build(1)
    assert len(small.pages) == 1
    assert all(page.reveal_beat_id is None for page in small.pages)
    assert any(finding.code == "reveal_not_placed" for finding in small.findings)

    default = build(4)
    repeated = build(4)
    assert [page.beat_ids for page in default.pages] == [
        page.beat_ids for page in repeated.pages
    ]
    assert len(default.pages) == 3

    larger = build(10)
    assert [page.beat_ids for page in larger.pages] == [
        page.beat_ids for page in default.pages
    ]


def test_placed_reveal_is_recorded_at_a_page_start() -> None:
    parsed = parse_chapter_markdown(fixture_raw(), StoryPlanOptions())
    decisions = []
    for segment in parsed.segments:
        beats = tuple(
            BeatDecision(
                local_event_ids=(local,),
                pacing_weight=1,
                break_after=local == 1,
                reveal_at_start=local == 2,
            )
            for local in range(1, segment.event_count + 1)
        )
        decisions.append(SceneDecisionResult(segment, SceneDecisionV1(beats=beats)))
    plan = assemble_story_plan(
        parsed,
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        base_revision_id=REVISION_ID,
        options=StoryPlanOptions(max_pages=4),
        segments=parsed.segments,
        decisions=tuple(decisions),
    )
    revealed = [page for page in plan.pages if page.reveal_beat_id is not None]
    if revealed:
        for page in revealed:
            assert page.page_number > 1
            assert page.beat_ids[0] == page.reveal_beat_id
    else:
        assert any(finding.code == "reveal_not_placed" for finding in plan.findings)


def test_duplicate_scene_content_gets_distinct_occurrence_ids() -> None:
    raw = (
        b"same line\n\n## Scene: One\nsame line\n\n## Scene: Two\nsame line\n"
    )
    parsed = parse_chapter_markdown(raw, StoryPlanOptions())
    decisions = []
    for segment in parsed.segments:
        beats = tuple(
            BeatDecision(local_event_ids=(local,))
            for local in range(1, segment.event_count + 1)
        )
        decisions.append(SceneDecisionResult(segment, SceneDecisionV1(beats=beats)))
    plan = assemble_story_plan(
        parsed,
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        base_revision_id=REVISION_ID,
        options=StoryPlanOptions(),
        segments=parsed.segments,
        decisions=tuple(decisions),
    )
    ids = [scene.scene_id for scene in plan.scenes]
    assert len(set(ids)) == len(ids)


def test_assembled_plan_keeps_dialogue_and_visual_evidence() -> None:
    parsed = parse_chapter_markdown(fixture_raw(), StoryPlanOptions())
    decisions = []
    for segment in parsed.segments:
        beats = tuple(
            BeatDecision(local_event_ids=(local,))
            for local in range(1, segment.event_count + 1)
        )
        decisions.append(SceneDecisionResult(segment, SceneDecisionV1(beats=beats)))
    plan = assemble_story_plan(
        parsed,
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        base_revision_id=REVISION_ID,
        options=StoryPlanOptions(),
        segments=parsed.segments,
        decisions=tuple(decisions),
    )
    assert [line.payload for line in plan.dialogue] == [
        "「待った？」",
        "The rain answers for her.",
        "「また明日」",
    ]
    assert ("character", "Aoi") in {
        (item.kind, item.label) for item in plan.visual_requirements
    }
    for item in plan.visual_requirements:
        assert item.source_event_ids
        assert max(item.source_event_ids) <= len(plan.events)
