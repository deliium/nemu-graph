"""Minimal, JSON-primitive checkpoint state and stage guards.

Business artifacts never live here. Only stable identifiers, selectors, stage
status, reference pointers, bounded warnings, and a retry budget are stored.
"""

from __future__ import annotations

import hashlib
from typing import Literal, TypedDict

from nemu_graph.domain.concepts import concept_digest
from nemu_graph.services.workflow_effects import canonical_json_bytes
from nemu_graph.services.workflow_runs import (
    CONCEPT_STAGES,
    MAX_WARNING_CODES,
    STAGES,
    ArtifactPointer,
    Stage,
    StageStatus,
    StartWorkflow,
    WorkflowMode,
)

WORKFLOW_STATE_SCHEMA_VERSION = 1
WorkflowOutcome = Literal["running", "completed", "rejected", "failed"]

WARNING_CODES = frozenset(
    {
        "concept_skipped",
        "render_skipped",
        "approval_skipped",
        "retry_scheduled",
    }
)


class ArtifactPointerDict(TypedDict):
    artifact_id: str
    revision_id: str


class WorkflowState(TypedDict, total=False):
    """The authoritative graph state; every value is a JSON primitive."""

    schema_version: int
    project_id: str
    chapter_id: str
    revision_id: str
    mode: WorkflowMode
    develop_concept: bool
    require_concept_approval: bool
    stage_statuses: dict[Stage, StageStatus]
    artifact_refs: dict[Stage, ArtifactPointerDict]
    warning_codes: list[str]
    retries_remaining: int
    outcome: WorkflowOutcome
    error_code: str | None
    continuity_binding_sha256: str | None
    direction_binding_sha256: str | None
    concept_binding_sha256: str
    concept_round: int
    concept_packages: dict[str, str]
    concept_decision_id: str


def pointer_payload(pointer: ArtifactPointer) -> ArtifactPointerDict:
    return {
        "artifact_id": str(pointer.artifact_id),
        "revision_id": str(pointer.revision_id),
    }


def pointer_from_payload(payload: ArtifactPointerDict) -> ArtifactPointer:
    from uuid import UUID

    return ArtifactPointer(
        artifact_id=UUID(payload["artifact_id"]),
        revision_id=UUID(payload["revision_id"]),
    )


def continuity_binding_digest(request: StartWorkflow) -> str | None:
    """Derive the checkpoint-safe selector digest for a continuity run."""

    inputs = request.continuity
    if request.generation_mode != "visual-continuity" or inputs is None:
        return None
    payload = {
        "schema_version": 1,
        "run_id": str(request.run_id),
        "project_id": str(request.project_id),
        "chapter_id": str(request.chapter_id),
        "revision_id": str(request.revision_id),
        "story_plan_run_id": str(inputs.story_plan_run_id),
        "story_plan_id": inputs.story_plan_id,
        "input_sha256": inputs.input_sha256,
        "storyboard_sha256": inputs.storyboard_sha256,
        "catalog_sha256": inputs.catalog_sha256,
        "recipe_version": inputs.recipe_version,
    }
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def direction_binding_digest(request: StartWorkflow) -> str | None:
    """Derive the checkpoint-safe selector digest for a direction run."""

    inputs = request.direction
    if request.generation_mode != "panel-direction" or inputs is None:
        return None
    payload = {
        "schema_version": 1,
        "run_id": str(request.run_id),
        "project_id": str(request.project_id),
        "chapter_id": str(request.chapter_id),
        "revision_id": str(request.revision_id),
        "direction": inputs.model_dump(mode="json"),
    }
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def initial_stage_statuses(request: StartWorkflow) -> dict[Stage, StageStatus]:
    if request.concept is not None:
        return dict.fromkeys(CONCEPT_STAGES, "pending")
    statuses: dict[Stage, StageStatus] = {stage: "pending" for stage in STAGES}
    if request.generation_mode == "visual-continuity":
        for stage in STAGES:
            statuses[stage] = "skipped"
        statuses["load"] = "pending"
        statuses["continuity"] = "pending"
        return statuses
    if request.generation_mode == "panel-direction":
        for stage in STAGES:
            statuses[stage] = "skipped"
        statuses["load"] = "pending"
        statuses["direction"] = "pending"
        return statuses
    if not request.develop_concept:
        statuses["concept"] = "skipped"
    if not request.require_concept_approval:
        statuses["concept_approval"] = "skipped"
    if request.mode == "structural":
        statuses["render"] = "skipped"
    return statuses


def initial_warning_codes(request: StartWorkflow) -> list[str]:
    if request.concept is not None:
        return []
    codes: list[str] = []
    if not request.develop_concept:
        codes.append("concept_skipped")
        codes.append("approval_skipped")
    elif not request.require_concept_approval:
        codes.append("approval_skipped")
    if request.mode == "structural":
        codes.append("render_skipped")
    return codes


def initialize_state(request: StartWorkflow) -> WorkflowState:
    """Build the first checkpoint value for a registered run."""

    state = WorkflowState(
        schema_version=WORKFLOW_STATE_SCHEMA_VERSION,
        project_id=str(request.project_id),
        chapter_id=str(request.chapter_id),
        revision_id=str(request.revision_id),
        mode=request.mode,
        develop_concept=request.develop_concept,
        require_concept_approval=request.require_concept_approval,
        stage_statuses=initial_stage_statuses(request),
        artifact_refs={},
        warning_codes=initial_warning_codes(request),
        retries_remaining=request.retry_budget,
        outcome="running",
        error_code=None,
    )
    digest = continuity_binding_digest(request)
    if digest is not None:
        state["continuity_binding_sha256"] = digest
    direction_digest = direction_binding_digest(request)
    if direction_digest is not None:
        state["direction_binding_sha256"] = direction_digest
    if request.concept is not None:
        state["concept_binding_sha256"] = concept_binding_digest(request)
        state["concept_round"] = 0
        state["concept_packages"] = {}
    return state


def concept_binding_digest(request: StartWorkflow) -> str:
    assert request.concept is not None
    return concept_digest(
        canonical_json_bytes(
            {
                "run_id": str(request.run_id),
                "project_id": str(request.project_id),
                "chapter_id": str(request.chapter_id),
                "revision_id": str(request.revision_id),
                "retry_budget": request.retry_budget,
                "concept": request.concept.model_dump(mode="json"),
            }
        )
    )


def with_warning(existing: list[str], code: str) -> list[str]:
    """Append one enumerated code once; drop overflow after the cap."""

    if code not in WARNING_CODES:
        return list(existing)
    if code in existing:
        return list(existing)
    if len(existing) >= MAX_WARNING_CODES:
        return list(existing)
    return [*existing, code]


def validate_state_shape(state: WorkflowState) -> None:
    """Reject unknown checkpoint keys and unsupported schema versions."""

    allowed = set(WorkflowState.__annotations__)
    unknown = set(state) - allowed
    if unknown:
        raise ValueError("checkpoint state has unknown fields")
    version = state.get("schema_version")
    if type(version) is not int or version != WORKFLOW_STATE_SCHEMA_VERSION:
        raise ValueError("checkpoint schema version is unsupported")
    statuses = state.get("stage_statuses")
    is_concept = "concept_binding_sha256" in state
    if not isinstance(statuses, dict) or set(statuses) != set(
        CONCEPT_STAGES if is_concept else STAGES
    ):
        raise ValueError("checkpoint stage statuses are incomplete")
    if is_concept:
        round = state.get("concept_round")
        packages = state.get("concept_packages")
        if (
            type(round) is not int
            or not 0 <= round <= 2
            or not isinstance(packages, dict)
            or set(packages) - {"brief", "candidates"}
            or not all(_sha(value) for value in packages.values())
            or not _sha(state["concept_binding_sha256"])
            or state.get("artifact_refs")
            or state.get("continuity_binding_sha256") is not None
            or any(
                value not in {"pending", "done", "failed", "rejected"}
                for value in statuses.values()
            )
            or not _decision_id_is_valid(state.get("concept_decision_id"))
        ):
            raise ValueError("concept checkpoint fields are invalid")
    elif any(key.startswith("concept_") for key in state):
        raise ValueError("unexpected concept checkpoint fields")
    if "direction_binding_sha256" in state:
        if (
            not _sha(state["direction_binding_sha256"])
            or state.get("concept_binding_sha256") is not None
            or state.get("continuity_binding_sha256") is not None
            or set(state.get("artifact_refs", {})) - {"direction"}
            or any(
                value not in {"pending", "done", "skipped", "failed", "rejected"}
                for value in statuses.values()
            )
        ):
            raise ValueError("direction checkpoint fields are invalid")
    outcome = state.get("outcome")
    if outcome not in ("running", "completed", "rejected", "failed"):
        raise ValueError("checkpoint outcome is invalid")


def _sha(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _decision_id_is_valid(value: object) -> bool:
    from uuid import UUID

    if value is None:
        return True
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def completed_stages(state: WorkflowState) -> set[Stage]:
    statuses = state.get("stage_statuses", {})
    return {stage for stage, status in statuses.items() if status in ("done", "skipped")}
