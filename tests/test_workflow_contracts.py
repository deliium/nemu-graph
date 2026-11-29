"""Transport-neutral workflow contracts and checkpoint state shape."""

from __future__ import annotations

import ast
from pathlib import Path
from uuid import UUID

import pytest

from nemu_graph.errors import InvalidDataError
from nemu_graph.services import workflow_runs
from nemu_graph.services.workflow_runs import (
    MAX_HISTORY_LIMIT,
    STAGES,
    ApprovalResume,
    ArtifactPointer,
    StartWorkflow,
    WorkflowStatus,
    canonical_uuid,
    validate_history_limit,
)
from nemu_graph.workflows.workflow_state import (
    WORKFLOW_STATE_SCHEMA_VERSION,
    initialize_state,
    validate_state_shape,
    with_warning,
)

RUN_ID = UUID("d0000000-0000-4000-8000-000000000001")
PROJECT_ID = UUID("11111111-1111-4111-8111-111111111111")
CHAPTER_ID = UUID("10000000-0000-4000-8000-000000000001")
REVISION_ID = UUID("b0000000-0000-4000-8000-000000000001")


def _request(**overrides: object) -> StartWorkflow:
    values: dict[str, object] = {
        "run_id": RUN_ID,
        "project_id": PROJECT_ID,
        "chapter_id": CHAPTER_ID,
        "revision_id": REVISION_ID,
    }
    values.update(overrides)
    return StartWorkflow(**values)  # type: ignore[arg-type]


def test_retry_budget_defaults_to_one_and_accepts_the_bounded_maximum() -> None:
    assert _request().retry_budget == 1
    assert _request(retry_budget=0).retry_budget == 0
    assert _request(retry_budget=3).retry_budget == 3


@pytest.mark.parametrize("value", [-1, 4, 10])
def test_retry_budget_outside_the_bound_is_rejected(value: int) -> None:
    with pytest.raises(InvalidDataError):
        _request(retry_budget=value)


def test_booleans_are_not_accepted_as_integer_budgets() -> None:
    with pytest.raises(InvalidDataError):
        _request(retry_budget=True)


def test_approval_requires_concept_development() -> None:
    for mode in ("structural", "comfyui"):
        with pytest.raises(InvalidDataError):
            _request(mode=mode, require_concept_approval=True)
        allowed = _request(
            mode=mode,
            develop_concept=True,
            require_concept_approval=True,
        )
        assert allowed.require_concept_approval is True


def test_invalid_modes_and_noncanonical_identifiers_are_rejected() -> None:
    with pytest.raises(InvalidDataError):
        _request(mode="live")
    with pytest.raises(InvalidDataError):
        StartWorkflow(
            run_id="D0000000-0000-4000-8000-000000000001",  # type: ignore[arg-type]
            project_id=PROJECT_ID,
            chapter_id=CHAPTER_ID,
            revision_id=REVISION_ID,
        )
    with pytest.raises(InvalidDataError):
        canonical_uuid("not-a-uuid")


def test_history_limits_are_bounded() -> None:
    assert validate_history_limit(0) == 0
    assert validate_history_limit(MAX_HISTORY_LIMIT) == MAX_HISTORY_LIMIT
    for value in (-1, MAX_HISTORY_LIMIT + 1, True):
        with pytest.raises(InvalidDataError):
            validate_history_limit(value)


def test_approval_resume_contract() -> None:
    assert ApprovalResume("interrupt-1", "approve").decision == "approve"
    with pytest.raises(InvalidDataError):
        ApprovalResume("", "approve")
    with pytest.raises(InvalidDataError):
        ApprovalResume("interrupt-1", "maybe")  # type: ignore[arg-type]


def test_initial_state_has_only_documented_keys_and_marks_disabled_stages() -> None:
    state = initialize_state(_request(mode="structural"))

    assert set(state) == set(
        {
            "schema_version",
            "project_id",
            "chapter_id",
            "revision_id",
            "mode",
            "develop_concept",
            "require_concept_approval",
            "stage_statuses",
            "artifact_refs",
            "warning_codes",
            "retries_remaining",
            "outcome",
            "error_code",
        }
    )
    assert state["schema_version"] == WORKFLOW_STATE_SCHEMA_VERSION
    assert set(state["stage_statuses"]) == set(STAGES)
    assert state["stage_statuses"]["concept"] == "skipped"
    assert state["stage_statuses"]["concept_approval"] == "skipped"
    assert state["stage_statuses"]["render"] == "skipped"
    assert state["stage_statuses"]["load"] == "pending"
    validate_state_shape(state)

    visual = initialize_state(_request(mode="comfyui", develop_concept=True))
    assert visual["stage_statuses"]["render"] == "pending"
    assert visual["stage_statuses"]["concept"] == "pending"
    assert visual["stage_statuses"]["concept_approval"] == "skipped"


def test_unknown_state_fields_and_warning_codes_are_bounded() -> None:
    state = initialize_state(_request())
    state["extra"] = "not-allowed"  # type: ignore[typeddict-unknown-key]
    with pytest.raises(ValueError):
        validate_state_shape(state)

    warnings: list[str] = []
    for _ in range(20):
        warnings = with_warning(warnings, "retry_scheduled")
    assert warnings == ["retry_scheduled"]
    assert with_warning(warnings, "not_enumerated") == warnings


def test_status_json_shape_is_stable() -> None:
    pointer = ArtifactPointer(artifact_id=RUN_ID, revision_id=REVISION_ID)
    status = WorkflowStatus(
        schema_version=1,
        run_id=RUN_ID,
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        revision_id=REVISION_ID,
        mode="structural",
        develop_concept=False,
        require_concept_approval=False,
        status="ready",
        next_stages=(),
        stage_statuses={stage: "pending" for stage in STAGES},
        retries_remaining=1,
        artifact_refs={"concept": pointer},
        warning_codes=(),
        error_code=None,
        approval=None,
        history=(),
    )
    payload = status.to_dict()
    assert payload["run_id"] == str(RUN_ID)
    assert payload["artifact_refs"] == {
        "concept": {
            "artifact_id": str(RUN_ID),
            "revision_id": str(REVISION_ID),
        }
    }
    assert payload["approval"] is None
    assert payload["history"] == []


def test_service_contracts_do_not_import_langgraph() -> None:
    path = Path(workflow_runs.__file__)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    assert not any(name.startswith("langgraph") for name in imported)
