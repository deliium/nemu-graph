"""Explicit Markdown source normalization for artist-authored catalog files."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import cast
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from nemu_graph.domain.project_codec import decode_json_object
from nemu_graph.domain.values import SourceProvenance, WorkspacePath
from nemu_graph.domain.visual_bible import (
    Character,
    ConceptBrief,
    Location,
    RecordKind,
    SourceRecord,
)
from nemu_graph.errors import InvalidDataError, NotFoundError, StorageError
from nemu_graph.repositories.workspace import Workspace, owned_path

_LOGGER = logging.getLogger("nemu_graph.repositories.visual_sources")

type VisualRecord = Character | Location | ConceptBrief
_FENCE = "```json"
_CLOSE_FENCE = "```"
_ALLOWED_ROOTS = frozenset({"visual-bible", "knowledge"})
_RESERVED_FIELDS = frozenset({"id", "version", "source", "description", "schema_version"})


@dataclass(frozen=True, slots=True)
class NormalizedVisualSource:
    """A normalized catalog record and the exact source bytes it came from."""

    record: VisualRecord
    source_record: SourceRecord


def load_visual_source(workspace: Workspace, relative_path: str) -> NormalizedVisualSource:
    """Read one explicitly selected Markdown source without writing anything."""

    try:
        relative = TypeAdapter(WorkspacePath).validate_python(relative_path)
    except ValidationError:
        raise InvalidDataError("visual source path is invalid") from None

    pure = PurePosixPath(relative)
    if pure.suffix != ".md" or len(pure.parts) < 2 or pure.parts[0] not in _ALLOWED_ROOTS:
        raise InvalidDataError("visual source path is not an allowed Markdown file")

    path = owned_path(workspace.root, relative)
    try:
        path.stat()
    except FileNotFoundError:
        raise NotFoundError("visual source not found") from None
    except OSError:
        raise StorageError("visual source could not be read") from None
    if not path.is_file():
        raise InvalidDataError("visual source is not a regular file")
    try:
        raw = path.read_bytes()
    except OSError:
        raise StorageError("visual source could not be read") from None

    try:
        normalized = _parse(relative, raw)
    except (ValueError, ValidationError):
        _LOGGER.warning(
            "visual source invalid",
            extra={
                "event": "visual_source_invalid",
                "error_code": "invalid_data",
                "kind": "source",
            },
        )
        raise InvalidDataError("visual source is invalid") from None

    _LOGGER.debug(
        "visual source normalized",
        extra={
            "event": "visual_source_normalized",
            "kind": normalized.source_record.kind,
            "entity_id": str(normalized.source_record.source_id),
        },
    )
    return normalized


def _parse(relative: str, raw: bytes) -> NormalizedVisualSource:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("visual source is not UTF-8") from None

    lines = text.splitlines()
    if not lines or lines[0].strip() != _FENCE:
        raise ValueError("visual source is missing its JSON fence")
    try:
        closing = next(
            index for index in range(1, len(lines)) if lines[index].strip() == _CLOSE_FENCE
        )
    except StopIteration:
        raise ValueError("visual source is missing its closing fence") from None

    metadata = decode_json_object("\n".join(lines[1:closing]).encode("utf-8"))
    body = "\n".join(lines[closing + 1 :])

    if metadata.get("schema_version") != 1 or type(metadata.get("schema_version")) is not int:
        raise ValueError("visual source metadata version is unsupported")
    raw_record_type = metadata.get("record_type")
    if raw_record_type not in {"character", "location", "brief"}:
        raise ValueError("visual source record type is unsupported")
    record_type = cast(RecordKind, raw_record_type)
    entity_id = _uuid(metadata.get("id"))
    version = metadata.get("version")
    if type(version) is not int or version < 1:
        raise ValueError("visual source version is invalid")
    fields = metadata.get("fields")
    if not isinstance(fields, dict):
        raise ValueError("visual source fields are invalid")
    if any(key in _RESERVED_FIELDS for key in fields):
        raise ValueError("visual source fields are reserved")

    digest = hashlib.sha256(raw).hexdigest()
    source = SourceProvenance(
        kind="authored",
        source_id=entity_id,
        source_sha256=digest,
        anchor="/",
    )
    data: dict[str, object] = dict(fields)
    data.update(
        {
            "id": str(entity_id),
            "version": version,
            "source": source.model_dump(),
            "description": body,
        }
    )

    record: VisualRecord
    if record_type == "character":
        record = Character.model_validate(data)
    elif record_type == "location":
        record = Location.model_validate(data)
    else:
        record = ConceptBrief.model_validate(data)

    return NormalizedVisualSource(
        record=record,
        source_record=SourceRecord(
            source_id=entity_id,
            sha256=digest,
            path=relative,
            kind=record_type,
        ),
    )


def _uuid(value: object) -> UUID:
    if not isinstance(value, str):
        raise ValueError("visual source id is invalid")
    try:
        return UUID(value)
    except ValueError:
        raise ValueError("visual source id is invalid") from None
