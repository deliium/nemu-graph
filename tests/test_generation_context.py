"""Minimal stage context, script input, and prompt-budget coverage."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import support

from nemu_graph.errors import GenerationInputError, InvalidDataError, NotFoundError
from nemu_graph.generation.stage_outputs import NarrativePlanV1, ParsedScriptV1
from nemu_graph.generation.stages import (
    CONTINUITY_SPEC,
    NARRATIVE_PLAN_SPEC,
    SCRIPT_PARSE_SPEC,
    canonical_json_bytes,
    estimate_input_tokens,
)
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.script_inputs import (
    MAX_SCRIPT_BYTES,
    load_script_source,
)
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.services.generation_context import (
    build_continuity_input,
    build_narrative_plan_input,
    build_script_parse_input,
    select_catalog,
)

FIXTURE_SCRIPT = Path(__file__).resolve().parent / "fixtures" / "chapter-script.txt"


def _revision(tmp_path: Path):
    workspace, revision_id = support.publish_example_project(tmp_path)
    store = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
    return workspace, store.load_project_revision(revision_id)


def test_revision_projection_is_deterministic_and_bounded(tmp_path: Path) -> None:
    _, revision = _revision(tmp_path)
    chapter = revision.project.chapters[0]

    first = build_script_parse_input(revision, chapter.id, None, input_ceiling=8192)
    second = build_script_parse_input(revision, chapter.id, None, input_ceiling=8192)

    assert first.digest == second.digest
    assert first.span_ids == ("sp0001", "sp0002", "sp0003", "sp0004", "sp0005")
    assert first.estimated_input_tokens == estimate_input_tokens(first.messages)
    assert first.estimated_input_tokens <= 8192
    payload = first.payload
    assert payload["source"]["kind"] == "revision_projection"
    assert [scene["intent"] for scene in payload["scenes"]] == ["雨のバス停で二人が再会する。"]
    # Only the referenced character and location are projected.
    assert [item["name"] for item in payload["characters"]] == ["Aoi"]
    assert [item["name"] for item in payload["locations"]] == ["雨のバス停"]
    encoded = json.dumps(payload, ensure_ascii=False)
    assert "no gore" not in encoded
    assert "Rain reunion" not in encoded
    assert "reviewer" not in encoded


def test_explicit_script_is_bounded_hashed_and_ordered(tmp_path: Path) -> None:
    workspace, revision = _revision(tmp_path)
    script_path = workspace.root / "scripts" / "chapter.txt"
    script_path.write_bytes(FIXTURE_SCRIPT.read_bytes())

    source = load_script_source(workspace, "scripts/chapter.txt")
    assert source.sha256 == support.sha256(FIXTURE_SCRIPT.read_bytes())
    assert [span.span_id for span in source.spans] == ["sp0001", "sp0002", "sp0003"]

    stage_input = build_script_parse_input(
        revision,
        revision.project.chapters[0].id,
        source,
        input_ceiling=8192,
    )
    assert stage_input.payload["source"]["kind"] == "script"
    assert [span["text"] for span in stage_input.payload["spans"]] == [
        span.text for span in source.spans
    ]
    assert stage_input.span_ids == ("sp0001", "sp0002", "sp0003")
    # Exact character mention is projected; unrelated lore is not.
    assert [item["name"] for item in stage_input.payload["characters"]] == ["Aoi"]


def test_script_rejects_unsafe_paths_and_oversized_input(tmp_path: Path) -> None:
    workspace, _ = _revision(tmp_path)

    with pytest.raises(InvalidDataError):
        load_script_source(workspace, "scripts/../../project.json")
    with pytest.raises(InvalidDataError):
        load_script_source(workspace, "knowledge/chapter.txt")
    with pytest.raises(InvalidDataError):
        load_script_source(workspace, "scripts/chapter.json")
    with pytest.raises(NotFoundError):
        load_script_source(workspace, "scripts/missing.txt")

    target = workspace.root / "scripts" / "real.txt"
    target.write_text("hello", encoding="utf-8")
    link = workspace.root / "scripts" / "link.txt"
    link.symlink_to(target)
    with pytest.raises(InvalidDataError):
        load_script_source(workspace, "scripts/link.txt")

    target.write_bytes(b"\xff\xfe")
    with pytest.raises(InvalidDataError):
        load_script_source(workspace, "scripts/real.txt")

    target.write_bytes(b"x" * (MAX_SCRIPT_BYTES + 1))
    with pytest.raises(InvalidDataError):
        load_script_source(workspace, "scripts/real.txt")


def test_stage_input_budget_is_enforced_before_dispatch(tmp_path: Path) -> None:
    _, revision = _revision(tmp_path)
    chapter = revision.project.chapters[0]

    with pytest.raises(GenerationInputError):
        build_script_parse_input(revision, chapter.id, None, input_ceiling=512)


def test_repair_prompt_fits_the_default_budget_for_both_fixtures(tmp_path: Path) -> None:
    from nemu_graph.generation.models import ChatMessage
    from nemu_graph.services.generation_gateway import REPAIR_INSTRUCTION

    workspace, revision = _revision(tmp_path)
    chapter = revision.project.chapters[0]
    script_path = workspace.root / "scripts" / "chapter.txt"
    script_path.write_bytes(FIXTURE_SCRIPT.read_bytes())
    source = load_script_source(workspace, "scripts/chapter.txt")

    hint = ChatMessage(
        role="user",
        content=json.dumps(
            {
                "repair": {"validation_class": "schema_mismatch"},
                "instruction": REPAIR_INSTRUCTION,
            },
            separators=(",", ":"),
        ),
    )
    for stage_input in (
        build_script_parse_input(revision, chapter.id, None, input_ceiling=4096),
        build_script_parse_input(revision, chapter.id, source, input_ceiling=4096),
    ):
        assert stage_input.estimated_input_tokens <= 4096
        assert estimate_input_tokens((*stage_input.messages, hint)) <= 4096


def test_optional_facts_are_dropped_deterministically_before_rejecting(tmp_path: Path) -> None:
    _, revision = _revision(tmp_path)
    chapter = revision.project.chapters[0]

    reduced = build_script_parse_input(revision, chapter.id, None, input_ceiling=3100)
    assert "description" not in reduced.payload["characters"][0]
    assert reduced.payload["characters"][0]["id"] == str(support.CHARACTER_ID)
    assert "constraints" in reduced.payload
    # Required source spans are never dropped.
    assert reduced.span_ids == ("sp0001", "sp0002", "sp0003", "sp0004", "sp0005")
    assert [span["span_id"] for span in reduced.payload["spans"]] == list(reduced.span_ids)

    no_catalog = build_script_parse_input(revision, chapter.id, None, input_ceiling=2800)
    assert no_catalog.payload["characters"] == []
    assert no_catalog.payload["locations"] == []
    assert "constraints" not in no_catalog.payload
    assert no_catalog.span_ids == reduced.span_ids

    with pytest.raises(GenerationInputError):
        build_script_parse_input(revision, chapter.id, None, input_ceiling=2600)


def _parsed_script(revision) -> ParsedScriptV1:
    chapter = revision.project.chapters[0]
    stage_input = build_script_parse_input(revision, chapter.id, None, input_ceiling=8192)
    draft = SCRIPT_PARSE_SPEC.draft_model.model_validate(
        {
            "schema_version": 1,
            "scenes": [
                {
                    "intent": "雨のバス停で再会する。",
                    "source_span_ids": ["sp0001"],
                    "location_label": "雨のバス停",
                    "character_labels": ["Aoi"],
                    "beat_candidates": [
                        {
                            "intent": "二人は再会する。",
                            "source_span_ids": ["sp0002"],
                        }
                    ],
                },
                {
                    "intent": "会話が続く。",
                    "source_span_ids": ["sp0003", "sp0004", "sp0005"],
                    "beat_candidates": [],
                },
            ],
        }
    )
    normalized = SCRIPT_PARSE_SPEC.normalize(draft, stage_input)
    parsed = ParsedScriptV1.model_validate(normalized.model_dump(mode="json"))
    assert parsed.scenes[0].location_id == support.LOCATION_ID
    assert parsed.scenes[0].character_ids == (support.CHARACTER_ID,)
    assert parsed.scenes[1].location_id is None
    return parsed


def test_narrative_and_continuity_inputs_use_typed_upstream_only(tmp_path: Path) -> None:
    _, revision = _revision(tmp_path)
    parsed = _parsed_script(revision)
    chapter = revision.project.chapters[0]

    plan_input = build_narrative_plan_input(revision, chapter.id, parsed, input_ceiling=8192)
    assert plan_input.upstream_keys == ("s001b001",)
    assert plan_input.payload["candidates"] == [
        {"candidate_key": "s001b001", "intent": "二人は再会する。"}
    ]
    assert "spans" not in plan_input.payload

    plan_draft = NARRATIVE_PLAN_SPEC.draft_model.model_validate(
        {
            "schema_version": 1,
            "beats": [
                {
                    "candidate_key": "s001b001",
                    "objective": "再会を描く。",
                    "character_ids": [str(support.CHARACTER_ID)],
                    "location_id": str(support.LOCATION_ID),
                    "state_before": [],
                    "state_after": [
                        {
                            "subject_id": str(support.CHARACTER_ID),
                            "attribute": "location",
                            "value": "雨のバス停",
                        }
                    ],
                }
            ],
        }
    )
    normalized = NARRATIVE_PLAN_SPEC.normalize(plan_draft, plan_input)
    plan = NarrativePlanV1.model_validate(normalized.model_dump(mode="json"))
    assert plan.beats[0].beat_key == "p001"

    wrong_kind = plan_draft.model_dump(mode="json")
    wrong_kind["beats"][0]["character_ids"] = [str(support.LOCATION_ID)]
    with pytest.raises(ValueError, match="unknown_character_reference"):
        NARRATIVE_PLAN_SPEC.normalize(
            NARRATIVE_PLAN_SPEC.draft_model.model_validate(wrong_kind), plan_input
        )

    continuity_input = build_continuity_input(revision, chapter.id, plan, input_ceiling=8192)
    assert continuity_input.upstream_keys == ("p001",)
    assert continuity_input.payload["beats"][0]["beat_key"] == "p001"
    assert "spans" not in continuity_input.payload
    assert "candidates" not in continuity_input.payload


def test_reference_validation_rejects_unknown_ids(tmp_path: Path) -> None:
    _, revision = _revision(tmp_path)
    chapter = revision.project.chapters[0]
    stage_input = build_script_parse_input(revision, chapter.id, None, input_ceiling=8192)

    draft = SCRIPT_PARSE_SPEC.draft_model.model_validate(
        {
            "schema_version": 1,
            "scenes": [
                {
                    "intent": "x",
                    "source_span_ids": ["sp9999"],
                    "beat_candidates": [],
                }
            ],
        }
    )
    with pytest.raises(ValueError):
        SCRIPT_PARSE_SPEC.normalize(draft, stage_input)

    incomplete = SCRIPT_PARSE_SPEC.draft_model.model_validate({"schema_version": 1, "scenes": []})
    with pytest.raises(ValueError):
        SCRIPT_PARSE_SPEC.normalize(incomplete, stage_input)


def test_catalog_selection_omits_unreferenced_entries(tmp_path: Path) -> None:
    _, revision = _revision(tmp_path)
    chapter = revision.project.chapters[0]
    selection = select_catalog(revision, chapter)
    assert set(selection.ids) == {support.CHARACTER_ID, support.LOCATION_ID}
    assert CONTINUITY_SPEC.stage == "continuity"
    assert canonical_json_bytes({"b": 1, "a": 2}) == b'{"a":2,"b":1}'


def _repair_hint():
    from nemu_graph.generation.models import ChatMessage

    return ChatMessage(
        role="user",
        content=(
            '{"repair":{"validation_class":"schema_mismatch"},'
            '"instruction":"Return exactly one JSON object that satisfies the supplied '
            'JSON Schema. Do not include prose."}'
        ),
    )


@pytest.mark.parametrize("use_script", [False, True])
def test_all_stages_fit_default_budget_for_both_real_routes(
    tmp_path: Path, use_script: bool
) -> None:
    from nemu_graph.generation.stages import NARRATIVE_PLAN_SPEC, spec_for

    workspace, revision = _revision(tmp_path)
    chapter = revision.project.chapters[0]
    source = None
    if use_script:
        script_path = workspace.root / "scripts" / "chapter.txt"
        script_path.write_bytes(FIXTURE_SCRIPT.read_bytes())
        source = load_script_source(workspace, "scripts/chapter.txt")
    parse_input = build_script_parse_input(revision, chapter.id, source, input_ceiling=4096)
    spans = [span["span_id"] for span in parse_input.payload["spans"]]
    draft = SCRIPT_PARSE_SPEC.draft_model.model_validate(
        {
            "schema_version": 1,
            "scenes": [
                {
                    "intent": f"scene {span_id}",
                    "source_span_ids": [span_id],
                    "character_labels": ["Aoi"],
                    "location_label": "雨のバス停",
                    "beat_candidates": [
                        {"intent": f"beat {span_id}", "source_span_ids": [span_id]}
                    ],
                }
                for span_id in spans
            ],
        }
    )
    parsed = ParsedScriptV1.model_validate(
        SCRIPT_PARSE_SPEC.normalize(draft, parse_input).model_dump(mode="json")
    )
    plan_input = build_narrative_plan_input(revision, chapter.id, parsed, input_ceiling=4096)
    all_candidates = [candidate for scene in parsed.scenes for candidate in scene.beat_candidates]
    character_ids = parsed.scenes[0].character_ids
    location_id = parsed.scenes[0].location_id
    plan_draft = NARRATIVE_PLAN_SPEC.draft_model.model_validate(
        {
            "schema_version": 1,
            "beats": [
                {
                    "candidate_key": candidate.candidate_key,
                    "objective": candidate.intent,
                    "character_ids": [str(value) for value in character_ids],
                    "location_id": None if location_id is None else str(location_id),
                    "state_before": [],
                    "state_after": [],
                }
                for candidate in all_candidates
            ],
        }
    )
    plan = NarrativePlanV1.model_validate(
        NARRATIVE_PLAN_SPEC.normalize(plan_draft, plan_input).model_dump(mode="json")
    )
    continuity_input = build_continuity_input(revision, chapter.id, plan, input_ceiling=4096)

    hint = _repair_hint()
    for stage_input in (parse_input, plan_input, continuity_input):
        assert stage_input.estimated_input_tokens <= 4096
        assert estimate_input_tokens((*stage_input.messages, hint)) <= 4096
    assert spec_for("continuity") is CONTINUITY_SPEC


def test_required_references_survive_reduction_ladder(tmp_path: Path) -> None:
    from nemu_graph.generation.stages import NARRATIVE_PLAN_SPEC

    _, revision = _revision(tmp_path)
    chapter = revision.project.chapters[0]
    parsed = _parsed_script(revision)
    plan_input = build_narrative_plan_input(revision, chapter.id, parsed, input_ceiling=3500)
    assert support.CHARACTER_ID in plan_input.catalog_ids
    assert support.LOCATION_ID in plan_input.catalog_ids

    plan_draft = NARRATIVE_PLAN_SPEC.draft_model.model_validate(
        {
            "schema_version": 1,
            "beats": [
                {
                    "candidate_key": "s001b001",
                    "objective": "再会を描く。",
                    "character_ids": [str(support.CHARACTER_ID)],
                    "location_id": str(support.LOCATION_ID),
                    "state_before": [],
                    "state_after": [],
                }
            ],
        }
    )
    plan = NarrativePlanV1.model_validate(
        NARRATIVE_PLAN_SPEC.normalize(plan_draft, plan_input).model_dump(mode="json")
    )
    continuity_input = build_continuity_input(revision, chapter.id, plan, input_ceiling=2700)
    exposed = {
        record["id"]
        for group in ("characters", "locations")
        for record in continuity_input.payload.get(group, [])
    }
    assert str(support.CHARACTER_ID) in exposed
    assert str(support.LOCATION_ID) in exposed


def test_unknown_labels_stay_labels_and_never_invent_ids(tmp_path: Path) -> None:
    _, revision = _revision(tmp_path)
    chapter = revision.project.chapters[0]
    stage_input = build_script_parse_input(revision, chapter.id, None, input_ceiling=8192)
    spans = list(stage_input.span_ids)
    draft = SCRIPT_PARSE_SPEC.draft_model.model_validate(
        {
            "schema_version": 1,
            "scenes": [
                {
                    "intent": f"x {span_id}",
                    "source_span_ids": [span_id],
                    "location_label": "Unknown place",
                    "character_labels": ["Unknown person"],
                    "beat_candidates": [],
                }
                for span_id in spans
            ],
        }
    )
    parsed = ParsedScriptV1.model_validate(
        SCRIPT_PARSE_SPEC.normalize(draft, stage_input).model_dump(mode="json")
    )
    assert parsed.scenes[0].location_label == "Unknown place"
    assert parsed.scenes[0].character_labels == ("Unknown person",)
    assert parsed.scenes[0].location_id is None
    assert parsed.scenes[0].character_ids == ()


def test_reordered_and_duplicate_span_references_are_rejected(tmp_path: Path) -> None:
    from nemu_graph.generation.stages import StageValidationError

    _, revision = _revision(tmp_path)
    chapter = revision.project.chapters[0]
    stage_input = build_script_parse_input(revision, chapter.id, None, input_ceiling=8192)
    first, second = stage_input.span_ids[:2]

    reordered = SCRIPT_PARSE_SPEC.draft_model.model_validate(
        {
            "schema_version": 1,
            "scenes": [
                {
                    "intent": "x",
                    "source_span_ids": [second, first],
                    "beat_candidates": [],
                }
            ],
        }
    )
    with pytest.raises(StageValidationError, match="unordered_span_reference"):
        SCRIPT_PARSE_SPEC.normalize(reordered, stage_input)

    duplicate = SCRIPT_PARSE_SPEC.draft_model.model_validate(
        {
            "schema_version": 1,
            "scenes": [
                {
                    "intent": "x",
                    "source_span_ids": [first, first],
                    "beat_candidates": [],
                }
            ],
        }
    )
    with pytest.raises(StageValidationError, match="unordered_span_reference"):
        SCRIPT_PARSE_SPEC.normalize(duplicate, stage_input)


def test_ambiguous_catalog_label_resolves_to_no_id(tmp_path: Path) -> None:
    _, revision = _revision(tmp_path)
    chapter = revision.project.chapters[0]
    stage_input = build_script_parse_input(revision, chapter.id, None, input_ceiling=8192)
    characters = stage_input.payload["characters"]
    assert isinstance(characters, list)
    duplicate = dict(characters[0])
    duplicate["id"] = str(support.APPEARANCE_ID)
    characters.append(duplicate)

    draft = SCRIPT_PARSE_SPEC.draft_model.model_validate(
        {
            "schema_version": 1,
            "scenes": [
                {
                    "intent": f"scene {span_id}",
                    "source_span_ids": [span_id],
                    "character_labels": ["Aoi"],
                    "beat_candidates": [],
                }
                for span_id in stage_input.span_ids
            ],
        }
    )
    parsed = ParsedScriptV1.model_validate(
        SCRIPT_PARSE_SPEC.normalize(draft, stage_input).model_dump(mode="json")
    )
    assert all(scene.character_ids == () for scene in parsed.scenes)


def test_wrong_kind_catalog_reference_is_rejected(tmp_path: Path) -> None:
    from nemu_graph.generation.stage_outputs import NarrativePlanDraftV1
    from nemu_graph.generation.stages import (
        NARRATIVE_PLAN_SPEC,
        StageValidationError,
    )

    _, revision = _revision(tmp_path)
    chapter = revision.project.chapters[0]
    parse_input = build_script_parse_input(revision, chapter.id, None, input_ceiling=8192)
    draft = SCRIPT_PARSE_SPEC.draft_model.model_validate(
        {
            "schema_version": 1,
            "scenes": [
                {
                    "intent": f"scene {span_id}",
                    "source_span_ids": [span_id],
                    "beat_candidates": [
                        {"intent": f"beat {span_id}", "source_span_ids": [span_id]}
                    ],
                }
                for span_id in parse_input.span_ids
            ],
        }
    )
    parsed = ParsedScriptV1.model_validate(
        SCRIPT_PARSE_SPEC.normalize(draft, parse_input).model_dump(mode="json")
    )
    plan_input = build_narrative_plan_input(revision, chapter.id, parsed, input_ceiling=8192)
    candidate = parsed.scenes[0].beat_candidates[0].candidate_key
    plan_draft = NarrativePlanDraftV1.model_validate(
        {
            "schema_version": 1,
            "beats": [
                {
                    "candidate_key": candidate,
                    "objective": "x",
                    "character_ids": [str(support.CHARACTER_ID)],
                    "location_id": str(support.CHARACTER_ID),
                }
            ],
        }
    )
    with pytest.raises(StageValidationError, match="unknown_location_reference"):
        NARRATIVE_PLAN_SPEC.normalize(plan_draft, plan_input)


def test_script_digest_changes_when_bytes_change(tmp_path: Path) -> None:
    workspace, _ = _revision(tmp_path)
    script_path = workspace.root / "scripts" / "chapter.txt"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_bytes(b"Aoi waits at the bus stop.\n")
    first = load_script_source(workspace, "scripts/chapter.txt")

    script_path.write_bytes(b"Aoi boards the bus.\n")
    second = load_script_source(workspace, "scripts/chapter.txt")

    assert first.sha256 != second.sha256


def test_reviews_outside_the_selected_chapter_are_not_projected(tmp_path: Path) -> None:
    from uuid import UUID

    from nemu_graph.domain.revision_bundle import PageReviewTarget, ReviewDecision

    _, revision = _revision(tmp_path)
    chapter = revision.project.chapters[0]
    page_id = chapter.pages[0].id
    outside = UUID("40000000-0000-4000-8000-0000000000ff")
    manifest = revision.manifest
    assert hasattr(manifest, "reviews")
    reviews = (
        ReviewDecision(
            id=UUID("c0000000-0000-4000-8000-000000000011"),
            reviewer_id=support.REVIEWER_ID,
            target=PageReviewTarget(kind="page", page_id=page_id),
            decision="approve",
        ),
        ReviewDecision(
            id=UUID("c0000000-0000-4000-8000-000000000012"),
            reviewer_id=support.REVIEWER_ID,
            target=PageReviewTarget(kind="page", page_id=outside),
            decision="request_changes",
        ),
    )
    from dataclasses import replace

    updated = replace(
        revision,
        manifest=manifest.model_copy(update={"reviews": reviews}),
    )

    stage_input = build_script_parse_input(updated, chapter.id, None, input_ceiling=8192)
    constraints = stage_input.payload["constraints"]
    assert isinstance(constraints, dict)
    assert constraints["reviews"] == [
        {"target": {"kind": "page", "id": str(page_id)}, "decision": "approve"}
    ]
