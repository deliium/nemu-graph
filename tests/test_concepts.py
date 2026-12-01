"""Strict contract, identity, and pinned catalog tests for visual development."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from pydantic import ValidationError
from support import CHARACTER_ID, REVISION_ID, asset_manifest, source, two_page_project

from nemu_graph.domain.concepts import (
    MAX_CONCEPT_INPUT_BYTES,
    AuthoredConceptFactV1,
    CandidatePackageV1,
    ConceptInputV1,
    ConceptReviewCommandV1,
    DesignCandidate,
    concept_digest,
    concept_id,
    decode_concept,
    encode_concept,
    resolve_dependency,
)
from nemu_graph.domain.values import VersionRef
from nemu_graph.domain.visual_bible import BriefDesignV1, DesignSheetV1, EntrySubject
from nemu_graph.errors import InvalidDataError
from nemu_graph.services.workflow_runs import ConceptRunInputsV1, StartWorkflow

DIGEST = "1" * 64
CHARACTER = EntrySubject(kind="character", ref=VersionRef(id=CHARACTER_ID, version=1))


def _input() -> ConceptInputV1:
    return ConceptInputV1(
        story_plan_id=DIGEST,
        track="character",
        subject=CHARACTER,
        sheet_kinds=("turnaround",),
        facts=(AuthoredConceptFactV1(id="uniform", text="Navy jacket", event_id=1),),
        constraints=("Keep the existing silhouette",),
    )


def test_canonical_codec_validates_version_digest_and_length() -> None:
    document = _input()
    payload = encode_concept(document)
    digest = concept_digest(payload)
    assert decode_concept(payload, ConceptInputV1, expected_sha256=digest) == document
    assert concept_id("brief", document) == concept_id("brief", document.model_copy())
    assert concept_id("brief", document) != concept_id("candidate", document)

    with pytest.raises(ValueError, match="digest_mismatch"):
        decode_concept(payload, ConceptInputV1, expected_sha256="0" * 64)
    with pytest.raises(ValueError, match="document_too_large"):
        decode_concept(b" " * (MAX_CONCEPT_INPUT_BYTES + 1), ConceptInputV1)
    with pytest.raises(ValueError, match="noncanonical_document"):
        changed = b" " + payload
        decode_concept(changed, ConceptInputV1, expected_sha256=concept_digest(changed))


@pytest.mark.parametrize(
    "change",
    [
        {"schema_version": True},
        {"schema_version": 2},
        {"unknown_key": 1},
        {"facts": [{"id": "bad id", "text": "Navy jacket"}]},
        {"facts": [{"id": "a", "text": "Navy jacket", "event_id": "1"}]},
        {"facts": [{"id": "a", "text": "Navy jacket"}, {"id": "a", "text": "Canvas bag"}]},
        {"constraints": ["雨" * 86]},
    ],
)
def test_strict_authored_contract_rejects_invalid_input(change: dict[str, object]) -> None:
    payload = json.dumps({**_input().model_dump(mode="json"), **change}).encode()
    with pytest.raises(ValueError, match="invalid_document"):
        decode_concept(payload, ConceptInputV1)


def test_review_command_requires_exact_candidate_and_revision_note() -> None:
    command = {
        "schema_version": 1,
        "decision_id": str(uuid4()),
        "review_id": str(uuid4()),
        "expected_head": str(REVISION_ID),
        "expected_entry": None,
        "candidate": {"id": str(uuid4()), "version": 1},
        "action": "approve",
        "reviewer_id": str(uuid4()),
    }
    approve = decode_concept(json.dumps(command).encode(), ConceptReviewCommandV1)
    assert approve.action == "approve"
    with pytest.raises(ValueError, match="invalid_document"):
        decode_concept(json.dumps({**command, "action": "revise"}).encode(), ConceptReviewCommandV1)
    with pytest.raises(ValueError, match="invalid_document"):
        decode_concept(json.dumps({**command, "candidate": None}).encode(), ConceptReviewCommandV1)


def test_dependency_tracks_exact_slot_and_the_approval_even_with_same_blob() -> None:
    assets = asset_manifest(two_page_project())
    catalog = assets.visual_bible
    previous, applicable = resolve_dependency(assets, CHARACTER)
    assert applicable is not None
    entry = catalog.entries[0]
    blank = assets.model_copy(deep=True)
    blank.visual_bible.entries = ()
    absent, applicable = resolve_dependency(blank, CHARACTER)
    assert applicable is None
    assert absent.fingerprint != previous.fingerprint

    unrelated = EntrySubject(kind="project_style")
    assert resolve_dependency(blank, unrelated) == resolve_dependency(assets, unrelated)
    catalog.entries += (entry.model_copy(update={"version": entry.version + 1}),)
    refreshed, new = resolve_dependency(assets, CHARACTER)
    assert new is not None
    assert refreshed.fingerprint != previous.fingerprint


def test_package_derives_review_set_from_sheet_coverage() -> None:
    assets = asset_manifest(two_page_project())
    brief = assets.visual_bible.briefs[0]
    brief.design = BriefDesignV1(track="character", sheet_kinds=("costume",), planner_digest=DIGEST)
    brief_ref = VersionRef(id=brief.id, version=brief.version)
    variant = assets.visual_bible.variants[0]
    variant.sheets = (DesignSheetV1(kind="costume", asset=variant.concept_assets[0]),)
    draft = variant.model_copy(
        update={"id": uuid4(), "concept_assets": (), "sheets": (), "source": source()}
    )
    candidates = tuple(
        DesignCandidate(
            ref=VersionRef(id=record.id, version=record.version),
            brief=brief_ref,
            variant=VersionRef(id=record.id, version=record.version),
            round=0,
            alternative_key=uuid4(),
        )
        for record in sorted((variant, draft), key=lambda item: item.id)
    )
    package = CandidatePackageV1(
        round=0,
        brief=brief,
        candidates=candidates,
        variants=(variant, draft),
        assets=assets.concepts,
    )
    (complete,) = package.review_set()
    assert complete.variant.id == variant.id
    assert decode_concept(encode_concept(package), CandidatePackageV1) == package

    with pytest.raises(ValidationError, match="duplicate_alternative"):
        second = candidates[1].model_copy(update={"alternative_key": candidates[0].alternative_key})
        CandidatePackageV1(
            round=0,
            brief=brief,
            candidates=(candidates[0], second),
            variants=(variant, draft),
            assets=assets.concepts,
        )


@pytest.mark.parametrize("planner", ["structured", "fixture"])
@pytest.mark.parametrize("media", ["artist", "fixture"])
def test_runtime_selectors_are_independent_and_opt_in(planner: str, media: str) -> None:
    project = two_page_project()
    values = {
        "story_plan_base": REVISION_ID,
        "story_plan_id": DIGEST,
        "storyboard_sha256": DIGEST,
        "track": "character",
        "subject": CHARACTER,
        "sheet_kinds": ("turnaround",),
        "input_sha256": DIGEST,
        "planner": planner,
        "media": media,
        "fixture_replies_sha256": DIGEST if planner == "fixture" else None,
        "artist_manifest_sha256": DIGEST if media == "artist" else None,
    }
    selectors = ConceptRunInputsV1.model_validate(values)
    run_args = (uuid4(), project.id, project.chapters[0].id, REVISION_ID)
    assert StartWorkflow(*run_args, generation_mode="visual-development", concept=selectors)
    with pytest.raises(InvalidDataError):
        StartWorkflow(*run_args, concept=selectors)
    with pytest.raises(InvalidDataError):
        StartWorkflow(
            *run_args, generation_mode="visual-development", concept=selectors, develop_concept=True
        )
    with pytest.raises(ValidationError):
        ConceptRunInputsV1.model_validate(
            {**values, "fixture_replies_sha256": None if planner == "fixture" else DIGEST}
        )
