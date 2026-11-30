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
from decimal import Decimal
from typing import Literal, Protocol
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
GENERATION_LEDGER_STORAGE_VERSION = 2
GENERATION_STAGE_STORAGE_VERSION = 3
GENERATION_METRICS_STORAGE_VERSION = 4
STORAGE_SCHEMA_VERSION = GENERATION_METRICS_STORAGE_VERSION
MAX_EFFECT_PAYLOAD_BYTES = 64 * 1024
STRUCTURED_EFFECT_BINDING_VERSION = 3
STRUCTURED_STAGES: frozenset[Stage] = frozenset({"script_parse", "narrative_plan", "continuity"})
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

GenerationMode = Literal["offline", "structured"]
SourceKind = Literal["revision", "script"]
AttemptVariant = Literal["primary", "repair"]
RetryReason = Literal["repair", "throttle"]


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
    binding: GenerationBinding | None = None,
) -> str:
    """Derive the stable logical identity for one effect."""

    if not _SHA256.fullmatch(storyboard_sha256):
        raise InvalidDataError("storyboard digest is invalid")
    identity = identity_payload(
        request,
        stage,
        storyboard_sha256=storyboard_sha256,
        upstream=upstream,
    )
    if (
        stage in STRUCTURED_STAGES
        and binding is not None
        and binding.generation_mode == "structured"
        and binding.schema_version == STRUCTURED_EFFECT_BINDING_VERSION
    ):
        if binding.run_id != request.run_id or request.generation_mode != "structured":
            raise InvalidDataError("structured effect binding does not match the run")
        identity["structured_generation"] = {
            "version": 1,
            "source_kind": binding.source_kind,
            "source_sha256": binding.source_sha256,
            "policy_fingerprint": binding.policy_fingerprint,
        }
    return hashlib.sha256(canonical_json_bytes(identity)).hexdigest()


def derive_artifact_id(effect_key: str) -> UUID:
    return uuid5(NAMESPACE_URL, "urn:nemu-graph:workflow-effect:" + effect_key)


@dataclass(frozen=True, slots=True)
class GenerationBinding:
    """Immutable per-run structured-generation selection and source identity."""

    run_id: UUID
    generation_mode: GenerationMode
    source_kind: SourceKind
    source_sha256: str
    policy_fingerprint: str
    policy_json: str = ""
    schema_version: int = 2

    def __post_init__(self) -> None:
        canonical_uuid(self.run_id)
        if self.generation_mode not in ("offline", "structured"):
            raise InvalidDataError("generation mode is invalid")
        if self.source_kind not in ("revision", "script"):
            raise InvalidDataError("generation source kind is invalid")
        if not _SHA256.fullmatch(self.source_sha256):
            raise InvalidDataError("generation source digest is invalid")
        if not _SHA256.fullmatch(self.policy_fingerprint):
            raise InvalidDataError("generation policy fingerprint is invalid")
        if self.policy_json:
            try:
                decoded = json.loads(self.policy_json)
            except ValueError:
                raise InvalidDataError("generation policy payload is invalid") from None
            if not isinstance(decoded, dict):
                raise InvalidDataError("generation policy payload is invalid")
        if self.schema_version not in (2, STRUCTURED_EFFECT_BINDING_VERSION):
            raise InvalidDataError("generation binding version is unsupported")


@dataclass(frozen=True, slots=True)
class AttemptRecord:
    """One durable, ordered provider attempt (never a blind retry)."""

    effect_key: str
    attempt_number: int
    run_id: UUID
    stage: Stage
    variant: AttemptVariant
    request_sha256: str
    reserved_input_tokens: int
    reserved_output_tokens: int
    started_at: str
    outcome: str = "intent"
    retry_reason: RetryReason | None = None
    deadline_at: str | None = None
    not_before: str | None = None
    latency_ms: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    estimated_cost_usd: Decimal | None = None
    finished_at: str | None = None
    error_code: str | None = None
    input_token_ceiling: int | None = None

    def __post_init__(self) -> None:
        if not _SHA256.fullmatch(self.effect_key):
            raise InvalidDataError("attempt effect key is invalid")
        if not _SHA256.fullmatch(self.request_sha256):
            raise InvalidDataError("attempt request digest is invalid")
        if self.attempt_number < 1 or self.attempt_number > 8:
            raise InvalidDataError("attempt number is invalid")
        if self.variant not in ("primary", "repair"):
            raise InvalidDataError("attempt variant is invalid")
        if self.retry_reason not in (None, "repair", "throttle"):
            raise InvalidDataError("attempt retry reason is invalid")
        if self.reserved_input_tokens < 0 or self.reserved_output_tokens < 0:
            raise InvalidDataError("attempt reservation is invalid")
        for name in ("latency_ms", "input_tokens", "output_tokens", "total_tokens"):
            value = getattr(self, name)
            if value is not None and (type(value) is not int or value < 0):
                raise InvalidDataError("attempt metric is invalid")
        if self.estimated_cost_usd is not None and not self.estimated_cost_usd.is_finite():
            raise InvalidDataError("attempt cost is invalid")


@dataclass(frozen=True, slots=True)
class GenerationCache:
    """Immutable cross-run typed output addressed by a canonical identity."""

    cache_key: str
    schema_version: int
    contract_version: int
    output_sha256: str
    payload: bytes

    def __post_init__(self) -> None:
        for value in (self.cache_key, self.output_sha256):
            if not _SHA256.fullmatch(value):
                raise InvalidDataError("generation cache identity is invalid")
        if hashlib.sha256(self.payload).hexdigest() != self.output_sha256:
            raise InvalidDataError("generation cache digest does not match payload")
        if len(self.payload) > MAX_EFFECT_PAYLOAD_BYTES:
            raise InvalidDataError("generation cache payload is too large")
        if self.schema_version < 1 or self.contract_version < 1:
            raise InvalidDataError("generation cache version is invalid")

    def decoded(self) -> dict[str, object]:
        return decode_payload(self.payload)


@dataclass(frozen=True, slots=True)
class GenerationResult:
    """A run-scoped association between an effect key and typed output."""

    effect_key: str
    run_id: UUID
    stage: Stage
    cache_key: str
    output_sha256: str
    artifact_id: UUID | None = None
    revision_id: UUID | None = None
    cache_lookup_ms: int | None = None
    elapsed_ms: int | None = None

    def __post_init__(self) -> None:
        for value in (self.effect_key, self.cache_key, self.output_sha256):
            if not _SHA256.fullmatch(value):
                raise InvalidDataError("generation result identity is invalid")
        canonical_uuid(self.run_id)
        for metric in (self.cache_lookup_ms, self.elapsed_ms):
            if metric is not None and (type(metric) is not int or metric < 0):
                raise InvalidDataError("generation result metric is invalid")


@dataclass(frozen=True, slots=True)
class GenerationProgress:
    """Safe, bounded progress facts used to fail closed after data loss."""

    run_id: UUID
    stage: str
    attempts: int = 0
    results: int = 0
    receipts: int = 0
    started_before_dispatch: bool = False

    @property
    def started(self) -> bool:
        return self.started_before_dispatch or any((self.attempts, self.results, self.receipts))


@dataclass(frozen=True, slots=True)
class GenerationStageStart:
    effect_key: str
    run_id: UUID
    stage: Stage
    started_at: str
    deadline_at: str

    def __post_init__(self) -> None:
        if not _SHA256.fullmatch(self.effect_key) or self.stage not in STRUCTURED_STAGES:
            raise InvalidDataError("generation stage identity is invalid")
        canonical_uuid(self.run_id)


class WorkflowRunStore(Protocol):
    def get(self, run_id: UUID) -> StartWorkflow | None: ...

    def register(
        self, request: StartWorkflow, *, binding: GenerationBinding | None = None
    ) -> None: ...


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


class GenerationStore(Protocol):
    """Durable structured-generation ledger and typed cache."""

    def get_binding(self, run_id: UUID) -> GenerationBinding | None: ...

    def bind(self, binding: GenerationBinding) -> GenerationBinding: ...

    def get_stage_start(self, effect_key: str) -> GenerationStageStart | None: ...

    def start_stage(self, record: GenerationStageStart) -> None: ...

    def get_cache(self, cache_key: str) -> GenerationCache | None: ...

    def put_cache(self, record: GenerationCache) -> GenerationCache: ...

    def get_result(self, effect_key: str) -> GenerationResult | None: ...

    def put_result(self, result: GenerationResult) -> GenerationResult: ...

    def get_attempt(self, effect_key: str, attempt_number: int) -> AttemptRecord | None: ...

    def open_attempt(self, effect_key: str) -> AttemptRecord | None: ...

    def attempts(self, effect_key: str) -> tuple[AttemptRecord, ...]: ...

    def attempts_for_run(self, run_id: UUID) -> tuple[AttemptRecord, ...]: ...

    def results_for_run(self, run_id: UUID) -> tuple[GenerationResult, ...]: ...

    def reserve_attempt(
        self,
        record: AttemptRecord,
        *,
        request_limit: int | None = None,
        token_limit: int | None = None,
        window_start: str | None = None,
        window_seconds: float = 60.0,
        now: float | None = None,
    ) -> AttemptRecord: ...

    def finish_attempt(self, record: AttemptRecord) -> AttemptRecord: ...

    def commit_generation(
        self, attempt: AttemptRecord, cache: GenerationCache, result: GenerationResult
    ) -> None: ...

    def recent_attempts(self, since: str) -> tuple[AttemptRecord, ...]: ...

    def has_generation_progress(self, run_id: UUID) -> bool: ...

    def progress(self, run_id: UUID) -> tuple[GenerationProgress, ...]: ...


class WorkflowSessionPort(Protocol):
    """The runtime session surface consumed by the workflow service."""

    run_store: WorkflowRunStore
    effect_store: WorkflowEffectStore
    generation_store: GenerationStore
    checkpointer: object


__all__ = [
    "AttemptRecord",
    "AttemptVariant",
    "EFFECT_SCHEMA_VERSION",
    "EffectReceipt",
    "GenerationBinding",
    "GenerationCache",
    "GenerationMode",
    "GenerationProgress",
    "GenerationResult",
    "GenerationStore",
    "MAX_EFFECT_PAYLOAD_BYTES",
    "RetryReason",
    "STORAGE_SCHEMA_VERSION",
    "SourceKind",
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
