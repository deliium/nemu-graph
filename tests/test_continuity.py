"""Contract and reducer tests for renderer-independent visual continuity."""

from __future__ import annotations

import copy
import json

import pytest
import support

from nemu_graph.domain.continuity import (
    ContinuityInputV1,
    ObservationFact,
    StateSlot,
    continuity_input_digest,
    decode_continuity_artifact,
    decode_continuity_input,
    encode_continuity_artifact,
    encode_continuity_input,
)
from nemu_graph.domain.values import VersionRef
from nemu_graph.errors import InvalidDataError
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.services.continuity import (
    bind_continuity_inputs,
    evaluate_continuity,
)


@pytest.fixture(scope="module")
def plan_context(tmp_path_factory: pytest.TempPathFactory):
    root = tmp_path_factory.mktemp("continuity")
    return support.publish_story_plan_fixture(root)


def _revision(ctx):
    workspace = ctx[0]
    return SQLiteProjectStore.open_existing(
        workspace, FilesystemArtifactStore(workspace)
    ).load_project_revision(ctx[1])


def _document(ctx, template=None):
    _, _, result, _ = ctx
    raw = support.materialize_continuity_document(
        support.continuity_template() if template is None else template,
        result.plan,
        result.plan_id,
    )
    return ContinuityInputV1.model_validate(raw)


def _bind(ctx, document=None):
    document = _document(ctx) if document is None else document
    encode = encode_continuity_input(document)
    return bind_continuity_inputs(
        ctx[2].plan,
        ctx[2].plan_id,
        _revision(ctx),
        document,
        continuity_input_digest(encode),
    )


def _codes(artifact) -> list[str]:
    return [finding.code for finding in artifact.findings]


def test_input_round_trip_is_byte_stable(plan_context) -> None:
    document = _document(plan_context)
    first = encode_continuity_input(document)
    second = encode_continuity_input(decode_continuity_input(first))
    assert first == second
    assert first.endswith(b"\n")


def test_reducer_is_deterministic(plan_context) -> None:
    artifact = evaluate_continuity(_bind(plan_context))
    again = evaluate_continuity(_bind(plan_context))
    assert encode_continuity_artifact(artifact) == encode_continuity_artifact(again)
    assert decode_continuity_artifact(encode_continuity_artifact(artifact)) == artifact


def test_wrong_plan_digest_and_event_anchor_are_rejected(plan_context) -> None:
    _, _, result, _ = plan_context
    document = _document(plan_context)
    with pytest.raises(InvalidDataError):
        bind_continuity_inputs(
            result.plan,
            "0" * 64,
            _revision(plan_context),
            document,
            "1" * 64,
        )
    raw = support.materialize_continuity_document(
        support.continuity_template(), result.plan, result.plan_id
    )
    raw["facts"][0]["event_sha256"] = "2" * 64
    document = ContinuityInputV1.model_validate(raw)
    with pytest.raises(InvalidDataError):
        _bind(plan_context, document)


def test_duplicate_declarations_and_ordinals_are_rejected(plan_context) -> None:
    _, _, _, _ = plan_context
    raw = support.continuity_template()
    raw["characters"].append(copy.deepcopy(raw["characters"][0]))
    with pytest.raises(ValueError):
        ContinuityInputV1.model_validate(raw)

    raw = support.continuity_template()
    raw["facts"].append(copy.deepcopy(raw["facts"][0]))
    with pytest.raises(ValueError):
        ContinuityInputV1.model_validate(raw)

    raw = support.continuity_template()
    raw["panel_bindings"].append(copy.deepcopy(raw["panel_bindings"][0]))
    with pytest.raises(ValueError):
        ContinuityInputV1.model_validate(raw)


def test_wrong_costume_owner_is_rejected(plan_context) -> None:
    _, _, result, _ = plan_context
    raw = support.materialize_continuity_document(
        support.continuity_template(), result.plan, result.plan_id
    )
    raw["costumes"][0]["character_id"] = raw["characters"][1]["id"]
    document = ContinuityInputV1.model_validate(raw)
    with pytest.raises(InvalidDataError):
        _bind(plan_context, document)


def test_unknown_fields_and_non_integer_versions_are_rejected() -> None:
    raw = support.continuity_template()
    raw["characters"][0]["nickname"] = "Aoi-chan"
    with pytest.raises(ValueError):
        ContinuityInputV1.model_validate(raw)

    raw = support.continuity_template()
    raw["schema_version"] = 1.0
    with pytest.raises(ValueError):
        ContinuityInputV1.model_validate(raw)

    raw = support.continuity_template()
    raw["schema_version"] = True
    with pytest.raises(ValueError):
        ContinuityInputV1.model_validate(raw)


def test_duplicate_json_keys_and_oversized_input_are_rejected(plan_context) -> None:
    with pytest.raises(ValueError):
        decode_continuity_input(b'{"schema_version":1,"schema_version":1}')
    _, _, result, _ = plan_context
    payload = support.materialize_continuity_document(
        support.continuity_template(), result.plan, result.plan_id
    )
    oversized = json.dumps(payload).encode() + b" " * (1024 * 1024)
    with pytest.raises(ValueError):
        decode_continuity_input(oversized)


def test_reversed_and_duplicate_panel_bindings_are_rejected(plan_context) -> None:
    _, _, result, _ = plan_context
    raw = support.materialize_continuity_document(
        support.continuity_template(), result.plan, result.plan_id
    )
    raw["panel_bindings"][0]["event_id"] = 5
    document = ContinuityInputV1.model_validate(raw)
    with pytest.raises(InvalidDataError):
        _bind(plan_context, document)

    raw = support.materialize_continuity_document(
        support.continuity_template(), result.plan, result.plan_id
    )
    raw["panel_bindings"].append(
        {
            "panel_id": "50000000-0000-4000-8000-000000000003",
            "event_id": 6,
        }
    )
    raw["panel_bindings"].append(
        {
            "panel_id": "50000000-0000-4000-8000-000000000003",
            "event_id": 7,
        }
    )
    with pytest.raises(ValueError):
        ContinuityInputV1.model_validate(raw)


def test_only_exact_catalog_versions_provide_hints(plan_context) -> None:
    bound = _bind(plan_context)
    candidates = [
        candidate
        for candidate in bound.candidates
        if candidate.kind == "character" and candidate.subject_id.hex.startswith("c0000000")
    ]
    assert candidates
    assert candidates[0].catalog_ref == VersionRef(id=support.CHARACTER_ID, version=1)
    assert candidates[0].event_ids

    _, _, result, _ = plan_context
    raw = support.materialize_continuity_document(
        support.continuity_template(), result.plan, result.plan_id
    )
    raw["characters"][0]["catalog_ref"]["version"] = 2
    document = ContinuityInputV1.model_validate(raw)
    with pytest.raises(InvalidDataError):
        _bind(plan_context, document)


def test_sorting_facts_preserves_submitted_pointers(plan_context) -> None:
    _, _, result, _ = plan_context
    raw = support.materialize_continuity_document(
        support.continuity_template(), result.plan, result.plan_id
    )
    raw["facts"].reverse()
    expected = {
        (int(item["event_id"]), int(item["ordinal"])): f"/facts/{index}"
        for index, item in enumerate(raw["facts"])
    }
    document = ContinuityInputV1.model_validate(raw)
    bound = _bind(plan_context, document)
    assert [fact.event_id for fact in bound.facts] == sorted(fact.event_id for fact in bound.facts)
    for fact in bound.facts:
        assert fact.pointer == expected[(fact.event_id, fact.ordinal)]


def test_reducer_tracks_costume_custody_and_environment(plan_context) -> None:
    artifact = evaluate_continuity(_bind(plan_context))
    codes = _codes(artifact)
    assert "unexplained_costume_change" in codes
    assert "prop_custody_conflict" in codes
    assert "unexplained_environment_change" in codes
    assert "panel_binding_missing" in codes

    final = artifact.snapshots[-1]
    confirmed = {item.slot.identity(): item for item in final.state.confirmed}
    costume = confirmed[("costume", "c0000000-0000-4000-8000-000000000001")]
    assert costume.slot.costume_id is not None
    assert costume.slot.costume_id.hex.startswith("d0000000")
    assert costume.provenance == "decision"
    custody = confirmed[("prop_custody", "f0000000-0000-4000-8000-000000000001")]
    assert custody.slot.holder_id is not None
    assert custody.slot.holder_id.hex.startswith("c0000000")

    binding_findings = [
        finding for finding in artifact.findings if finding.code == "panel_binding_missing"
    ]
    assert [finding.panel_id for finding in binding_findings] == [support.PANEL_PAGE_2]


def test_early_panel_excludes_later_scene_facts(plan_context) -> None:
    artifact = evaluate_continuity(_bind(plan_context))
    panel = next(
        snapshot for snapshot in artifact.snapshots if snapshot.panel_id == support.PANEL_RIGHT
    )
    confirmed = {item.slot.identity(): item for item in panel.state.confirmed}
    costume = confirmed[("costume", "c0000000-0000-4000-8000-000000000001")]
    assert costume.slot.costume_id is not None
    assert costume.slot.costume_id.hex.endswith("0001")
    custody = confirmed[("prop_custody", "f0000000-0000-4000-8000-000000000001")]
    assert custody.slot.holder_id is not None
    assert custody.slot.holder_id.hex.endswith("0001")


def test_dispute_is_not_canonical_and_resolves_with_anchored_transition(
    plan_context,
) -> None:
    artifact = evaluate_continuity(_bind(plan_context))
    disputed_codes = {
        "unexplained_costume_change",
        "prop_custody_conflict",
        "unexplained_environment_change",
    }
    disputes = [finding for finding in artifact.findings if finding.code in disputed_codes]
    assert disputes
    for finding in disputes:
        assert finding.current is not None
        assert finding.previous is not None

    final = artifact.snapshots[-1]
    assert not any(slot.kind == "costume" for slot in final.state.disputed)
    assert not any(slot.kind == "prop_custody" for slot in final.state.disputed)


def _minimal_document(
    first: StateSlot,
    second: StateSlot,
    *,
    plan_id: str,
    event_sha256: str,
) -> ContinuityInputV1:
    character_ids = [
        "c0000000-0000-4000-8000-000000000001",
        "c0000000-0000-4000-8000-000000000002",
    ]
    return ContinuityInputV1.model_validate(
        {
            "schema_version": 1,
            "story_plan_id": plan_id,
            "characters": [
                {"id": value, "name": f"C{index}"} for index, value in enumerate(character_ids)
            ],
            "facts": [
                {
                    "kind": "observation",
                    "event_id": 1,
                    "event_sha256": event_sha256,
                    "ordinal": 1,
                    "slot": {
                        "kind": "presence",
                        "character_id": character_ids[0],
                        "presence": "present",
                    },
                },
                {
                    "kind": "observation",
                    "event_id": 1,
                    "event_sha256": event_sha256,
                    "ordinal": 2,
                    "slot": {
                        "kind": "presence",
                        "character_id": character_ids[1],
                        "presence": "present",
                    },
                },
                {
                    "kind": "observation",
                    "event_id": 1,
                    "event_sha256": event_sha256,
                    "ordinal": 3,
                    "slot": first.model_dump(mode="json"),
                },
                {
                    "kind": "observation",
                    "event_id": 1,
                    "event_sha256": event_sha256,
                    "ordinal": 4,
                    "slot": second.model_dump(mode="json"),
                },
            ],
        }
    )


def test_reciprocal_positions_conflict_but_axes_coexist(plan_context) -> None:
    aoi = "c0000000-0000-4000-8000-000000000001"
    ren = "c0000000-0000-4000-8000-000000000002"
    left = StateSlot(
        kind="relative_position",
        subject_id=aoi,
        reference_id=ren,
        relation="left_of",
    )
    reciprocal = StateSlot(
        kind="relative_position",
        subject_id=ren,
        reference_id=aoi,
        relation="left_of",
    )
    depth = StateSlot(
        kind="relative_position",
        subject_id=aoi,
        reference_id=ren,
        relation="in_front_of",
    )
    plan = plan_context[2].plan
    document = _minimal_document(
        left,
        reciprocal,
        plan_id=plan_context[2].plan_id,
        event_sha256=plan.events[0].sha256,
    )
    bound = _bind(plan_context, document)
    artifact = evaluate_continuity(bound)
    assert "spatial_conflict" in _codes(artifact)

    document = _minimal_document(
        left,
        depth,
        plan_id=plan_context[2].plan_id,
        event_sha256=plan.events[0].sha256,
    )
    bound = _bind(plan_context, document)
    artifact = evaluate_continuity(bound)
    assert "spatial_conflict" not in _codes(artifact)


def test_observation_facts_require_a_value_slot() -> None:
    with pytest.raises(ValueError):
        ObservationFact.model_validate(
            {
                "kind": "observation",
                "event_id": 1,
                "event_sha256": "0" * 64,
                "ordinal": 1,
                "slot": {
                    "kind": "costume",
                    "character_id": "c0000000-0000-4000-8000-000000000001",
                },
            }
        )
