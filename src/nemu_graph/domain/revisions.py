"""Project identity, artifact references, and revision manifests."""

from __future__ import annotations

import re
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

ArtifactKind = Literal["render", "layered", "export"]

_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _is_sha256(value: str) -> bool:
    return bool(_SHA256_PATTERN.fullmatch(value))


class ProjectDescriptor(_StrictModel):
    """Workspace display identity owned by ``project.json``."""

    schema_version: Literal[1]
    project_id: UUID
    title: str

    @field_validator("schema_version", mode="before")
    @classmethod
    def _version_is_exact_integer(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("schema_version: unsupported")
        return value

    @field_validator("title")
    @classmethod
    def _title_is_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("title: blank")
        return value


class ArtifactRef(_StrictModel):
    """A generated asset reference stored inside a revision manifest."""

    artifact_id: UUID
    kind: ArtifactKind
    path: str
    sha256: str

    @field_validator("path")
    @classmethod
    def _path_is_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("path: blank")
        return value

    @field_validator("sha256")
    @classmethod
    def _sha256_is_lowercase_hex(cls, value: str) -> str:
        if not _is_sha256(value):
            raise ValueError("sha256: invalid")
        return value


class RevisionManifest(_StrictModel):
    """Per-revision sidecar binding a creative snapshot to generated assets."""

    schema_version: Literal[1]
    project_id: UUID
    revision_id: UUID
    parent_revision_id: UUID | None
    storyboard_sha256: str
    artifacts: list[ArtifactRef]

    @field_validator("schema_version", mode="before")
    @classmethod
    def _version_is_exact_integer(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("schema_version: unsupported")
        return value

    @field_validator("storyboard_sha256")
    @classmethod
    def _storyboard_sha256_is_lowercase_hex(cls, value: str) -> str:
        if not _is_sha256(value):
            raise ValueError("storyboard_sha256: invalid")
        return value

    @model_validator(mode="after")
    def _manifest_is_consistent(self) -> RevisionManifest:
        if self.parent_revision_id == self.revision_id:
            raise ValueError("parent_revision_id: self_parent")
        artifact_ids: set[UUID] = set()
        paths: set[str] = set()
        for artifact in self.artifacts:
            if artifact.artifact_id in artifact_ids:
                raise ValueError("artifacts: duplicate_id")
            if artifact.path in paths:
                raise ValueError("artifacts: duplicate_path")
            artifact_ids.add(artifact.artifact_id)
            paths.add(artifact.path)
        return self
