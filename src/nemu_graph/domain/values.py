"""Shared IO-free value types for the v2 creative and sidecar schemas."""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class DomainModel(BaseModel):
    """Strict base for domain values.

    Extra keys are rejected, floats must be finite, and only the model's own
    declared fields survive a round trip. Numeric creative fields opt into
    strict integer validation explicitly.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class FrozenDomainModel(DomainModel):
    """Immutable DTO base for separately versioned contracts."""

    model_config = ConfigDict(frozen=True)


def _is_sha256(value: str) -> bool:
    return bool(_SHA256_PATTERN.fullmatch(value))


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("text: blank")
    return value


def _sha256(value: str) -> str:
    if not _is_sha256(value):
        raise ValueError("sha256: invalid")
    return value


def _json_pointer(value: str) -> str:
    if value == "/":
        return value
    if not value.startswith("/"):
        raise ValueError("anchor: invalid")
    for index, character in enumerate(value):
        if character == "~" and (index + 1 >= len(value) or value[index + 1] not in "01"):
            raise ValueError("anchor: invalid")
    return value


def _workspace_path(value: str) -> str:
    if not value or "\\" in value or ":" in value:
        raise ValueError("path: invalid")
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise ValueError("path: control")
    pure = PurePosixPath(value)
    if pure.is_absolute() or not pure.parts:
        raise ValueError("path: absolute")
    if any(part in {"", ".", ".."} for part in pure.parts):
        raise ValueError("path: traversal")
    if pure.as_posix() != value:
        raise ValueError("path: non_canonical")
    return value


NonBlankText = Annotated[str, AfterValidator(_nonblank)]
Sha256 = Annotated[str, AfterValidator(_sha256)]
JsonPointer = Annotated[str, AfterValidator(_json_pointer)]
WorkspacePath = Annotated[str, AfterValidator(_workspace_path)]

StrictInt = Annotated[int, Field(strict=True)]
PositiveInt = Annotated[int, Field(strict=True, ge=1)]
NonNegativeInt = Annotated[int, Field(strict=True, ge=0)]

RevisionOrigin = Literal["generated", "artist"]


class VersionRef(DomainModel):
    """An exact logical entity version; never substituted with the latest."""

    id: UUID
    version: PositiveInt


class SourceProvenance(DomainModel):
    """Where a creative or catalog value came from, without inventing metadata."""

    kind: Literal["authored", "legacy_v1", "concept_planned", "concept_generated"]
    source_id: UUID | None = None
    source_sha256: Sha256 | None = None
    anchor: JsonPointer | None = None

    @property
    def is_concept(self) -> bool:
        return self.kind in {"concept_planned", "concept_generated"}

    @model_validator(mode="after")
    def _provenance_is_consistent(self) -> SourceProvenance:
        if self.kind == "authored":
            if (self.source_id is None) != (self.source_sha256 is None):
                raise ValueError("source: pairing")
            if self.anchor is not None and self.source_id is None:
                raise ValueError("source: anchor_without_source")
            return self
        if self.is_concept:
            if self.source_sha256 is None or self.source_id is not None or self.anchor is not None:
                raise ValueError("source: concept_digest_only")
            return self
        if self.source_id is not None:
            raise ValueError("source: legacy_id")
        if self.source_sha256 is None:
            raise ValueError("source: legacy_digest")
        if self.anchor is None:
            raise ValueError("source: legacy_anchor")
        return self


def _creative_source(value: SourceProvenance) -> SourceProvenance:
    if value.is_concept:
        raise ValueError("source: concept_forbidden")
    return value


CreativeProvenance = Annotated[SourceProvenance, AfterValidator(_creative_source)]
