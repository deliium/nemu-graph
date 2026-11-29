"""Canonical JSON schema tests for storyboards and revision metadata."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from nemu_graph.domain.revisions import ArtifactRef, ProjectDescriptor, RevisionManifest
from nemu_graph.domain.storyboard import Page, Panel, Storyboard

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "example-project"
PROJECT_ID = "11111111-1111-4111-8111-111111111111"
REVISION_ID = "55555555-5555-4555-8555-555555555555"
ARTIFACT_ID = "66666666-6666-4666-8666-666666666666"
SHA = "a" * 64


def _storyboard_payload() -> dict[str, object]:
    return {
        "schema_version": 1,
        "title": "Example",
        "pages": [
            {
                "id": "22222222-2222-4222-8222-222222222222",
                "panels": [
                    {
                        "id": "33333333-3333-4333-8333-333333333333",
                        "description": "Panel",
                        "dialogue": ["Line"],
                    }
                ],
            }
        ],
    }


def _artifact(**overrides: object) -> ArtifactRef:
    values: dict[str, object] = {
        "artifact_id": ARTIFACT_ID,
        "kind": "render",
        "path": "renders/example.png",
        "sha256": SHA,
    }
    values.update(overrides)
    return ArtifactRef.model_validate(values)


def _manifest(**overrides: object) -> RevisionManifest:
    values: dict[str, object] = {
        "schema_version": 1,
        "project_id": PROJECT_ID,
        "revision_id": REVISION_ID,
        "parent_revision_id": None,
        "storyboard_sha256": SHA,
        "artifacts": [],
    }
    values.update(overrides)
    return RevisionManifest.model_validate(values)


def test_checked_in_example_validates_and_round_trips() -> None:
    descriptor = ProjectDescriptor.model_validate_json((FIXTURES / "project.json").read_text())
    storyboard = Storyboard.model_validate_json((FIXTURES / "storyboard.json").read_text())

    assert descriptor.project_id.hex == PROJECT_ID.replace("-", "")
    assert storyboard.title == "雨の日の約束"
    assert storyboard.pages[0].panels[0].dialogue == ["「待った？」", "「ううん、今来たところ」"]

    round_tripped = Storyboard.model_validate_json(storyboard.model_dump_json())
    assert round_tripped == storyboard
    assert [page.id for page in round_tripped.pages] == [page.id for page in storyboard.pages]


def test_empty_drafts_are_allowed() -> None:
    assert Storyboard(schema_version=1, title="Draft", pages=[]).pages == []
    assert Page(id="22222222-2222-4222-8222-222222222222", panels=[]).panels == []
    assert (
        Panel(
            id="33333333-3333-4333-8333-333333333333",
            description="No words",
            dialogue=[],
        ).dialogue
        == []
    )


@pytest.mark.parametrize("version", [0, 2, "1", None, True, 1.0])
def test_unknown_or_coerced_schema_versions_are_rejected(version: object) -> None:
    payload = _storyboard_payload()
    payload["schema_version"] = version

    with pytest.raises(ValidationError):
        Storyboard.model_validate(payload)


def test_missing_schema_version_is_rejected() -> None:
    payload = _storyboard_payload()
    del payload["schema_version"]

    with pytest.raises(ValidationError):
        Storyboard.model_validate(payload)


def test_blank_title_and_description_are_rejected() -> None:
    payload = _storyboard_payload()
    payload["title"] = "   "
    with pytest.raises(ValidationError):
        Storyboard.model_validate(payload)

    payload = _storyboard_payload()
    payload["pages"][0]["panels"][0]["description"] = " "  # type: ignore[index]
    with pytest.raises(ValidationError):
        Storyboard.model_validate(payload)


def test_duplicate_ids_and_malformed_uuids_are_rejected() -> None:
    payload = _storyboard_payload()
    payload["pages"].append(payload["pages"][0])  # type: ignore[union-attr]
    with pytest.raises(ValidationError):
        Storyboard.model_validate(payload)

    payload = _storyboard_payload()
    payload["pages"][0]["panels"].append(payload["pages"][0]["panels"][0])  # type: ignore[index,union-attr]
    with pytest.raises(ValidationError):
        Storyboard.model_validate(payload)

    payload = _storyboard_payload()
    payload["pages"][0]["id"] = "not-a-uuid"  # type: ignore[index]
    with pytest.raises(ValidationError):
        Storyboard.model_validate(payload)


def test_forbidden_fields_are_rejected() -> None:
    payload = _storyboard_payload()
    payload["revision_id"] = REVISION_ID

    with pytest.raises(ValidationError):
        Storyboard.model_validate(payload)


def test_invalid_hashes_and_blank_paths_are_rejected() -> None:
    for bad_hash in ["A" * 64, "a" * 63, "g" * 64, ""]:
        with pytest.raises(ValidationError):
            _artifact(sha256=bad_hash)

    with pytest.raises(ValidationError):
        _artifact(path="  ")

    with pytest.raises(ValidationError):
        _manifest(storyboard_sha256="not-a-hash")


def test_duplicate_artifact_references_are_rejected() -> None:
    artifact = _artifact()
    with pytest.raises(ValidationError):
        _manifest(artifacts=[artifact, artifact])

    same_path = _artifact(artifact_id="77777777-7777-4777-8777-777777777777")
    with pytest.raises(ValidationError):
        _manifest(artifacts=[artifact, same_path])

    same_id = _artifact(path="renders/second.png")
    with pytest.raises(ValidationError):
        _manifest(artifacts=[artifact, same_id])


def test_self_parenting_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _manifest(parent_revision_id=REVISION_ID)


def test_descriptor_requires_nonblank_title() -> None:
    with pytest.raises(ValidationError):
        ProjectDescriptor(schema_version=1, project_id=PROJECT_ID, title=" ")

    descriptor = ProjectDescriptor.model_validate_json((FIXTURES / "project.json").read_text())
    assert descriptor.title == "NemuGraph Example Project"
