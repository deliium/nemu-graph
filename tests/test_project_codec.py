"""Deterministic versioned JSON codec and v1 migration tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from nemu_graph.domain.assets import AssetManifest
from nemu_graph.domain.project import Project
from nemu_graph.domain.project_codec import (
    decode_json_object,
    decode_project,
    encode_json,
    encode_project,
    validated_for_write,
)
from nemu_graph.domain.revisions import ProjectDescriptor

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "example-project"
PROJECT_ID = "11111111-1111-4111-8111-111111111111"
PAGE_ID = "22222222-2222-4222-8222-222222222222"
PANEL_ID = "33333333-3333-4333-8333-333333333333"


def test_historical_v2_catalog_bytes_survive_new_optional_fields() -> None:
    raw = (FIXTURES.with_name("example-project-v2") / "assets.json").read_bytes()
    manifest = AssetManifest.model_validate(decode_json_object(raw))
    encoded = encode_json(validated_for_write(manifest))
    assert hashlib.sha256(encoded).hexdigest() == (
        "ec09fc280ffd6604cdea30490407b4369707b5a8d46f6a97fc5ddfc5c3d22657"
    )
    assert encode_json(AssetManifest.model_validate(decode_json_object(encoded))) == encoded


def test_empty_synthesized_catalog_retains_original_defaults() -> None:
    manifest = AssetManifest(
        schema_version=1,
        project_id=_descriptor().project_id,
        revision_id=_descriptor().project_id,
    )
    assert encode_json(validated_for_write(manifest)) == (
        b'{"concepts":[],"pages":[],"project_id":"11111111-1111-4111-8111-111111111111",'
        b'"references":[],"renders":[],"revision_id":"11111111-1111-4111-8111-111111111111",'
        b'"schema_version":1,"sources":[],"visual_bible":{"appearances":[],"approvals":[],'
        b'"briefs":[],"characters":[],"entries":[],"locations":[],"variants":[]}}\n'
    )


def _descriptor() -> ProjectDescriptor:
    return ProjectDescriptor.model_validate_json((FIXTURES / "project.json").read_text())


def _raw() -> bytes:
    return (FIXTURES / "storyboard.json").read_bytes()


def test_v1_fixture_migrates_deterministically_and_preserves_identity() -> None:
    descriptor = _descriptor()
    first = decode_project(_raw(), descriptor)
    second = decode_project(_raw(), descriptor)

    assert encode_project(first) == encode_project(second)
    assert first == second
    assert str(first.id) == PROJECT_ID
    assert first.title == "NemuGraph Example Project"
    assert first.chapters[0].title == "雨の日の約束"
    assert str(first.chapters[0].pages[0].id) == PAGE_ID
    assert str(first.chapters[0].pages[0].panels[0].id) == PANEL_ID
    dialogue = first.chapters[0].pages[0].panels[0].dialogue
    assert [line.text for line in dialogue] == ["「待った？」", "「ううん、今来たところ」"]
    assert {line.kind for line in dialogue} == {"unspecified"}
    assert first.chapters[0].scenes == ()
    assert first.chapters[0].pages[0].canvas is None
    assert first.chapters[0].pages[0].reading_order.direction == "rtl"


def test_migration_records_raw_digest_and_json_pointers() -> None:
    raw = _raw()
    digest = hashlib.sha256(raw).hexdigest()
    project = decode_project(raw, _descriptor())

    assert project.source.kind == "legacy_v1"
    assert project.source.source_sha256 == digest
    assert project.source.anchor == "/"
    chapter = project.chapters[0]
    assert chapter.source.anchor == "/"
    page = chapter.pages[0]
    assert page.source.anchor == "/pages/0"
    panel = page.panels[0]
    assert panel.source.anchor == "/pages/0/panels/0"
    assert [line.source.anchor for line in panel.dialogue] == [
        "/pages/0/panels/0/dialogue/0",
        "/pages/0/panels/0/dialogue/1",
    ]


def test_v2_canonical_bytes_round_trip() -> None:
    project = decode_project(_raw(), _descriptor())
    encoded = encode_project(project)

    assert encoded.endswith(b"\n")
    assert encoded.count(b"\n") == 1
    assert decode_project(encoded, _descriptor()) == project
    assert encode_project(decode_project(encoded, _descriptor())) == encoded


def test_equivalent_v1_formatting_keeps_ids_but_changes_provenance() -> None:
    descriptor = _descriptor()
    payload = json.loads(_raw())
    reformatted = json.dumps(payload, indent=4).encode("utf-8")

    original = decode_project(_raw(), descriptor)
    alternate = decode_project(reformatted, descriptor)

    assert original.id == alternate.id
    assert original.chapters[0].id == alternate.chapters[0].id
    assert original.chapters[0].pages[0].id == alternate.chapters[0].pages[0].id
    assert original.chapters[0].pages[0].panels[0].id == alternate.chapters[0].pages[0].panels[0].id
    assert original.source.source_sha256 != alternate.source.source_sha256


@pytest.mark.parametrize("version", [0, 3, True, 1.0, "1", None])
def test_unknown_or_coerced_versions_are_rejected(version: object) -> None:
    payload = json.loads(_raw())
    payload["schema_version"] = version

    with pytest.raises(ValueError):
        decode_project(json.dumps(payload).encode("utf-8"), _descriptor())


def test_missing_version_is_rejected() -> None:
    payload = json.loads(_raw())
    del payload["schema_version"]

    with pytest.raises(ValueError):
        decode_project(json.dumps(payload).encode("utf-8"), _descriptor())


def test_duplicate_keys_are_rejected_at_every_depth() -> None:
    text = _raw().decode("utf-8")
    top_level = text.replace('"schema_version": 1,', '"schema_version": 1, "schema_version": 1,')
    nested = text.replace('"schema_version": 1,', '"schema_version": 1, "title": "shadow",')

    with pytest.raises(ValueError):
        decode_json_object(top_level.encode("utf-8"))
    with pytest.raises(ValueError):
        decode_project(nested.encode("utf-8"), _descriptor())


@pytest.mark.parametrize(
    "payload",
    [b"{not-json", b"[]", b"\xff\xfe", b"\xef\xbb\xbf{}", b'{"schema_version": NaN}'],
)
def test_malformed_documents_are_rejected(payload: bytes) -> None:
    with pytest.raises(ValueError):
        decode_project(payload, _descriptor())


def test_lone_surrogates_are_rejected() -> None:
    text = _raw().decode("utf-8").replace("雨の日の約束", "\\ud800")

    with pytest.raises(ValueError):
        decode_project(text.encode("utf-8"), _descriptor())


def test_extraneous_fields_are_rejected() -> None:
    payload = json.loads(_raw())
    payload["revision_id"] = "55555555-5555-4555-8555-555555555555"

    with pytest.raises(ValueError):
        decode_project(json.dumps(payload).encode("utf-8"), _descriptor())


def test_v2_project_id_must_match_descriptor() -> None:
    project = decode_project(_raw(), _descriptor())
    other = ProjectDescriptor(
        schema_version=1,
        project_id="99999999-9999-4999-8999-999999999999",
        title="Other",
    )

    with pytest.raises(ValueError):
        decode_project(encode_project(project), other)


def test_mutating_a_nested_field_after_construction_is_caught_before_write() -> None:
    project = decode_project(_raw(), _descriptor())
    panel = project.chapters[0].pages[0].panels[0]
    panel.intent = "   "

    with pytest.raises(ValueError):
        validated_for_write(project)
    with pytest.raises(ValueError):
        encode_project(project)
    assert isinstance(project, Project)
