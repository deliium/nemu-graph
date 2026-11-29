# Phase 3: Service, CLI and restart verification

Plan: [v1-03-langgraph-workflow-runtime](index.md)  
Tasks: 5–6  
Depends on: [Phase 2](phase-02-effects-and-stategraph.md), Tasks 3–4

## Objective

Exercise the durable runtime through normal entry points, prove approval and post-commit recovery across real processes, and document operations and boundaries.

## Current-Code Evidence

| Path | Existing contract |
|---|---|
| `src/nemu_graph/cli.py` | `_build_parser`, `_config_check`, `main`; preserve `config-check`, help, version and existing exit codes. `src/nemu_graph/__main__.py` delegates to `main`. |
| `src/nemu_graph/logging.py`, `src/nemu_graph/errors.py` | `configure_logging`, `JsonLinesFormatter`, `_ALLOWED_CONTEXT` and `NemuError.code` provide stderr JSONL allowlisting and safe errors. |
| `tests/test_boundaries.py`, `docs/architecture.md` | Import rules enforced by AST; `transport` owns assembly, while CLI currently has no transport import. |
| `docs/krita-contract.md` | Future HTTP API is read-only for project data; no workflow mutation routes or editor SDK integration are authorized here. |
| `tests/test_project_fixture.py`, `tests/conftest.py`, `pyproject.toml` | Verifier-backed fixture materialization, cleared tracing/provider environment and socket-disabled pytest. |

## Files to Change

| Path | Action |
|---|---|
| `src/nemu_graph/workflows/workflow_runtime.py` | New: `LangGraphWorkflowRunService`, latest-snapshot projection and command admission. |
| `src/nemu_graph/transport/workflow_runtime.py` | New: `open_workflow_service(project_root)` assembly using repository sessions and deterministic producers. |
| `src/nemu_graph/cli.py`, `src/nemu_graph/errors.py`, `src/nemu_graph/logging.py` | Add workflow subcommands and sanitized workflow errors/events. |
| `tests/test_boundaries.py`, `tests/test_cli.py`, `tests/test_logging.py` | Test the deliberate CLI assembly edge, command protocol and safe log fields. |
| `tests/test_workflow_runtime.py`, `tests/test_workflow_restart.py`, `tests/support.py`, `tests/test_project_fixture.py` | New service/restart coverage; extract and reuse the existing real v2 fixture materialization where necessary. |
| `README.md`, `docs/architecture.md`, `docs/adr/0001-standalone-core.md`, `docs/workflow-runtime.md` | Mandatory `/aif-docs` checkpoint: runtime commands, edge diagrams, dependency compatibility and recovery procedure. |

## Task 5: Expose start, status and explicit resume

1. Implement `LangGraphWorkflowRunService` against the Phase 1 protocol. For each operation, `transport/workflow_runtime.py` supplies an injected, context-managed project session under Task 3's gate. Assemble `SQLiteProjectStore.open_existing`, the run/effect ports, the saver connection and the offline registry. Explicitly re-export `StartWorkflow`, `ApprovalResume`, `ContinueRun` and `WorkflowStatus` from the transport module for CLI use; the canonical DTO definitions stay in services. Retain the existing v1-01 status graph without changes to its callers. Update `tests/test_boundaries.py::ALLOWED` and docs for the narrow `cli.py` → `transport.workflow_runtime` edge; graph imports may point to service ports but not repositories or integrations. Scope the chapter-runtime graph `invoke`, `get_state` and `get_state_history` calls with `langsmith.tracing_context(enabled=False)` in `workflows/workflow_runtime.py` even if inherited environment enables tracing. Keep local stderr trace events.
2. Validate start inputs and project/root binding before runtime database initialization. Register immutable inputs and compare all selectors on repeated start. If already checkpointed, same-input start only returns status; changed inputs on the same ID return `workflow_conflict`. If registry exists but no checkpoint (process lost before first save), show `ready`; an identical start or explicit continue invokes the original input. Reject unknown run IDs with `not_found` for status/resume. Use `get_state` on the latest thread, then:

   | Latest run state | Status API | Approval resume | Continue |
   |---|---|---|---|
   | Registered, no persisted checkpoint | `ready` | conflict | invoke original input |
   | One active interrupt | `interrupted`, current token and concept pointer | exact token + valid decision → targeted `Command` | conflict |
   | Next work, no interrupts | `recoverable`, pending stage names when known | conflict | `invoke(None, ...)` |
   | Outcome completed/rejected/failed and no next work | persisted terminal result | conflict | conflict |

   Verify snapshot schema and binding (identifiers and selectors) against registered inputs before using initialized values. Distinguish no checkpoint (no checkpoint ID in the latest config) from a saver-owned initial snapshot before state initialization (checkpoint ID present, no workflow values): the latter projects from registered inputs and continues with `None`. If no checkpoint exists but `has_receipts(run_id)` is true, return `storage_error` for start/status/resume without running the graph. Filter any internal task names out of public history and snapshots. Never infer completion from an empty `next` when there is no terminal outcome; unrecognized/inconsistent snapshots fail closed. Revalidate the same pinned published revision and chapter for continuation of initialized work. Keep the gate across admission, invoke, and post-invoke projection, so simultaneous decisions cannot both be accepted. Invalid or stale decisions leave existing progress intact. After an uncertain client response, re-read current status; there is no implicit approval or resubmit.
3. In `cli.py`, add `nemu workflow start --project-root PATH --run-id UUID --project-id UUID --chapter-id UUID --revision-id UUID [--mode structural|comfyui] [--concept] [--require-concept-approval] [--retry-budget N]`; default to structural mode. Add `nemu workflow status --project-root PATH --run-id UUID [--history N]` and `nemu workflow resume --project-root PATH --run-id UUID (--continue | --interrupt-id ID --decision approve|reject)`. Resume options are exclusive and both approval fields are required together. Document that `--mode comfyui` selects an offline stub path and does not change `NEMU_RENDER_BACKEND` handling. Add `nemu workflow --log-level DEBUG|INFO|WARNING|ERROR ...` with default INFO; avoid resolving provider settings in this subcommand. JSON status on stdout with exit `0` for valid service results, including negative terminal outcomes; callers check the `status` field. CLI validation (`invalid_data`, `not_found`, and `workflow_conflict`) exits `2`; `workflow_busy`, `storage_error`, and unexpected interrupted invocation exit `1`. CLI errors go to stderr with a fixed code/message and no JSON status on stdout.
4. Propagate the sanitized `WorkflowInterruptedError` from Task 4; map other unexpected invocation failures to the same fixed safe code/message and ask the caller to inspect status. Translate saver SQLite failures to `storage_error` before the general fallback. Preserve the original persisted state and never auto-invoke again. Extend `logging.py` allowlist with `run_id`, `stage`, `artifact_id`, `status`, `retries_remaining`, and `mode` only where needed, reusing existing contextual keys. Emit INFO `workflow_started`, `workflow_paused`, `workflow_resumed`, and `workflow_finished`; DEBUG stage/edge events and bounded inspection; WARNING busy/conflict; ERROR on unexpected interruption and storage failure. No raw state, token, decision payload, document text, URLs, paths, traceback, environment or backend input/output. History contains only projected checkpoint IDs, sanitized stage names and status.

**Requirement evidence:** Original Request §§1, 3 and 7–8; `docs/architecture.md` package boundaries and error conventions. This service is the reusable Core interface for a future transport adapter; `docs/krita-contract.md` and its v1 read-only HTTP boundary are unchanged.

**Tests and acceptance:** `tests/test_workflow_runtime.py` covers duplicate identical start, conflicting selectors, unknown/other-root thread, registered-without-checkpoint with and without committed receipts, stale/wrong/malformed and duplicate approval, terminal resume refusal, status/history bounds, gate contention, sanitized service errors, and the shipped assembly selecting only offline stubs. Add an isolated test with inherited tracing enabled and a fake API key; use a tracer-constructor tripwire plus disabled sockets to prove start/status/resume attach no network tracer. `tests/test_cli.py` covers both installed and module entry points including a start/status/resume round trip, exact stdout/stderr/exit behavior, default offline behavior, and unchanged `config-check`. `tests/test_logging.py` checks new allowlisted keys and redaction; `tests/test_boundaries.py` covers the import edge.

**Verification:** `python -m pytest -q tests/test_workflow_runtime.py tests/test_cli.py tests/test_logging.py tests/test_boundaries.py`. Expect identical DTO meaning across callers and strictly one accepted decision for a waiting run.

## Task 6: Prove process restart and document the runtime

1. In `tests/support.py`, reuse the real v2 fixture binding/publication sequence from `tests/test_project_fixture.py` without weakening its original assertions. For restart tests, materialize `tests/fixtures/example-project-v2` into a temporary workspace and publish using the real verifier. Use fixed fixture run IDs, copy a small `.kra` sentinel as in the fixture tests, and record revision head, v2 document/sidecar bytes, and artist file bytes. No live LLM or ComfyUI, network, sleeps, time-dependent decisions or model downloads.
2. In `tests/test_workflow_restart.py`, use `sys.executable` subprocesses and one project root: A starts and pauses on concept approval; B obtains status and verifies the same interrupt/artifact IDs; C approves and completes; D reads the terminal thread and verifies it cannot be resumed. Record concept producer invocation in a test-only counter or marker via injected producers; assert one concept effect total and no new producer call during pause/reopen. Add test for deliberate rejection after restart; assert no direction/render/export receipt.
   Add a second approval fault case: monkeypatch the approval node's imported `interrupt` in the child with a wrapper that delegates to the actual API, then calls `os._exit(75)` immediately after it returns the submitted decision. The first pause must still come from the real API. On reopen, assert the original interrupt ID, no new concept or downstream receipt, and refusal of `--continue`. Submit a new explicit decision for the same ID and assert the expected branch. The plan-time probe reproduced this window on the selected saver.
3. Test real process loss between an effect commit and the next checkpoint. In a subprocess inject an effect-store wrapper whose `put` delegates to the real SQLite effect commit and then calls `os._exit(73)` for the chosen stage (`render` in visual stub mode); use a test-only producer counter and wait for the explicit exit code. Open a fresh process, assert `recoverable` and the immutable render receipt; issue explicit `--continue` and assert completion with the same render artifact ID, same payload/digest, exactly one receipt, and no second producer call or revision/head/artist changes. Add a before-commit kill variant: construct the repository with a test SQLite connection factory subclass whose `commit()` calls `os._exit(74)` just for the marked render insertion before calling the real commit. Assert rollback and safe pure recomputation with one committed receipt. Checkpoint and effect files stay in project-local temp storage and fault hooks stay in tests. Follow with a concurrent-resume test using subprocess pipes/events to hold/release the gate without sleep; admit at most one decision and never duplicate downstream artifacts.
4. Via `/aif-docs`, add `docs/workflow-runtime.md` and link it in `README.md`. Include both transition diagrams from Phase 2, mode/approval table, exact dependency and smoke-tested version matrix, JSON request/status examples, `--history` and local DEBUG use, explicit approval vs continue examples, file ownership, and process-crash recovery policy. Explain that chapter runs ignore inherited remote tracing and that a still-active interrupt after a crash needs a fresh decision. Document backup of the project and all runtime databases by stopping writers or snapshotting atomically (including any WAL state), no power-loss/network-filesystem guarantee, and no future DB/checkpoint migrations without a reader/compatibility plan. Mark `docs/architecture.md` as v1-03 and update the historical ADR with a dated extension: still synchronous in-process, now with persistent chapter threads; the separately loaded status graph remains ephemeral. Keep `docs/krita-contract.md` authoritative for the future HTTP surface.

**Requirement evidence:** Original Request §§3–5, 7–8 and Acceptance; Phase 2 recovery table; `tests/test_project_fixture.py` real v2 publication and artist sentinel. The narrow before/after-commit fault tests prove restart semantics at the boundary where normal exception tests cannot.

**Errors/logging:** Capture subprocess stderr and assert no secrets, private paths or raw errors; correlate using stable run/stage/artifact IDs. Docs distinguish a held gate, a terminal failure, pending crash recovery and a human interrupt; instruct readers to inspect first rather than reuse a decision blindly.

**Tests and acceptance:** Fresh-process pause/status/approval and crash recovery complete offline; after the post-commit kill the existing effect is reused unchanged, after the pre-commit kill only one successful receipt exists, terminal runs refuse resume, and v1-02 publication and `.kra` bytes are unchanged. Version matrix records actual Python 3.12 and 3.13 runs; flag any environment not exercised rather than claim support from inference.

**Verification:** `python -m pytest -q tests/test_workflow_restart.py tests/test_project_fixture.py`, then `python -m pip check`, `python -m pytest -q`, `python -m ruff check .`, `python -m ruff format --check .`, and `python -m mypy src/nemu_graph`. Expect all available gates to pass and the operator docs to match the exercised commands.

## Phase Risks and Mitigations

- Reopening a connection in one process cannot prove lock release or durability after abrupt death; use real subprocess termination and a separate continuation process.
- A service response may be lost after a decision is applied; status is authoritative, stale approval is rejected, and no effects are repeated.

## Phase Completion Checklist

- Tasks 5–6 meet their acceptance criteria, including the mandatory docs checkpoint.
- Update only the [v1-03-langgraph-workflow-runtime index](index.md) progress checkboxes.
