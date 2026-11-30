"""StoryPlan invariants, canonical codec, and source verification."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError

from nemu_graph.domain.story_plan import (
    StoryPlan,
    StoryPlanOptions,
    VisualRequirement,
    decode_story_plan,
    encode_story_plan,
)
from nemu_graph.generation.story_plan_stages import BeatDecision, SceneDecisionV1
from nemu_graph.services.script_markdown import ParsedChapter, parse_chapter_markdown
from nemu_graph.services.story_planning import (
    SceneDecisionResult,
    assemble_story_plan,
    verify_plan_against_source,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PROJECT_ID = UUID("11111111-1111-4111-8111-111111111111")
CHAPTER_ID = UUID("10000000-0000-4000-8000-000000000001")
REVISION_ID = UUID("b0000000-0000-4000-8000-000000000001")


def fixture_bytes() -> bytes:
    return (FIXTURES / "chapter-story-plan.md").read_bytes()


def build(parsed: ParsedChapter | None = None, *, max_pages: int = 4):
    raw = fixture_bytes()
    parsed = parsed or parse_chapter_markdown(raw, StoryPlanOptions(max_pages=max_pages))
    decisions = []
    for segment in parsed.segments:
        beats = tuple(
            BeatDecision(
                local_event_ids=(local,),
                reveal_at_start=local == 2 and segment.event_start == 1,
            )
            for local in range(1, segment.event_count + 1)
        )
        decisions.append(SceneDecisionResult(segment, SceneDecisionV1(beats=beats)))
    plan = assemble_story_plan(
        parsed,
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        base_revision_id=REVISION_ID,
        options=StoryPlanOptions(max_pages=max_pages),
        segments=parsed.segments,
        decisions=tuple(decisions),
    )
    return parsed, plan


def payload_of(plan: StoryPlan) -> dict[str, object]:
    return json.loads(encode_story_plan(plan))


def test_canonical_round_trip_and_stable_ids() -> None:
    parsed, plan = build()
    data = encode_story_plan(plan)
    assert encode_story_plan(plan) == data
    decoded = decode_story_plan(data)
    assert decoded == plan
    assert [scene.scene_id for scene in decoded.scenes] == [scene.scene_id for scene in plan.scenes]
    assert [beat.beat_id for beat in decoded.beats] == [beat.beat_id for beat in plan.beats]
    # Editing and reassembling the same source reproduces identical identifiers.
    _, again = build(parsed)
    assert [beat.beat_id for beat in again.beats] == [beat.beat_id for beat in plan.beats]


def test_decode_needs_no_source_file() -> None:
    _, plan = build()
    data = encode_story_plan(plan)
    decoded = decode_story_plan(data)
    assert decoded.source_sha256 == plan.source_sha256
    assert decoded.dialogue[0].payload == "「待った？」"


def test_decoded_plan_rejects_unknown_version() -> None:
    payload = payload_of(build()[1])
    payload["schema_version"] = 2
    with pytest.raises(ValueError):
        decode_story_plan(json.dumps(payload).encode())


def test_verify_rejects_amended_source() -> None:
    parsed, plan = build()
    with pytest.raises(ValueError):
        verify_plan_against_source(plan, parsed.raw + b"\nchanged\n")
    verify_plan_against_source(plan, parsed.raw)


def test_rejects_gapped_event_coverage() -> None:
    payload = payload_of(build()[1])
    del payload["events"][1]  # type: ignore[index]
    with pytest.raises(ValidationError):
        StoryPlan.model_validate(payload)


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "reordered"])
def test_rejects_bad_beat_event_coverage(mutation: str) -> None:
    payload = payload_of(build()[1])
    beats = payload["beats"]
    assert isinstance(beats, list)
    first = beats[0]
    assert isinstance(first, dict)
    if mutation == "missing":
        first["event_ids"] = first["event_ids"][1:]
        first["spans"] = first["spans"][1:]
    elif mutation == "duplicate":
        first["event_ids"] = [1, 1]
        first["spans"] = [first["spans"][0], first["spans"][0]]
    else:
        first["event_ids"] = [2, 1]
        first["spans"] = [first["spans"][0], first["spans"][0]]
    with pytest.raises(ValidationError):
        StoryPlan.model_validate(payload)


def test_rejects_pages_that_reorder_beats() -> None:
    payload = payload_of(build()[1])
    pages = payload["pages"]
    assert isinstance(pages, list)
    first = pages[0]
    assert isinstance(first, dict)
    first["beat_ids"] = list(reversed(first["beat_ids"]))
    with pytest.raises(ValidationError):
        StoryPlan.model_validate(payload)


def test_rejects_missing_or_duplicated_dialogue() -> None:
    payload = payload_of(build()[1])
    dialogue = payload["dialogue"]
    assert isinstance(dialogue, list) and dialogue
    payload["dialogue"] = dialogue[1:]
    with pytest.raises(ValidationError):
        StoryPlan.model_validate(payload)

    payload = payload_of(build()[1])
    dialogue = payload["dialogue"]
    assert isinstance(dialogue, list) and dialogue
    payload["dialogue"] = [*dialogue, dialogue[0]]
    with pytest.raises(ValidationError):
        StoryPlan.model_validate(payload)


def test_rejects_altered_dialogue_payload() -> None:
    payload = payload_of(build()[1])
    dialogue = payload["dialogue"]
    assert isinstance(dialogue, list) and dialogue
    first = dialogue[0]
    assert isinstance(first, dict)
    first["payload"] = "rewritten"
    with pytest.raises(ValidationError):
        StoryPlan.model_validate(payload)


def test_rejects_reveal_evidence_outside_its_beat() -> None:
    payload = payload_of(build()[1])
    pages = payload["pages"]
    beats = payload["beats"]
    assert isinstance(pages, list) and len(pages) > 1
    assert isinstance(beats, list)
    page = pages[1]
    assert isinstance(page, dict)
    first_beat_id = page["beat_ids"][0]
    beat = next(item for item in beats if item["beat_id"] == first_beat_id)
    page["reveal_beat_id"] = first_beat_id
    page["reveal_event_ids"] = list(beat["event_ids"])
    StoryPlan.model_validate(payload)
    page["reveal_event_ids"] = [99]
    with pytest.raises(ValidationError):
        StoryPlan.model_validate(payload)


def test_rejects_visual_requirement_for_absent_event() -> None:
    payload = payload_of(build()[1])
    requirements = payload["visual_requirements"]
    assert isinstance(requirements, list)
    requirements.append(
        {
            "kind": "character",
            "label": "Ghost",
            "source_event_ids": [99],
            "origin": "literal",
            "catalog_ref": None,
        }
    )
    with pytest.raises(ValidationError):
        StoryPlan.model_validate(payload)


def test_rejects_pages_over_the_budget() -> None:
    payload = payload_of(build()[1])
    payload["options"]["max_pages"] = 1  # type: ignore[index]
    with pytest.raises(ValidationError):
        StoryPlan.model_validate(payload)


def test_rejects_findings_with_unknown_events_or_mismatched_spans() -> None:
    payload = payload_of(build()[1])
    payload["findings"] = [
        {
            "code": "unsupported_assumption",
            "event_ids": [99],
            "spans": [payload["events"][0]["span"]],  # type: ignore[index]
            "severity": "advisory",
            "remediation": None,
        }
    ]
    with pytest.raises(ValidationError):
        StoryPlan.model_validate(payload)

    payload = payload_of(build()[1])
    payload["findings"] = [
        {
            "code": "unsupported_assumption",
            "event_ids": [1],
            "spans": [payload["events"][1]["span"]],  # type: ignore[index]
            "severity": "advisory",
            "remediation": None,
        }
    ]
    with pytest.raises(ValidationError):
        StoryPlan.model_validate(payload)


def test_rejects_unanchored_event_finding() -> None:
    payload = payload_of(build()[1])
    payload["findings"] = [
        {
            "code": "unsupported_assumption",
            "event_ids": [],
            "spans": [],
            "severity": "advisory",
            "remediation": None,
        }
    ]
    with pytest.raises(ValidationError):
        StoryPlan.model_validate(payload)


def test_projection_verifier_rejects_unbound_catalog_and_missing_literal(
    tmp_path: Path,
) -> None:
    import support

    from nemu_graph.repositories.filesystem import FilesystemArtifactStore
    from nemu_graph.repositories.sqlite import SQLiteProjectStore
    from nemu_graph.services.story_planning import verify_plan_against_projection

    workspace, revision_id = support.publish_example_project(tmp_path)
    store = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
    revision = store.load_project_revision(revision_id)
    parsed, plan = build()
    verify_plan_against_projection(plan, revision, parsed.raw)

    missing_literal = plan.model_copy(
        update={
            "visual_requirements": (
                *plan.visual_requirements,
                VisualRequirement(
                    kind="prop",
                    label="Ghost",
                    source_event_ids=(1,),
                    origin="literal",
                ),
            )
        }
    )
    with pytest.raises(ValueError):
        verify_plan_against_projection(missing_literal, revision, parsed.raw)

    bad_catalog = plan.model_copy(
        update={
            "visual_requirements": (
                *plan.visual_requirements,
                VisualRequirement(
                    kind="character",
                    label="Aoi",
                    source_event_ids=(1,),
                    origin="catalog",
                    catalog_ref="0" * 64,
                ),
            )
        }
    )
    with pytest.raises(ValueError):
        verify_plan_against_projection(bad_catalog, revision, parsed.raw)


def test_rejects_blocking_findings() -> None:
    payload = payload_of(build()[1])
    payload["findings"] = [
        {
            "code": "dropped_dialogue",
            "event_ids": [4],
            "spans": [payload["events"][3]["span"]],  # type: ignore[index]
            "severity": "blocking",
            "remediation": "restore_missing_dialogue_event",
        }
    ]
    with pytest.raises(ValidationError):
        StoryPlan.model_validate(payload)
