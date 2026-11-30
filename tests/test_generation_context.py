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

    workspace, revision = _revision(tmp_path)
    chapter = revision.project.chapters[0]
    script_path = workspace.root / "scripts" / "chapter.txt"
    script_path.write_bytes(FIXTURE_SCRIPT.read_bytes())
    source = load_script_source(workspace, "scripts/chapter.txt")

    hint = ChatMessage(
        role="user",
        content=(
            '{"repair":{"validation_class":"schema_mismatch"},'
            '"instruction":"Return exactly one JSON object that satisfies the supplied '
            'JSON Schema. Do not include prose."}'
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

    reduced = build_script_parse_input(revision, chapter.id, None, input_ceiling=3000)
    assert "description" not in reduced.payload["characters"][0]
    assert reduced.payload["characters"][0]["id"] == str(support.CHARACTER_ID)
    assert "constraints" in reduced.payload
    # Required source spans are never dropped.
    assert reduced.span_ids == ("sp0001", "sp0002", "sp0003", "sp0004", "sp0005")
    assert [span["span_id"] for span in reduced.payload["spans"]] == list(reduced.span_ids)

    no_catalog = build_script_parse_input(revision, chapter.id, None, input_ceiling=2500)
    assert no_catalog.payload["characters"] == []
    assert no_catalog.payload["locations"] == []
    assert "constraints" not in no_catalog.payload
    assert no_catalog.span_ids == reduced.span_ids

    with pytest.raises(GenerationInputError):
        build_script_parse_input(revision, chapter.id, None, input_ceiling=2000)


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
    return ParsedScriptV1.model_validate(normalized.model_dump(mode="json"))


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
