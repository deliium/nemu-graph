# Phase 1: Runtime foundation

Plan: [v1-03-langgraph-workflow-runtime](index.md)  
Tasks: 1–2  
Depends on: `v1-01` and `v1-02`

## Objective

Establish a compatible, project-scoped SQLite saver and stable graph/service contracts while preserving existing project inspection.

## Current-Code Evidence

| Path | Existing contract |
|---|---|
| `pyproject.toml` | Python ≥3.12, `langgraph>=1,<2`, no lockfile, socket-disabled pytest, strict mypy. |
| `src/nemu_graph/workflows/project_status.py` | `run_project_status` compiles a separate read-only graph. Preserve its public behavior and keep it checkpoint-free. |
| `src/nemu_graph/repositories/sqlite.py` | `SQLiteProjectStore.open_existing`, `descriptor`, and `load_project_revision` are the published-revision read path; leave its database schema alone. |
| `docs/architecture.md` and `tests/test_boundaries.py` | LangGraph orchestration belongs in `workflows`; keep assembly in `transport` and SQLite filesystem/connection management in `repositories`. |

## Files to Change

| Path | Action |
|---|---|
| `pyproject.toml` | Set the verified LangGraph and official saver dependencies; declare the LangSmith API used to disable tracing. |
| `src/nemu_graph/workflows/checkpoints.py` | New: saver factory and lifecycle, with injected connection. |
| `src/nemu_graph/workflows/workflow_state.py` | New: primitive checkpoint schema, stage vocabulary and guards. |
| `src/nemu_graph/services/workflow_runs.py` | New: transport-neutral requests, responses and service protocol. |
| `tests/test_workflow_checkpoints.py`, `tests/test_workflow_contracts.py` | New: saver and contract coverage. |

## Task 1: Select and verify the SQLite saver

1. In `pyproject.toml`, replace `langgraph>=1,<2` with `langgraph==1.2.24` and add `langgraph-checkpoint-sqlite==3.1.3`. The saver requires `langgraph-checkpoint>=4.3.1,<5`; the graph requires `>=4.3.0,<5`. The repo environment resolves the compatible `4.3.2`; do not add a transitive pin or lockfile to this currently unlocked repo. Record the reference resolution in the workflow docs in Task 6.
2. In `workflows/checkpoints.py`, expose `make_checkpointer(connection: sqlite3.Connection) -> SqliteSaver` using `langgraph.checkpoint.sqlite.SqliteSaver(connection)` and its default serializer. The transport manages lifetimes through Task 3's repository session; the saver borrows the connection. Let the saver create and maintain its own tables. Do not access its schema directly in production.
3. Compile `StateGraph` with `checkpointer=saver`, and use `{"configurable": {"thread_id": str(run_id)}, "recursion_limit": 64}`. Call `invoke(..., durability="sync")`; inspect latest `get_state(config)` and bounded `get_state_history(config, limit=n)`. Use `Snapshot.interrupts` (`Interrupt.id` and `value`) and `Snapshot.next`. Verify `Command(resume={interrupt_id: decision_payload})` for human resume and `invoke(None, ..., durability="sync")` for continuation without human input, using the same thread and no supplied checkpoint ID. Do not provide time-travel, update-state, or checkpoint-writing endpoints.
4. Declare `langsmith>=0.16.3,<1` as a direct dependency for the scoped tracing opt-out used in Task 5 (`langsmith.tracing_context(enabled=False)`). Do not set process-global environment variables or pass tracing callbacks to the graph. The installed 0.16.3 probe verified an inherited tracing environment selects `LangChainTracer` and the scoped opt-out suppresses it.

**Requirement evidence:** Original Request §1 and §3; the plan-time isolated probe used Python 3.12.14, SQLite 3.53.1, LangGraph 1.2.24, `langgraph-checkpoint` 4.3.2 and SQLite saver 3.1.3. Reopening a temporary file preserved the interrupt ID, targeted `Command` finished, and a separate failed-node probe recovered using `invoke(None, ...)`. The saver is not in the repo's `.venv` before implementation; the probe installed it only into a temporary target.

**Errors/logging:** Caller closes the connection on success, pause, or exception. SQL failures surface as sanitized `storage_error`; no SQL, filenames, serialized snapshots or exception text in logs. A plan-time probe confirmed uncaught node exceptions appear both in `snapshot.tasks[].error` and SQLite pending writes; Task 4 must sanitize before the error reaches LangGraph, not only in the public projection. DEBUG operation start/end in the assembled service only.

**Tests and acceptance:** `tests/test_workflow_checkpoints.py`: use two separate connection contexts over one file to pause/resume a tiny graph, inspect history with a limit, assert a second thread sees no first-thread state, and recreate a pending node for the `None` recovery case. Smoke-install on supported Python 3.12 and 3.13 and record actual versions/platform; document availability of the saver and its transitive `aiosqlite>=0.20` and `sqlite-vec>=0.1.6`. No async API is used.

**Verification:** `python -m pip install -e '.[dev]'`, `python -m pip check`, `python -m pytest -q tests/test_workflow_checkpoints.py tests/test_project_workflow.py`. Expect successful resume on a new connection and unchanged existing project-status tests.

## Task 2: Define checkpoint state and service contracts

1. In `workflow_state.py`, add `WorkflowState` as a `TypedDict` with JSON primitives and explicit schema version `1`. Required initialized fields: canonical UUID strings `project_id`, `chapter_id`, `revision_id`; `mode: Literal["structural", "comfyui"]`; booleans `develop_concept`, `require_concept_approval`; `stage_statuses: dict[Stage, StageStatus]`; `artifact_refs: dict[Stage, ArtifactPointer]`; `warning_codes: list[str]`; `retries_remaining: int`; `outcome: Literal["running", "completed", "rejected", "failed"]`; `error_code: str | None`. `ArtifactPointer` has string `artifact_id` and `revision_id` only. No checkpoint reducers: each sequential node produces fresh changed maps, never mutates shared state. Bound warnings to 16 distinct enumerated codes in first-seen order; new codes after the cap are dropped. Nothing stores private config, prompts, scripts, documents, renderer jobs, objects, paths, binary content or event history in graph values.
2. Define `Stage` values `load`, `script_parse`, `narrative_plan`, `continuity`, `concept`, `concept_approval`, `direction`, `layout`, `render`, `compose`, `review`, `export`. Statuses are `pending`, `done`, `skipped`, `retry_pending`, `failed`, `rejected`; waiting for approval is derived from LangGraph interrupt metadata because an interrupting node returns no ordinary update. Default all stages to `pending` and premark statically disabled stages `skipped`. Only export success sets `completed`, only explicit human rejection sets `rejected`, and a non-retryable or exhausted stage sets `failed`. Conserve completed and skipped stages on failure.
3. In `services/workflow_runs.py`, add frozen DTOs and `WorkflowRunService` protocol. `start(request: StartWorkflow) -> WorkflowStatus`, `status(run_id: UUID, *, history_limit: int = 0) -> WorkflowStatus`, `resume(run_id: UUID, request: ApprovalResume | ContinueRun) -> WorkflowStatus`. A service instance is bound to one explicit project root. `StartWorkflow` carries caller-provided run/project/chapter/revision UUIDs, mode, concept/approval flags, and retry budget (integer 0–3, default 1). Reject approval without concept, noncanonical IDs on external input, invalid mode, and history limits outside 0–20. `ApprovalResume` carries the interrupt ID and enum decision `approve` or `reject`; `ContinueRun` carries no decision.
4. `WorkflowStatus` exposes schema version, pinned IDs and selectors, run status (`ready`, `interrupted`, `recoverable`, `completed`, `rejected`, `failed`), next stage names, stage statuses, remaining budget, artifact references, bounded warning codes, safe error code, optional approval prompt (`interrupt_id`, constant kind `concept_approval`, and concept pointer), and optional history. History contains latest-first checkpoint IDs, next stage names and derived status only. During lock contention the caller receives a typed busy error rather than a misleading stale view. Leave LangGraph classes out of public DTOs and project/domain schemas.

**Requirement evidence:** Original Request §§2–4 and 7, and route matrix in the [v1-03-langgraph-workflow-runtime index](index.md#requirements-reconciliation). The service contract refines the existing `ProjectStore` boundary; project `ReviewDecision` remains separate from workflow concept approval.

**Errors/logging:** Validation produces `invalid_data` with sanitized fixed messages, no runtime log for DTO construction, and DEBUG sanitized rejection at the invoking boundary. Refuse unsupported graph/DTO format versions; never reset a thread on read.

**Tests and acceptance:** `tests/test_workflow_contracts.py`: default and maximum retry budget, booleans not accepted as integer budgets, approval matrix, invalid types/IDs/history bounds, exact JSON shape, and no imports of LangGraph from service contracts. Test initialized state has only the documented keys and disabled stages are skipped.

**Verification:** `python -m pytest -q tests/test_workflow_contracts.py` and `python -m mypy src/nemu_graph`. Expect typed, JSON-compatible state and DTO round-trip with safe validation.

## Phase Risks and Mitigations

- Saver versions are independently released. Keep direct dependency versions reproducible and prove reopen/resume before extending the graph.
- A DTO and a checkpoint snapshot serve different audiences. Convert explicitly; never return `snapshot.values` or LangGraph task objects wholesale.

## Phase Completion Checklist

- Tasks 1–2 meet their acceptance criteria and commands pass.
- Update only the [v1-03-langgraph-workflow-runtime index](index.md) progress checkboxes.
