# Phase 2: Effect safety and StateGraph

Plan: [v1-03-langgraph-workflow-runtime](index.md)  
Tasks: 3–4  
Depends on: [Phase 1](phase-01-runtime-foundation.md), Tasks 1–2

## Objective

Commit deterministic effects outside graph checkpoints, then build the complete injected stub graph with guarded optional and failure branches.

## Current-Code Evidence

| Path | Existing contract |
|---|---|
| `src/nemu_graph/repositories/workspace.py`, `src/nemu_graph/repositories/filesystem.py` | Storage paths are explicit, canonical and checked for static symlinks; existing artifact `put` allocates fresh IDs and cannot by itself be replayed safely. |
| `src/nemu_graph/repositories/sqlite.py` | Publication commits do head CAS with immutable revision IDs; `load_project_revision` verifies the bundle and normalizes legacy data in memory. |
| `src/nemu_graph/services/ports.py` | `ProjectStore`, `RenderBackend` and `LLMProvider` are synchronous ports. Neither provider port supplies an idempotency/reconciliation guarantee. |
| `src/nemu_graph/domain/revision_bundle.py` | Workflow approval is separate from persisted, page/panel-targeted `ReviewDecision`. |
| `tests/test_project_fixture.py` | `_bind_assets`, `_bind_editor` and `_publish` build a real verifier-backed copy of the checked-in v2 fixture. `_historical_v1_state` constructs a legacy project. |

## Files to Change

| Path | Action |
|---|---|
| `src/nemu_graph/services/workflow_effects.py` | New: repository and stub effect contracts, deterministic identity and encoding. |
| `src/nemu_graph/repositories/workflow_sqlite.py` | New: project-scoped connection lifecycle, serialization gate, run input registry and atomic stub artifacts. |
| `src/nemu_graph/workflows/chapter_workflow.py` | New: `build_chapter_graph` and explicit transitions. |
| `src/nemu_graph/workflows/workflow_nodes.py` | New: stage registry, node wrappers and offline deterministic producers. |
| `src/nemu_graph/errors.py` | Task 4: add `WorkflowInterruptedError` with a fixed safe message and code. |
| `tests/test_boundaries.py`, `docs/architecture.md` | Task 3: permit and document the narrow repository import of `services.workflow_effects`. Preserve the provider restriction. |
| `tests/test_workflow_effects.py`, `tests/test_chapter_workflow.py` | New: effect durability, graph edges, mode and failure coverage. |

## Task 3: Guard local effects and specify external recovery

1. Define `WorkflowRunStore` (`get(run_id) -> StartWorkflow | None`, `register(request) -> None`) and `WorkflowEffectStore` (`get_by_key(effect_key) -> EffectReceipt | None`, `get_by_artifact(run_id, revision_id, artifact_id) -> EffectReceipt`, `put(receipt) -> EffectReceipt`, `has_receipts(run_id) -> bool`) in `services/workflow_effects.py`. Re-export `StartWorkflow` there for the repository to construct on read. Update the `repositories` entry in `tests/test_boundaries.py::ALLOWED` and `docs/architecture.md` in this task to allow exactly `services.workflow_effects` in addition to the existing ports. Store immutable run inputs and completed effects under the selected root in `.nemu/workflow-effects.sqlite3` (`PRAGMA user_version=1`); put official saver data in `.nemu/workflow-checkpoints.sqlite3`. Leave `.nemu/state.sqlite3` at its existing version. The registry row consists of the run ID plus validated `StartWorkflow` data (including graph schema/contract version); it has no progress, next-node, approval, retry or completion flags. In the effect table, store `effect_key` (PK), `artifact_id` (unique), `run_id`, `revision_id`, `stage`, `payload_sha256` and `payload` (bounded canonical JSON bytes, up to 64 KiB). A committed row is both the stub artifact and its receipt; there is no dual-write window for stubs. Require known run and matching bindings; use `BEGIN IMMEDIATE` and commit with `Connection.commit()`, re-read an existing row rather than replace it, and reject a conflicting ID, digest or payload. Reads verify digest and identity before returning a receipt; verification failures and missing required upstream receipts fail closed. `has_receipts` is an existence check for inconsistent storage, never a source of workflow progress.
2. In `repositories/workflow_sqlite.py`, guard all run operations with `.nemu/workflow-gate.sqlite3`: acquire `BEGIN IMMEDIATE` with a two-second busy timeout and hold the gate connection until the status read or synchronous invoke is finished. Map gate contention to `workflow_busy`. Use separate checkpoint and effect connections (five-second busy timeout, `check_same_thread=False`, graph serial per project; effect queries must not overlap on one connection). Always close in `finally`; process exit releases the gate automatically. Reuse `repositories.workspace.owned_path` for all database and SQLite auxiliary paths. Start creates the gate first, installs the effects schema next in one transaction, then initializes the saver via a public read before registering any run. Status/resume use existing databases, allow SQLite locking/WAL housekeeping, and never bootstrap a project or unknown run. Under the gate, apply these rules:

   | Runtime storage on disk | Start | Status/resume |
   |---|---|---|
   | No files, or gate only | Complete bootstrap | `not_found` |
   | Gate plus effects, no checkpoint database | Initialize the saver only if the registry is empty | `not_found` for an empty registry; otherwise `storage_error` |
   | All three files | Validate existing storage; permit initial saver setup only if the registry is empty | Use existing storage; a registered run with missing/zero-length checkpoint data or unreadable storage gets `storage_error` |
   | Checkpoint database without effects, or effects/checkpoints without gate | `storage_error` | `storage_error` |

   An empty effects file left before its first schema commit may be initialized by start only with no checkpoint database. When creating the checkpoint file, set SQLite `PRAGMA application_id=0x4E475743` before the first saver use; verify it before opening an existing nonempty file. This validates file identity without reading saver tables. Never interpret a nonempty invalid database or an unsupported schema as unfinished bootstrap. Do not recreate a missing gate when other runtime files survive. Concurrently opened projects remain independent.
3. Define logical stage identity as `(project_id, chapter_id, revision_id, run_id, stage, stage_contract_version=1)`. Compute `effect_key` as SHA-256 of canonical JSON of this tuple plus mode/flags, `storyboard_sha256` from the pinned manifest, and the ordered upstream artifact IDs/digests. Exclude attempt number, time, mutable paths and mutable head. Derive stable `artifact_id` as `uuid5(NAMESPACE_URL, "urn:nemu-graph:workflow-effect:" + effect_key)`. `load` is validation-only and has no effect row; each producer stage records one receipt. Before computation, check the key and return the committed pointer on a verified hit. On miss, read only declared inputs, compute without IO or nondeterminism, and atomically commit the receipt/payload. Store no project file refs in the checkpoint beyond artifact ID and pinned revision ID. On replay after receipt commit but before checkpoint, the node returns the recorded ref and does not invoke the producer again. If the process dies before commit, recomputation is safe and uses the identical key. Verify the pinned revision again before any continuation; never follow moving head.
4. Keep the built-in graph stub-only. The injected render producer returns a deterministic marker inside the local receipt transaction flow and never calls `RenderBackend` or ComfyUI. Document the required future external adapter boundary before any real image node may be registered:
   - Commit a unique dispatch intent with the same stable task key and immutable request/expected result identity **before** dispatch; reserve a stable backend idempotency key/reconciliation handle, if the backend contract supplies one. Do not wrap remote calls in a SQLite transaction. Record backend job ID against the intent when known.
   - After death before dispatch, an untouched stage with no intent can start normally. An intent without recorded result/job is ambiguous, including death immediately before the send; only reconcile by supported key, or resend the same key when the backend explicitly guarantees deduplication. A known job is queried by ID, never resubmitted blindly. Without that contract, require explicit operator reconciliation and preserve the blocked record; budget/approval cannot authorize an ambiguous resend. No exactly-once claim for provider work.
   - Stage actual bytes under a deterministic immutable ID, same-directory exclusive publication with digest verification before reusing any staged bytes or receipt. Pin revision ID, expected head and payload before any future publication; after commit but before a receipt, recover by exact committed replay through the existing revision API, never by reading latest head or inferring publication from files. An orphan can be completed only while its original expected head matches; conflict requires explicit rebase/new ID. Do not implement a live dispatch adapter, provider-side deduplication, media storage or revision publication here.

**Requirement evidence:** Original Request §§4–5; `docs/architecture.md` → Publication protocol / Local filesystem assumptions; `services/ports.py` provider methods. The local receipt design accounts for the narrower existing publication CAS and leaves provider ambiguity fail-closed.

**Errors/logging:** Use DEBUG `workflow_effect_committed` / `workflow_effect_reused` with stage, run ID and artifact ID; WARN `workflow_busy`; ERROR `workflow_storage_failed` with a safe error code. No SQL, BLOBs, digests, absolute paths or raw exceptions. Store conflicts, damaged payloads and unsupported versions are non-retryable storage failures unless the stage explicitly classifies and returns a safe retry result.

**Tests and acceptance:** `tests/test_workflow_effects.py`: stable key across attempts and reopened connections, different key per run and changed inputs, read-after-commit byte/digest integrity, no duplicate row/producer call, corruption/collision rejection, bootstrap table branches, gate contention/release, path and schema refusal, and no writes to `.nemu/state.sqlite3`. Assert rollback leaves no receipt before commit and a committed receipt survives reopen. Test shipped provider exclusion with the assembly in Task 5 and real process death in Task 6.

**Verification:** `python -m pytest -q tests/test_workflow_effects.py tests/test_project_persistence.py tests/test_boundaries.py`. Expect one logical receipt/artifact per effect, fail-closed conflicts and unchanged publication semantics.

## Task 4: Build the guarded injected stub graph

1. Define a `StubProducer` protocol and `StageDeps` in `workflow_nodes.py`. `StageDeps` supplies the run UUID (captured during assembly, not checkpointed), a `WorkflowProjectReader` port (`descriptor` and `load_project_revision` signatures matching `ProjectStore`), the effect store, and a validated producer registry for all artifact stages. Put the project reader protocol in `services/workflow_effects.py`. The producer receives the pinned chapter plus only the declared upstream stub payloads and returns a validated canonical JSON marker (stage, schema version, pinned IDs, and ordered upstream artifact IDs). `script_parse` stands in for parsing using the published chapter fixture; it neither looks up an implicit script file nor pretends to parse text. `concept` can run in either mode and produces metadata only. `compose`, `review` and `export` produce plan-status markers, never page files. `render` requires a stub slot when selected. Do not import concrete storage, integration, renderer or provider code in the graph definition.
2. In `chapter_workflow.py`, `build_chapter_graph(deps, checkpointer)` registers stable node names via an explicit node map and builds the following route with `START`, `END`, and typed `add_conditional_edges` destinations. Use a sequential graph with one conditional destination after each stage; do not attach competing unconditional edges to a guarded stage.

   ```mermaid
   flowchart TD
     Start([START]) --> load --> script_parse --> narrative_plan --> continuity
     continuity -- concept off --> direction
     continuity -- concept on --> concept
     concept -- approval off --> direction
     concept -- approval on --> concept_approval
     concept_approval -- interrupt until explicit approve --> direction
     concept_approval -- explicit reject --> Stop([END: rejected])
     direction --> layout
     layout -- structural --> compose
     layout -- comfyui stub --> render --> compose
     compose --> review --> export --> Done([END: completed])
   ```

   | Stage | Prerequisite artifact pointers |
   |---|---|
   | `load` | None; verify descriptor project ID, explicit published revision, and chapter membership via `load_project_revision`; use manifest digest in effect inputs. |
   | `script_parse` | None; read the validated pinned chapter after `load` is done. |
   | `narrative_plan`, `continuity`, `concept` | Respectively `script_parse`, `narrative_plan`, `continuity`. |
   | `concept_approval` | `concept`; never produces an artifact. |
   | `direction` | `continuity`, plus `concept` if selected; require approval `done` when requested. |
   | `layout`, `render` | Respectively `direction`, `layout`. |
   | `compose` | `layout`, plus `render` only in visual mode. |
   | `review`, `export` | Respectively `compose`, `review`. |

3. Wrap each ordinary stage with prerequisites, checked artifact lookup and Task 3 replay. Only explicit `RetryableStageError` from a side-effect-safe operation uses the budget. Mark `retry_pending` and decrement before the conditional self-edge; LangGraph sync durability persists both before reattempt. Without credit, mark stage/outcome failed with `retry_exhausted`. Other expected domain/storage failures terminate using sanitized stable codes. Translate any unexpected `Exception` from stage logic to `WorkflowInterruptedError` with a fixed message and `raise ... from None` before crossing into LangGraph; the runner persists node errors in pending writes even when state updates never commit. Apply the same sanitization to application validation before/after the approval call and to custom route predicates. Leave the `interrupt()` call itself outside those guards so its control exception is preserved. Never log the original exception. Guard errors (missing ref or forbidden transition) fail without effects. No model- or provider-driven loops.

   ```text
   Stage -> success -> guarded next edge (or completed END)
         -> known safe retry error + credit -> persist budget - 1 and retry_pending -> same stage
         -> known safe retry error + no credit -> failed END (retry_exhausted)
         -> known fatal / invariant error -> failed END
         -> unexpected exception / process loss -> latest durable state -> explicit continue
   ```

4. Implement `concept_approval` as a side-effect-free preamble plus exactly one `interrupt({"kind": "concept_approval", "concept": pointer})`. Validate returned decision after resume. On `approve`, mark stage `done`, then route to `direction`; on `reject`, mark stage and run `rejected`, then `END`. No receipt, notification, or write before the interrupt. Never wrap `interrupt()` in an error handler that captures LangGraph control flow. A crash during approval processing uses the current snapshot: if still interrupted, require the decision again for that ID; if only pending work remains, let explicit continuation proceed. The earlier `concept` artifact is already durable.

**Requirement evidence:** Original Request §§2–6 and route matrix in the [v1-03-langgraph-workflow-runtime index](index.md#requirements-reconciliation). All render and concept paths use the local effect boundary from Task 3.

**Errors/logging:** DEBUG `workflow_stage_enter`, `workflow_transition` with fixed stage names and status, WARN `workflow_stage_retry` and WARN `workflow_stage_failed` for expected errors, safe error code and budget only. Log pause/resume at the service boundary (Task 5) so approval node replay has no logging side effect. Unexpected crash leaves the last snapshot intact; do not persist raw exception or input to graph values, status, or logs.

**Tests and acceptance:** `tests/test_chapter_workflow.py`: parameterize the route matrix, assert exact visited stages plus concept/render receipt counts, verify approval pause/reject/approve behavior, absent refs halt before downstream effects, known failure prevents export, and retry `0`, `1`, and exhaustion never go negative. Run against a copy of the published v2 fixture; cover one historical v1 load and preserve its bytes. Fake counters prove no producer is called on a committed replay. Inspect checkpoint values and verify only the schema and bounded fields are present. Raise a fake producer exception containing a unique private sentinel; after reopen, assert pending task errors contain only the sanitized error (also inspect saver persistence in this test only), no sentinel reaches stderr, and explicit continuation can complete.

**Verification:** `python -m pytest -q tests/test_chapter_workflow.py tests/test_workflow_effects.py`. Expect deterministic branches and terminal results without sockets, real assets, or autonomous loops.

## Phase Risks and Mitigations

- SQLite cannot make a future external call atomic. Persist intent before dispatch and refuse automatic resend when success is ambiguous.
- Separate retry checkpoints from completed effects. Replay may re-enter a node, but it cannot repeat a committed producer effect.

## Phase Completion Checklist

- Tasks 3–4 meet their acceptance criteria and commands pass.
- Update only the [v1-03-langgraph-workflow-runtime index](index.md) progress checkboxes.
