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
from typing import Literal, Protocol, cast
from uuid import NAMESPACE_URL, UUID, uuid5

from nemu_graph.domain.concepts import (
    CandidatePackageV1,
    ConceptDecisionRecordV1,
    ConceptDecisionResultV1,
    ConceptPlanningSeedV1,
    ConceptRegistrationV1,
    ConceptRoundInputV1,
    PlannedBriefV1,
    VisualProjectionV1,
    concept_digest,
    encode_concept,
)
from nemu_graph.domain.continuity import (
    CONTINUITY_SCHEMA_VERSION,
    MAX_CONTINUITY_ARTIFACT_BYTES,
    ContinuityArtifactV1,
    continuity_artifact_digest,
)
from nemu_graph.domain.panel_direction import (
    MAX_PAGE_DIRECTION_BYTES,
    PANEL_DIRECTION_SCHEMA_VERSION,
    DirectionPageSeedV1,
    PageDirectionV1,
    PageRefV1,
    PanelDirectionManifestV1,
    direction_seed_digest,
    encode_direction_seed,
    encode_page_direction,
    manifest_digest,
    page_direction_digest,
)
from nemu_graph.domain.revision_bundle import ProjectRevision
from nemu_graph.domain.revisions import ProjectDescriptor
from nemu_graph.domain.story_plan import (
    STORY_PLAN_SCHEMA_VERSION,
    StoryPlan,
    StoryPlanOptions,
)
from nemu_graph.domain.visual_bible import ApprovalDecision
from nemu_graph.errors import InvalidDataError
from nemu_graph.services.ports import ConceptMediaCache
from nemu_graph.services.workflow_runs import (
    STAGE_CONTRACT_VERSION,
    ArtifactPointer,
    ConceptRunInputsV1,
    ContinuityRunInputs,
    DirectionRunInputsV1,
    DirectionSeedRefV1,
    Stage,
    StartWorkflow,
    canonical_uuid,
)

EFFECT_SCHEMA_VERSION = 1
GENERATION_LEDGER_STORAGE_VERSION = 2
GENERATION_STAGE_STORAGE_VERSION = 3
GENERATION_METRICS_STORAGE_VERSION = 4
GENERATION_STORY_PLAN_STORAGE_VERSION = 5
GENERATION_CONTINUITY_STORAGE_VERSION = 6
GENERATION_CONCEPT_STORAGE_VERSION = 7
GENERATION_DIRECTION_STORAGE_VERSION = 8
STORAGE_SCHEMA_VERSION = GENERATION_DIRECTION_STORAGE_VERSION
MAX_EFFECT_PAYLOAD_BYTES = 64 * 1024
MAX_STORY_PLAN_ARTIFACT_BYTES = 512 * 1024
STRUCTURED_EFFECT_BINDING_VERSION = 3
STORY_PLAN_EFFECT_BINDING_VERSION = 4
CONCEPT_EFFECT_BINDING_VERSION = 5
DIRECTION_EFFECT_BINDING_VERSION = 6
STRUCTURED_STAGES: frozenset[Stage] = frozenset({"script_parse", "narrative_plan", "continuity"})
STORY_PLAN_STAGES: frozenset[Stage] = frozenset({"script_parse", "narrative_plan"})
STORY_PLAN_RECIPE_REVISION = 1
CONTINUITY_RECIPE_REVISION = 1
DIRECTION_RECIPE_REVISION = 1
STORY_PLAN_EFFECT_NAMESPACE = "nemu-graph/story-plan-effect/v1"
STORY_PLAN_CACHE_NAMESPACE = "nemu-graph/story-plan-unit/v1"
CONCEPT_CACHE_NAMESPACE = "nemu-graph/concept-brief/v1"
DIRECTION_CACHE_NAMESPACE = "nemu-graph/panel-direction/v1"
DIRECTION_EFFECT_NAMESPACE = "nemu-graph/panel-direction-effect/v1"
MAX_UNIT_COORDINATES = 512
MAX_UNIT_FINDINGS = 32
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

GenerationMode = Literal[
    "offline",
    "structured",
    "story-plan",
    "visual-continuity",
    "visual-development",
    "panel-direction",
]
SourceKind = Literal["revision", "script", "markdown", "concept_input", "direction_input"]
UnitKind = Literal["segmentation", "scene", "concept_brief", "direction_page"]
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
    if (
        stage in STORY_PLAN_STAGES
        and binding is not None
        and binding.generation_mode == "story-plan"
        and binding.schema_version == STORY_PLAN_EFFECT_BINDING_VERSION
    ):
        if binding.run_id != request.run_id or request.generation_mode != "story-plan":
            raise InvalidDataError("story plan effect binding does not match the run")
        identity["story_plan_generation"] = {
            "version": 1,
            "source_kind": binding.source_kind,
            "source_sha256": binding.source_sha256,
            "policy_fingerprint": binding.policy_fingerprint,
            "options_digest": binding.options_digest(),
            "recipe_revision": binding.recipe_revision,
        }
    if request.generation_mode == "visual-continuity" and stage == "continuity":
        if request.continuity is None:
            raise InvalidDataError("continuity inputs are missing")
        inputs = request.continuity
        if inputs.storyboard_sha256 != storyboard_sha256:
            raise InvalidDataError("continuity storyboard digest does not match")
        identity["visual_continuity"] = {
            "version": 1,
            "story_plan_id": inputs.story_plan_id,
            "input_sha256": inputs.input_sha256,
            "catalog_sha256": inputs.catalog_sha256,
            "recipe_version": inputs.recipe_version,
        }
    if request.generation_mode == "panel-direction" and stage == "direction":
        direction_inputs = request.direction
        if direction_inputs is None:
            raise InvalidDataError("panel direction inputs are missing")
        identity["panel_direction"] = {
            "version": 1,
            "recipe_version": direction_inputs.recipe_version,
            "story_plan_id": direction_inputs.story_plan_id,
            "continuity_id": direction_inputs.continuity_id,
            "visual_revision_id": str(direction_inputs.visual_revision_id),
            "seeds": [
                {"page": item.page_number, "sha256": item.seed_sha256}
                for item in direction_inputs.seed_digests
            ],
            "parent_direction_id": direction_inputs.parent_direction_id,
            "redirected_page_number": direction_inputs.redirected_page_number,
            "redirect_input_digest": direction_inputs.redirect_input_digest,
        }
        if direction_inputs.continuity_run_id is not None:
            panel_identity = cast(dict[str, object], identity["panel_direction"])
            panel_identity["pinned_inputs"] = {
                "continuity_run_id": str(direction_inputs.continuity_run_id),
                "script_sha256": direction_inputs.script_sha256,
                "continuity_input_sha256": direction_inputs.continuity_input_sha256,
            }
    return hashlib.sha256(canonical_json_bytes(identity)).hexdigest()


def compute_direction_unit_effect_key(
    request: StartWorkflow,
    binding: GenerationBinding,
    unit: GenerationUnit,
) -> str:
    """Derive a run-specific identity for one paid page-direction unit."""

    inputs = request.direction
    if (
        request.generation_mode != "panel-direction"
        or inputs is None
        or binding.run_id != request.run_id
        or binding.generation_mode != "panel-direction"
        or unit.kind != "direction_page"
    ):
        raise InvalidDataError("direction unit binding does not match the run")
    selector = next(
        (item for item in inputs.seed_digests if item.page_number == unit.slot),
        None,
    )
    if selector is None or selector.seed_sha256 != unit.source_digest:
        raise InvalidDataError("direction unit seed does not match the run")
    identity = {
        "namespace": DIRECTION_EFFECT_NAMESPACE,
        "version": 1,
        "run_id": str(request.run_id),
        "project_id": str(request.project_id),
        "chapter_id": str(request.chapter_id),
        "revision_id": str(request.revision_id),
        "stage": "direction",
        "page": unit.slot,
        "seed_sha256": unit.source_digest,
        "input_digest": unit.input_digest,
        "spec_digest": unit.spec_digest,
        "input_digests": list(unit.input_digests),
        "policy": binding.policy_fingerprint,
        "redirected_page_number": inputs.redirected_page_number,
        "parent_direction_id": inputs.parent_direction_id,
        "redirect_input_digest": inputs.redirect_input_digest,
    }
    return hashlib.sha256(canonical_json_bytes(identity)).hexdigest()


def compute_story_plan_unit_effect_key(
    request: StartWorkflow,
    stage: Stage,
    binding: GenerationBinding,
    unit: GenerationUnit,
) -> str:
    """Derive a run-specific identity for one paid planning unit."""

    if stage not in STORY_PLAN_STAGES:
        raise InvalidDataError("story plan unit stage is unsupported")
    if binding.run_id != request.run_id or request.generation_mode != "story-plan":
        raise InvalidDataError("story plan unit binding does not match the run")
    identity = {
        "namespace": STORY_PLAN_EFFECT_NAMESPACE,
        "version": 1,
        "run_id": str(request.run_id),
        "project_id": str(request.project_id),
        "chapter_id": str(request.chapter_id),
        "revision_id": str(request.revision_id),
        "stage": stage,
        "kind": unit.kind,
        "ordinal": unit.ordinal,
        "slot": unit.slot,
        "source_sha256": binding.source_sha256,
        "binding_fingerprint": binding.policy_fingerprint,
        "options_digest": binding.options_digest(),
        "recipe_revision": binding.recipe_revision,
        "unit_source_digest": unit.source_digest,
        "input_digest": unit.input_digest,
        "spec_digest": unit.spec_digest,
        "input_digests": list(unit.input_digests),
    }
    return hashlib.sha256(canonical_json_bytes(identity)).hexdigest()


def compute_concept_unit_effect_key(
    request: StartWorkflow,
    binding: GenerationBinding,
    *,
    slot: int,
    input_digest: str,
    spec_digest: str,
    input_digests: tuple[str, ...],
) -> str:
    selectors = request.concept
    if (
        selectors is None
        or binding.run_id != request.run_id
        or binding.generation_mode != "visual-development"
        or binding.source_sha256 != selectors.input_sha256
        or type(slot) is not int
        or not 1 <= slot <= 3
    ):
        raise InvalidDataError("concept unit binding does not match the run")
    identity = {
        "namespace": "nemu-graph/concept-unit-effect/v1",
        "run_id": str(request.run_id),
        "project_id": str(request.project_id),
        "chapter_id": str(request.chapter_id),
        "revision_id": str(request.revision_id),
        "selectors": selectors.model_dump(mode="json"),
        "slot": slot,
        "policy": binding.policy_fingerprint,
        "input_digest": input_digest,
        "spec_digest": spec_digest,
        "upstream_digests": input_digests,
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
    story_options_json: str = ""
    recipe_revision: int = 0

    def __post_init__(self) -> None:
        canonical_uuid(self.run_id)
        if self.generation_mode not in (
            "offline",
            "structured",
            "story-plan",
            "visual-development",
            "panel-direction",
        ):
            raise InvalidDataError("generation mode is invalid")
        if self.source_kind not in (
            "revision",
            "script",
            "markdown",
            "concept_input",
            "direction_input",
        ):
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
        if self.schema_version not in (
            2,
            STRUCTURED_EFFECT_BINDING_VERSION,
            STORY_PLAN_EFFECT_BINDING_VERSION,
            CONCEPT_EFFECT_BINDING_VERSION,
            DIRECTION_EFFECT_BINDING_VERSION,
        ):
            raise InvalidDataError("generation binding version is unsupported")
        if self.generation_mode == "story-plan":
            if self.schema_version != STORY_PLAN_EFFECT_BINDING_VERSION:
                raise InvalidDataError("story plan binding version is unsupported")
            if self.source_kind != "markdown":
                raise InvalidDataError("story plan source kind is invalid")
            if not self.story_options_json:
                raise InvalidDataError("story plan options are missing")
            try:
                payload = json.loads(self.story_options_json)
                StoryPlanOptions.model_validate(payload)
            except (ValueError, TypeError):
                raise InvalidDataError("story plan options are invalid") from None
        elif self.schema_version == STORY_PLAN_EFFECT_BINDING_VERSION:
            raise InvalidDataError("story plan binding requires the story-plan mode")
        if self.generation_mode == "visual-development":
            if (
                self.schema_version != CONCEPT_EFFECT_BINDING_VERSION
                or self.source_kind != "concept_input"
                or type(self.recipe_revision) is not int
                or self.recipe_revision != 1
                or not self.policy_json
                or self.story_options_json
            ):
                raise InvalidDataError("concept generation binding is invalid")
        elif (
            self.schema_version == CONCEPT_EFFECT_BINDING_VERSION
            or self.source_kind == "concept_input"
        ):
            raise InvalidDataError("concept generation binding requires visual development")
        if self.generation_mode == "panel-direction":
            if (
                self.schema_version != DIRECTION_EFFECT_BINDING_VERSION
                or self.source_kind != "direction_input"
                or type(self.recipe_revision) is not int
                or self.recipe_revision != DIRECTION_RECIPE_REVISION
                or not self.policy_json
                or self.story_options_json
            ):
                raise InvalidDataError("direction generation binding is invalid")
        elif (
            self.schema_version == DIRECTION_EFFECT_BINDING_VERSION
            or self.source_kind == "direction_input"
        ):
            raise InvalidDataError("direction generation binding requires panel direction")

    def options_digest(self) -> str:
        if not self.story_options_json:
            return hashlib.sha256(b"nemu-graph/no-story-options/v1").hexdigest()
        return hashlib.sha256(canonical_json_bytes(json.loads(self.story_options_json))).hexdigest()

    def story_options(self) -> StoryPlanOptions | None:
        if not self.story_options_json:
            return None
        try:
            return StoryPlanOptions.model_validate(json.loads(self.story_options_json))
        except (ValueError, TypeError):
            raise InvalidDataError("story plan options are invalid") from None


@dataclass(frozen=True, slots=True)
class GenerationUnit:
    """One scene-sized planning unit inside a graph stage."""

    kind: UnitKind
    ordinal: int
    slot: int
    input_digest: str
    source_digest: str
    spec_digest: str
    effect_key: str
    input_digests: tuple[str, ...] = ()
    coordinates: tuple[tuple[int, int, int], ...] = ()

    def __post_init__(self) -> None:
        if self.kind not in ("segmentation", "scene", "concept_brief", "direction_page"):
            raise InvalidDataError("story plan unit kind is invalid")
        if self.ordinal < 1 or self.slot < 1:
            raise InvalidDataError("story plan unit ordinal is invalid")
        if self.kind == "concept_brief" and (
            type(self.slot) is not int
            or type(self.ordinal) is not int
            or not 1 <= self.slot <= 3
            or self.ordinal != self.slot
            or self.coordinates
        ):
            raise InvalidDataError("concept unit identity is invalid")
        if self.kind == "direction_page" and (
            type(self.slot) is not int
            or type(self.ordinal) is not int
            or self.ordinal != self.slot
            or self.coordinates
        ):
            raise InvalidDataError("direction unit identity is invalid")
        for value in (
            self.input_digest,
            self.source_digest,
            self.spec_digest,
            self.effect_key,
            *self.input_digests,
        ):
            if not _SHA256.fullmatch(value):
                raise InvalidDataError("story plan unit digest is invalid")
        if len(self.coordinates) > MAX_UNIT_COORDINATES:
            raise InvalidDataError("story plan unit coordinates are too large")
        for local_id, line_start, line_end in self.coordinates:
            if local_id < 1 or line_start < 1 or line_end < line_start:
                raise InvalidDataError("story plan unit coordinate is invalid")


@dataclass(frozen=True, slots=True)
class GenerationUnitRecord:
    """Durable registration of one paid planning unit."""

    run_id: UUID
    graph_stage: Stage
    slot: int
    kind: UnitKind
    effect_key: str
    cache_key: str
    input_digest: str
    source_digest: str
    spec_digest: str
    input_digests: tuple[str, ...] = ()
    coordinates: tuple[tuple[int, int, int], ...] = ()

    def __post_init__(self) -> None:
        canonical_uuid(self.run_id)
        if self.graph_stage not in STORY_PLAN_STAGES and self.graph_stage not in (
            "concept_brief",
            "direction",
        ):
            raise InvalidDataError("story plan unit stage is unsupported")
        if self.kind not in ("segmentation", "scene", "concept_brief", "direction_page"):
            raise InvalidDataError("story plan unit kind is invalid")
        if self.slot < 1:
            raise InvalidDataError("story plan unit slot is invalid")
        if (self.kind == "concept_brief") != (self.graph_stage == "concept_brief"):
            raise InvalidDataError("concept unit stage does not match its kind")
        if (self.kind == "direction_page") != (self.graph_stage == "direction"):
            raise InvalidDataError("direction unit stage does not match its kind")
        if self.kind == "concept_brief" and (
            type(self.slot) is not int or not 1 <= self.slot <= 3 or self.coordinates
        ):
            raise InvalidDataError("concept unit record is invalid")
        if self.kind == "direction_page" and (type(self.slot) is not int or self.coordinates):
            raise InvalidDataError("direction unit record is invalid")
        for value in (
            self.effect_key,
            self.cache_key,
            self.input_digest,
            self.source_digest,
            self.spec_digest,
            *self.input_digests,
        ):
            if not _SHA256.fullmatch(value):
                raise InvalidDataError("story plan unit record is invalid")


@dataclass(frozen=True, slots=True)
class StoryPlanRef:
    """A stable, checkpoint-safe reference to one published StoryPlan."""

    plan_id: str
    revision_id: UUID
    schema_version: int = STORY_PLAN_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not _SHA256.fullmatch(self.plan_id):
            raise InvalidDataError("story plan id is invalid")
        canonical_uuid(self.revision_id)
        if self.schema_version != STORY_PLAN_SCHEMA_VERSION:
            raise InvalidDataError("story plan schema version is unsupported")


@dataclass(frozen=True, slots=True)
class StoryPlanFailure:
    """One terminal, safe planning failure record for a run."""

    run_id: UUID
    failed_stage: Stage
    error_code: str
    findings: tuple[dict[str, object], ...] = ()
    findings_truncated: bool = False

    def __post_init__(self) -> None:
        canonical_uuid(self.run_id)
        if not isinstance(self.error_code, str) or not self.error_code:
            raise InvalidDataError("story plan failure code is invalid")
        if len(self.findings) > MAX_UNIT_FINDINGS:
            raise InvalidDataError("story plan failure findings are too large")


@dataclass(frozen=True, slots=True)
class StoryPlanParseRecord:
    """Canonical, source-free parse metadata for one run."""

    run_id: UUID
    effect_key: str
    metadata_version: int
    digest: str
    payload: bytes

    def __post_init__(self) -> None:
        canonical_uuid(self.run_id)
        if not _SHA256.fullmatch(self.effect_key):
            raise InvalidDataError("story plan parse effect key is invalid")
        if self.metadata_version != 1:
            raise InvalidDataError("story plan parse metadata version is unsupported")
        if hashlib.sha256(self.payload).hexdigest() != self.digest:
            raise InvalidDataError("story plan parse digest does not match payload")
        if len(self.payload) > MAX_STORY_PLAN_ARTIFACT_BYTES:
            raise InvalidDataError("story plan parse metadata is too large")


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
    unit_slot: int = 0

    def __post_init__(self) -> None:
        if not _SHA256.fullmatch(self.effect_key) or (
            self.stage not in STRUCTURED_STAGES and self.stage not in ("concept_brief", "direction")
        ):
            raise InvalidDataError("generation stage identity is invalid")
        canonical_uuid(self.run_id)
        if self.unit_slot < 0:
            raise InvalidDataError("generation stage unit slot is invalid")
        if self.stage in ("concept_brief", "direction") and (
            type(self.unit_slot) is not int
            or (self.stage == "concept_brief" and not 1 <= self.unit_slot <= 3)
        ):
            raise InvalidDataError("concept stage unit slot is invalid")


class WorkflowRunStore(Protocol):
    def get(self, run_id: UUID) -> StartWorkflow | None: ...

    def register(
        self,
        request: StartWorkflow,
        *,
        binding: GenerationBinding | None = None,
        concept: ConceptRegistrationV1 | None = None,
        direction: PanelDirectionRegistrationV1 | None = None,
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

    def get_unit(
        self, run_id: UUID, graph_stage: Stage, slot: int
    ) -> GenerationUnitRecord | None: ...

    def get_unit_by_effect_key(self, effect_key: str) -> GenerationUnitRecord | None: ...

    def units_for_run(self, run_id: UUID) -> tuple[GenerationUnitRecord, ...]: ...

    def register_unit(self, record: GenerationUnitRecord) -> GenerationUnitRecord: ...

    def record_unit_findings(
        self,
        effect_key: str,
        attempt_number: int,
        findings: tuple[dict[str, object], ...],
    ) -> None: ...

    def unit_findings(
        self, effect_key: str, attempt_number: int
    ) -> tuple[dict[str, object], ...]: ...


class StoryPlanStore(Protocol):
    """Independent StoryPlan publication and read path."""

    def publish(self, run_id: UUID, effect_key: str, plan: StoryPlan) -> StoryPlanRef: ...

    def get_by_id(self, plan_id: str) -> StoryPlan: ...

    def get_for_run(self, run_id: UUID) -> StoryPlanRef | None: ...

    def has_plan(self, run_id: UUID) -> bool: ...

    def put_parse(self, record: StoryPlanParseRecord) -> StoryPlanParseRecord: ...

    def get_parse(self, run_id: UUID) -> StoryPlanParseRecord | None: ...

    def record_failure(self, failure: StoryPlanFailure) -> StoryPlanFailure: ...

    def get_failure(self, run_id: UUID) -> StoryPlanFailure | None: ...


@dataclass(frozen=True, slots=True)
class PublishedContinuity:
    """One immutable continuation artifact and its verified run link."""

    continuity_id: str
    schema_version: int
    effect_key: str
    run_id: UUID
    payload: bytes
    artifact: ContinuityArtifactV1

    def __post_init__(self) -> None:
        canonical_uuid(self.run_id)
        if not _SHA256.fullmatch(self.effect_key):
            raise InvalidDataError("continuity effect key is invalid")
        if self.schema_version != CONTINUITY_SCHEMA_VERSION:
            raise InvalidDataError("continuity schema version is unsupported")
        if continuity_artifact_digest(self.payload) != self.continuity_id:
            raise InvalidDataError("continuity digest does not match payload")
        if len(self.payload) > MAX_CONTINUITY_ARTIFACT_BYTES:
            raise InvalidDataError("continuity artifact is too large")


class ContinuityStore(Protocol):
    """Independent continuity publication and read path."""

    def publish(
        self,
        run_id: UUID,
        effect_key: str,
        artifact: ContinuityArtifactV1,
    ) -> PublishedContinuity: ...

    def get_for_run(self, run_id: UUID) -> PublishedContinuity | None: ...

    def has_publication(self, run_id: UUID) -> bool: ...


@dataclass(frozen=True, slots=True)
class PanelDirectionRegistrationV1:
    """Immutable verified seeds registered atomically with one direction run."""

    seeds: tuple[DirectionPageSeedV1, ...]
    redirect_note: str | None = None

    def __post_init__(self) -> None:
        if not self.seeds:
            raise InvalidDataError("direction registration is empty")
        if [seed.page_number for seed in self.seeds] != list(range(1, len(self.seeds) + 1)):
            raise InvalidDataError("direction seeds are unordered")
        if self.redirect_note is not None and (
            not self.redirect_note.strip() or len(self.redirect_note) > 512
        ):
            raise InvalidDataError("direction redirect note is invalid")


@dataclass(frozen=True, slots=True)
class PublishedDirection:
    """Immutable direction manifest, its ordered pages, and verified linkage."""

    direction_id: str
    schema_version: int
    effect_key: str
    run_id: UUID
    manifest: PanelDirectionManifestV1
    manifest_payload: bytes
    pages: tuple[PageDirectionV1, ...]
    page_payloads: tuple[bytes, ...]

    def __post_init__(self) -> None:
        canonical_uuid(self.run_id)
        if not _SHA256.fullmatch(self.effect_key):
            raise InvalidDataError("direction effect key is invalid")
        if self.schema_version != PANEL_DIRECTION_SCHEMA_VERSION:
            raise InvalidDataError("direction schema version is unsupported")
        if manifest_digest(self.manifest_payload) != self.direction_id:
            raise InvalidDataError("direction digest does not match its manifest")
        if len(self.pages) != len(self.page_payloads):
            raise InvalidDataError("direction pages and payloads do not match")
        for page, payload, ref in zip(
            self.pages, self.page_payloads, self.manifest.pages, strict=True
        ):
            if page.page_number != ref.page_number:
                raise InvalidDataError("direction page order does not match the manifest")
            if page_direction_digest(payload) != ref.page_sha256:
                raise InvalidDataError("direction page digest does not match the manifest")
            if len(payload) > MAX_PAGE_DIRECTION_BYTES:
                raise InvalidDataError("direction page is too large")

    def page(self, page_number: int) -> PageDirectionV1:
        for page in self.pages:
            if page.page_number == page_number:
                return page
        raise InvalidDataError("direction page is unknown")


class PanelDirectionStore(Protocol):
    """Immutable seed, page, manifest, and run-link storage."""

    def register(
        self, run_id: UUID, registration: PanelDirectionRegistrationV1
    ) -> PanelDirectionRegistrationV1: ...

    def get_seed(
        self,
        run_id: UUID,
        page_number: int,
        *,
        expected_sha256: str | None = None,
    ) -> DirectionPageSeedV1: ...

    def get_redirect_note(self, run_id: UUID) -> str | None: ...

    def publish(
        self,
        run_id: UUID,
        effect_key: str,
        manifest: PanelDirectionManifestV1,
        pages: tuple[PageDirectionV1, ...],
    ) -> PublishedDirection: ...

    def get_for_run(self, run_id: UUID) -> PublishedDirection | None: ...

    def get_pending_for_run(self, run_id: UUID) -> PublishedDirection | None: ...

    def get_by_id(self, direction_id: str) -> PublishedDirection: ...

    def has_publication(self, run_id: UUID) -> bool: ...


def make_page_refs(
    seeds: tuple[DirectionPageSeedV1, ...],
    pages: tuple[PageDirectionV1, ...],
) -> tuple[PageRefV1, ...]:
    """Derive ordered manifest refs from verified seeds and pages."""

    if len(seeds) != len(pages):
        raise InvalidDataError("direction pages do not cover their seeds")
    refs: list[PageRefV1] = []
    for seed, page in zip(seeds, pages, strict=True):
        if seed.page_number != page.page_number:
            raise InvalidDataError("direction page seed order is inconsistent")
        refs.append(
            PageRefV1(
                page_number=page.page_number,
                page_sha256=page_direction_digest(encode_page_direction(page)),
                seed_sha256=direction_seed_digest(encode_direction_seed(seed)),
            )
        )
    return tuple(refs)


ConceptPackageStage = Literal["brief", "candidates"]
ConceptPackage = PlannedBriefV1 | CandidatePackageV1


@dataclass(frozen=True, slots=True)
class PublishedConceptRound:
    package_id: str
    effect_key: str
    package: ConceptPackage


def validate_concept_seed(request: StartWorkflow, seed: ConceptPlanningSeedV1) -> None:
    selectors = request.concept
    if selectors is None or (request.project_id, request.chapter_id) != (
        seed.project_id,
        seed.chapter_id,
    ):
        raise ValueError("concept seed scope is invalid")
    if (
        selectors.story_plan_id != seed.story_plan_id
        or selectors.story_plan_base != seed.story_plan_base
        or selectors.storyboard_sha256 != seed.storyboard_sha256
        or selectors.input_sha256 != seed.input_sha256
        or selectors.track != seed.track
        or selectors.subject != seed.subject
        or selectors.sheet_kinds != seed.sheet_kinds
        or selectors.reference_fingerprints != seed.reference_fingerprints
        or (selectors.media == "artist") != bool(seed.artist_rounds)
        or (selectors.planner == "fixture") != (seed.fixture is not None)
        or (
            seed.fixture is not None
            and selectors.fixture_replies_sha256 != concept_digest(encode_concept(seed.fixture))
        )
    ):
        raise ValueError("concept seed selectors do not match")


class ConceptStore(Protocol):
    def get_seed(self, run_id: UUID) -> ConceptRegistrationV1: ...
    def put_round_input(self, run_id: UUID, record: ConceptRoundInputV1) -> ConceptRoundInputV1: ...
    def get_round_input(self, run_id: UUID, round: int) -> ConceptRoundInputV1 | None: ...
    def put_round(
        self, run_id: UUID, round: int, package: ConceptPackage
    ) -> PublishedConceptRound: ...
    def get_round(
        self, run_id: UUID, round: int, stage: ConceptPackageStage
    ) -> PublishedConceptRound | None: ...
    def get_decision(self, decision_id: UUID) -> ConceptDecisionRecordV1 | None: ...
    def find_round_decision(self, run_id: UUID, round: int) -> ConceptDecisionRecordV1 | None: ...
    def find_revision_decision(self, revision_id: UUID) -> ConceptDecisionRecordV1 | None: ...
    def reserve_decision(self, record: ConceptDecisionRecordV1) -> ConceptDecisionRecordV1: ...
    def finish_decision(
        self, result: ConceptDecisionResultV1, *, rejection: ApprovalDecision | None = None
    ) -> ConceptDecisionRecordV1: ...
    def has_progress(self, run_id: UUID) -> bool: ...


class VisualProjectionStore(Protocol):
    def get_visual(self, artifact_id: str) -> VisualProjectionV1: ...

    def find_render(self, request_sha256: str) -> tuple[str, VisualProjectionV1] | None: ...

    def put_visual(self, revision_id: UUID, artifact: VisualProjectionV1) -> str: ...


class WorkflowSessionPort(Protocol):
    """The runtime session surface consumed by the workflow service."""

    run_store: WorkflowRunStore
    effect_store: WorkflowEffectStore
    generation_store: GenerationStore
    story_plan_store: StoryPlanStore
    continuity_store: ContinuityStore
    direction_store: PanelDirectionStore
    concept_store: ConceptStore
    concept_media_cache: ConceptMediaCache
    checkpointer: object


__all__ = [
    "AttemptRecord",
    "AttemptVariant",
    "EFFECT_SCHEMA_VERSION",
    "EffectReceipt",
    "CONTINUITY_RECIPE_REVISION",
    "DIRECTION_CACHE_NAMESPACE",
    "DIRECTION_EFFECT_BINDING_VERSION",
    "DIRECTION_EFFECT_NAMESPACE",
    "DIRECTION_RECIPE_REVISION",
    "GENERATION_DIRECTION_STORAGE_VERSION",
    "GENERATION_CONTINUITY_STORAGE_VERSION",
    "GENERATION_LEDGER_STORAGE_VERSION",
    "GENERATION_METRICS_STORAGE_VERSION",
    "GENERATION_STAGE_STORAGE_VERSION",
    "GENERATION_STORY_PLAN_STORAGE_VERSION",
    "GenerationBinding",
    "GenerationCache",
    "GenerationMode",
    "GenerationProgress",
    "GenerationResult",
    "GenerationStageStart",
    "GenerationStore",
    "GenerationUnit",
    "GenerationUnitRecord",
    "ContinuityRunInputs",
    "ConceptRunInputsV1",
    "DirectionRunInputsV1",
    "DirectionSeedRefV1",
    "ContinuityStore",
    "PublishedContinuity",
    "PublishedDirection",
    "PanelDirectionRegistrationV1",
    "PanelDirectionStore",
    "MAX_EFFECT_PAYLOAD_BYTES",
    "MAX_STORY_PLAN_ARTIFACT_BYTES",
    "MAX_UNIT_FINDINGS",
    "RetryReason",
    "STORAGE_SCHEMA_VERSION",
    "STORY_PLAN_CACHE_NAMESPACE",
    "STORY_PLAN_EFFECT_BINDING_VERSION",
    "STORY_PLAN_EFFECT_NAMESPACE",
    "STORY_PLAN_RECIPE_REVISION",
    "STORY_PLAN_STAGES",
    "SourceKind",
    "Stage",
    "StartWorkflow",
    "StoryPlanFailure",
    "StoryPlanParseRecord",
    "StoryPlanRef",
    "StoryPlanStore",
    "UnitKind",
    "UpstreamRef",
    "canonical_uuid",
    "WorkflowEffectStore",
    "WorkflowProjectReader",
    "WorkflowRunStore",
    "WorkflowSessionPort",
    "canonical_json_bytes",
    "compute_effect_key",
    "compute_story_plan_unit_effect_key",
    "compute_direction_unit_effect_key",
    "decode_payload",
    "derive_artifact_id",
    "identity_payload",
    "make_page_refs",
]
