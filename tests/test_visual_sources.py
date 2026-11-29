"""Explicit Markdown source normalization and safety tests."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from support import CHARACTER_ID, LOCATION_ID, descriptor

from nemu_graph.domain.visual_bible import Character, ConceptBrief, Location
from nemu_graph.errors import InvalidDataError, NotFoundError
from nemu_graph.repositories.visual_sources import load_visual_source
from nemu_graph.repositories.workspace import Workspace

CHARACTER_PATH = "visual-bible/character.md"
LOCATION_PATH = "knowledge/location.md"
STYLE_PATH = "visual-bible/style.md"
CONCEPT_PATH = "visual-bible/concepts/concept.md"


def _workspace(tmp_path: Path) -> Workspace:
    workspace = Workspace(tmp_path / "project")
    workspace.initialize(descriptor())
    return workspace


def _write(workspace: Workspace, relative: str, content: str | bytes) -> Path:
    path = workspace.root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def _character(
    version: int = 1, name: str = "Aoi", body: str = "\n# Aoi\n\nA quiet student."
) -> str:
    return f"""```json
{{"schema_version": 1, "record_type": "character", "id": "{CHARACTER_ID}", "version": {version}, "fields": {{"name": "{name}"}}}}
```
{body}
"""


def _location() -> str:
    return f"""```json
{{"schema_version": 1, "record_type": "location", "id": "{LOCATION_ID}", "version": 1, "fields": {{"name": "Bus stop"}}}}
```

# Bus stop

A shelter beside the road.
"""


def _style() -> str:
    return """```json
{"schema_version": 1, "record_type": "brief", "id": "90000000-0000-4000-8000-000000000001", "version": 1, "fields": {"kind": "style", "title": "Ink wash", "constraints": ["no gore"]}}
```

Loose ink, cold light.
"""


def _concept() -> str:
    return f"""```json
{{"schema_version": 1, "record_type": "brief", "id": "90000000-0000-4000-8000-000000000001", "version": 1, "fields": {{"kind": "concept", "subject": {{"kind": "character", "ref": {{"id": "{CHARACTER_ID}", "version": 1}}}}, "title": "Rain reunion", "constraints": []}}}}
```

Two people under one umbrella.
"""


def test_character_source_is_normalized_with_raw_byte_provenance(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    raw = _character().encode("utf-8")
    _write(workspace, CHARACTER_PATH, raw)

    normalized = load_visual_source(workspace, CHARACTER_PATH)

    assert isinstance(normalized.record, Character)
    assert normalized.record.id == CHARACTER_ID
    assert normalized.record.version == 1
    assert normalized.record.name == "Aoi"
    assert "A quiet student." in normalized.record.description
    assert normalized.source_record.source_id == CHARACTER_ID
    assert normalized.source_record.path == CHARACTER_PATH
    assert normalized.source_record.kind == "character"
    assert normalized.source_record.sha256 == hashlib.sha256(raw).hexdigest()
    assert normalized.record.source.kind == "authored"
    assert normalized.record.source.source_id == CHARACTER_ID
    assert normalized.record.source.anchor == "/"
    assert load_visual_source(workspace, CHARACTER_PATH) == normalized


def test_location_and_brief_kinds_are_supported(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    _write(workspace, LOCATION_PATH, _location())
    _write(workspace, STYLE_PATH, _style())
    _write(workspace, CONCEPT_PATH, _concept())

    location = load_visual_source(workspace, LOCATION_PATH).record
    style = load_visual_source(workspace, STYLE_PATH).record
    concept = load_visual_source(workspace, CONCEPT_PATH).record

    assert isinstance(location, Location)
    assert location.name == "Bus stop"
    assert isinstance(style, ConceptBrief) and style.kind == "style"
    assert style.subject is None
    assert isinstance(concept, ConceptBrief) and concept.kind == "concept"
    assert concept.subject is not None
    assert concept.subject.kind == "character"


def test_crlf_is_accepted_and_hashed_as_original_bytes(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    raw = _character().encode("utf-8")
    crlf = raw.replace(b"\n", b"\r\n")
    _write(workspace, CHARACTER_PATH, crlf)

    normalized = load_visual_source(workspace, CHARACTER_PATH)

    assert normalized.source_record.sha256 == hashlib.sha256(crlf).hexdigest()
    assert "A quiet student." in normalized.record.description
    assert "\r" not in normalized.record.description


def test_edited_file_appends_a_version_and_changes_the_digest(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    _write(workspace, CHARACTER_PATH, _character())
    first = load_visual_source(workspace, CHARACTER_PATH)

    _write(
        workspace,
        CHARACTER_PATH,
        _character(version=2, name="Aoi (wet)", body="\n# Aoi\n\nNew text."),
    )
    second = load_visual_source(workspace, CHARACTER_PATH)

    assert second.record.id == first.record.id
    assert second.record.version == 2
    assert second.source_record.sha256 != first.source_record.sha256
    assert second.record.description != first.record.description


@pytest.mark.parametrize(
    "content",
    [
        "not a source",
        '```json\n{"schema_version": 2, "record_type": "character", "id": '
        f'"{CHARACTER_ID}", "version": 1, "fields": {{"name": "A"}}}}\n```\nbody',
        '```json\n{"schema_version": 1, "record_type": "unknown", "id": '
        f'"{CHARACTER_ID}", "version": 1, "fields": {{}}}}\n```\nbody',
        '```json\n{"schema_version": 1, "record_type": "character", "id": '
        f'"{CHARACTER_ID}", "version": 0, "fields": {{"name": "A"}}}}\n```\nbody',
        '```json\n{"schema_version": 1, "record_type": "character", "id": '
        f'"{CHARACTER_ID}", "version": 1, "fields": {{"name": "A", "description": "x"}}}}\n```\nbody',
        '```json\n{"schema_version": 1, "record_type": "character", "id": '
        f'"{CHARACTER_ID}", "version": 1, "fields": {{"name": "A", "prompt": "x"}}}}\n```\nbody',
        '```json\n{"schema_version": 1, "record_type": "character", "id": '
        f'"{CHARACTER_ID}", "version": 1, "fields": {{"name": "A"}}}}\n',
    ],
)
def test_strict_metadata_is_enforced(tmp_path: Path, content: str) -> None:
    workspace = _workspace(tmp_path)
    _write(workspace, CHARACTER_PATH, content)

    with pytest.raises(InvalidDataError):
        load_visual_source(workspace, CHARACTER_PATH)


def test_missing_file_is_not_found(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)

    with pytest.raises(NotFoundError):
        load_visual_source(workspace, CHARACTER_PATH)


@pytest.mark.parametrize(
    "relative",
    [
        "../outside.md",
        "visual-bible/../outside.md",
        "/absolute.md",
        "docs/character.md",
        "krita/character.md",
        "visual-bible/character.txt",
        "visual-bible",
    ],
)
def test_unsafe_or_unsupported_paths_are_rejected(tmp_path: Path, relative: str) -> None:
    workspace = _workspace(tmp_path)

    with pytest.raises(InvalidDataError):
        load_visual_source(workspace, relative)


def test_symlinked_source_is_rejected_without_writing(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_text(_character(), encoding="utf-8")
    link = workspace.root / CHARACTER_PATH
    link.symlink_to(outside)

    with pytest.raises(InvalidDataError):
        load_visual_source(workspace, CHARACTER_PATH)

    assert outside.read_text(encoding="utf-8") == _character()


def test_non_utf8_source_is_rejected(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    path = _write(workspace, CHARACTER_PATH, b"\xff\xfe")

    with pytest.raises(InvalidDataError):
        load_visual_source(workspace, CHARACTER_PATH)
    assert path.read_bytes() == b"\xff\xfe"
