"""Effect contracts for durable, replay-safe workflow producers.

A committed effect row is both the stub artifact and its receipt. Business
payloads stay in ``.nemu/workflow-effects.sqlite3`` and are referenced from
checkpoint state by stable artifact ID plus pinned revision ID.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from nemu_graph.domain.revision_bundle import ProjectRevision
from nemu_graph.domain.revisions import ProjectDescriptor
from nemu_graph.errors import InvalidDataError
from nemu_graph.services.workflow_runs import (
    STAGE_CONTRACT_VERSION,
    ArtifactPointer,
    Stage,
    StartWorkflow,
    canonical_uuid,
)

EFFECT_SCHEMA_VERSION = 1
MAX_EFFECT_PAYLOAD_BYTES = 64 * 1024
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def canonical_json_bytes(payload: Mapping[str, object]) -> bytes:
    """Encode one canonical, newline-terminated JSON object."""

    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return (text + "\n").encode("utf-8")


def decode_payload(data: bytes) -> dict[str, object]:
    try:
        decoded = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise InvalidDataError("effect payload is invalid") from None
    if not isinstance(decoded, dict):
        raise InvalidDataError("effect payload is invalid")
    return decoded


@dataclass(frozen=True, slots=True)
class UpstreamRef:
    artifact_id: str
    revision_id: str
    payload_sha256: str


@dataclass(frozen=True, slots=True)
class EffectReceipt:
    """One committed local effect and the bytes it produced."""

    effect_key: str
    artifact_id: UUID
    run_id: UUID
    revision_id: UUID
    stage: Stage
    payload_sha256: str
    payload: bytes

    def __post_init__(self) -> None:
        if not _SHA256.fullmatch(self.effect_key):
            raise InvalidDataError("effect key is invalid")
        if not _SHA256.fullmatch(self.payload_sha256):
            raise InvalidDataError("effect digest is invalid")
        if hashlib.sha256(self.payload).hexdigest() != self.payload_sha256:
            raise InvalidDataError("effect digest does not match payload")
        if len(self.payload) > MAX_EFFECT_PAYLOAD_BYTES:
            raise InvalidDataError("effect payload is too large")

    def pointer(self) -> ArtifactPointer:
        return ArtifactPointer(artifact_id=self.artifact_id, revision_id=self.revision_id)

    def decoded(self) -> dict[str, object]:
        return decode_payload(self.payload)


def identity_payload(
    request: StartWorkflow,
    stage: Stage,
    *,
    storyboard_sha256: str,
    upstream: Sequence[UpstreamRef],
) -> dict[str, object]:
    return {
        "schema_version": EFFECT_SCHEMA_VERSION,
        "stage_contract_version": STAGE_CONTRACT_VERSION,
        "run_id": str(request.run_id),
        "project_id": str(request.project_id),
        "chapter_id": str(request.chapter_id),
        "revision_id": str(request.revision_id),
        "mode": request.mode,
        "develop_concept": request.develop_concept,
        "require_concept_approval": request.require_concept_approval,
        "stage": stage,
        "storyboard_sha256": storyboard_sha256,
        "upstream": [
            {
                "artifact_id": ref.artifact_id,
                "revision_id": ref.revision_id,
                "payload_sha256": ref.payload_sha256,
            }
            for ref in upstream
        ],
    }


def compute_effect_key(
    request: StartWorkflow,
    stage: Stage,
    *,
    storyboard_sha256: str,
    upstream: Sequence[UpstreamRef],
) -> str:
    """Derive the stable logical identity for one effect."""

    if not _SHA256.fullmatch(storyboard_sha256):
        raise InvalidDataError("storyboard digest is invalid")
    encoded = canonical_json_bytes(
        identity_payload(
            request,
            stage,
            storyboard_sha256=storyboard_sha256,
            upstream=upstream,
        )
    )
    return hashlib.sha256(encoded).hexdigest()


def derive_artifact_id(effect_key: str) -> UUID:
    return uuid5(NAMESPACE_URL, "urn:nemu-graph:workflow-effect:" + effect_key)


class WorkflowRunStore(Protocol):
    def get(self, run_id: UUID) -> StartWorkflow | None: ...

    def register(self, request: StartWorkflow) -> None: ...


class WorkflowEffectStore(Protocol):
    def get_by_key(self, effect_key: str) -> EffectReceipt | None: ...

    def get_by_artifact(
        self,
        run_id: UUID,
        revision_id: UUID,
        artifact_id: UUID,
    ) -> EffectReceipt: ...

    def put(self, receipt: EffectReceipt) -> EffectReceipt: ...

    def has_receipts(self, run_id: UUID) -> bool: ...


class WorkflowProjectReader(Protocol):
    """The narrow published-revision read path used by graph nodes."""

    def descriptor(self) -> ProjectDescriptor: ...

    def load_project_revision(self, revision_id: UUID) -> ProjectRevision: ...


class WorkflowSessionPort(Protocol):
    """The runtime session surface consumed by the workflow service."""

    run_store: WorkflowRunStore
    effect_store: WorkflowEffectStore
    checkpointer: object


__all__ = [
    "EFFECT_SCHEMA_VERSION",
    "EffectReceipt",
    "MAX_EFFECT_PAYLOAD_BYTES",
    "Stage",
    "StartWorkflow",
    "UpstreamRef",
    "canonical_uuid",
    "WorkflowEffectStore",
    "WorkflowProjectReader",
    "WorkflowRunStore",
    "WorkflowSessionPort",
    "canonical_json_bytes",
    "compute_effect_key",
    "decode_payload",
    "derive_artifact_id",
    "identity_payload",
]
