# Phase 2: Durable review state and LangGraph resume

Plan: [v1-12-review-incremental-revision](index.md)  
Tasks: 3–4  
Depends on: Phase 1, Tasks 1–2.

## Objective

Persist version-bound decisions and resume the exact review thread after restart, with one authoritative acceptance transaction and a crash-safe bridge to the existing concept review.

## Current-Code Evidence

| Path | Symbols | Why it matters |
|---|---|---|
| `src/nemu_graph/repositories/sqlite.py` | `SQLiteProjectStore._connect`, `_commit_project`, `_insert_and_advance` | Creative head writers already serialize in `state.sqlite3`; checking head in a different DB cannot prevent a race. |
| `src/nemu_graph/workflows/workflow_runtime.py` | `LangGraphWorkflowRunService.resume`, `concept_decide`, `_resume_concept_interrupt` | Exact interrupt routing, status projection and concept decision recovery already exist. |
| `src/nemu_graph/workflows/concept_workflow.py` | `_ConceptNodes.review`, `build_concept_graph` | v1-07 already supports an exact, bounded approval/rejection/revision loop. |
| `src/nemu_graph/workflows/checkpoints.py`, `src/nemu_graph/repositories/workflow_sqlite.py` | `make_checkpointer`, `WorkflowRuntimeRepository.open`, `_has_any_progress` | Reuse the official saver and current per-project workflow write gate; guard against missing checkpoint storage after progress. |

## Files to Change

| Path | Action | Responsibility |
|---|---|---|
| `src/nemu_graph/services/ports.py` | Modify | Review storage, candidate and stage port contracts. |
| `src/nemu_graph/repositories/revision_reviews.py`, `src/nemu_graph/repositories/sqlite.py` | Create / modify | Versioned review ledger, CAS and verified reuse through the existing project database connection. |
| `src/nemu_graph/repositories/workflow_sqlite.py` | Modify | Include review-ledger progress when deciding whether a missing checkpoint DB can be initialized. |
| `src/nemu_graph/workflows/incremental_review.py`, `src/nemu_graph/services/revision_review_runs.py` | Create | Opt-in LangGraph and transport-neutral run/status/decision boundary. |
| `src/nemu_graph/transport/workflow_runtime.py` | Modify | Assemble project store, workflow gate/saver and injected review service. |
| `tests/test_revision_review_store.py`, `tests/test_incremental_review_resume.py` | Create | Crash/race, old-workspace and restart/replay coverage. |

## Task 3: Persist review records and guard acceptance

### Intent and evidence

Implement manifest R1–R4 and C1: the persisted draft/review timeline and the write authority must remain consistent across restart, retries and a concurrent creative-head update.

### Implementation steps and contracts

1. In `services/ports.py` declare a `RevisionReviewStore` port over typed records and refs. Implement it with a repository helper using the same `SQLiteProjectStore` connection/transaction path as creative publication. On explicit review start, install additive `revision_review_*` tables and a singleton review schema version `1`, under `BEGIN IMMEDIATE`; keep existing `PRAGMA user_version` and schemas intact. Read-only inspection on pre-v1-12 projects reports no review record, never initializes tables; unrecognized review schema fails closed.
2. Persist run (thread ID, graph/schema binding, request digest, requester, target, creative head, accepted incremental parent, baseline ref, retry limits), round (review ID, candidate ID/digest, status), decisions (unique decision UUID, command digest, actor, normalized intent ref, expected versions, action, outcome, retry accounting), stage receipts (node/cache identities, verified refs and bounded counters), and accepted incremental pointer per chapter. Maintain a stable `revision_id` per candidate distinct from a creative revision ID; make it replay-stable from run + round + canonical input digest. Record the exact creative and incremental parents. The first accepted pointer may be absent. Keep old rounds, candidates and accepted manifests immutable; retain rejected candidate refs only as historical records.
3. In one `BEGIN IMMEDIATE` state DB transaction, compare creative head, accepted chapter pointer, active round/candidate/digest and expected artist version (creative head and pinned overlay generation). Then update only the accepted incremental pointer, record decision outcome and close the round. An approval checks all published members before the transaction; content-addressed, immutable members and verified receipts are prerequisites. Rejection never updates the accepted pointer. A stale decision or duplicate UUID with different canonical bytes cannot mutate progress or the accepted pointer. Check an identical committed decision before testing current head and return its recorded outcome without reapplying it.
4. Journal each decision as validated intent before sending it to LangGraph; record the expected active interrupt ID separately. In the graph, `Command(resume=...)` sends only the decision ID. Consume effects idempotently by run/round/key; finalize accept and its decision outcome together; on restart project status from saver plus ledger. If an outcome exists but a checkpoint write was lost, drive the pending graph using the journaled decision ID and return the existing outcome. If intent exists but no outcome, resume only its recorded interrupt or continue its already-started transition. External operations with unknown delivery stay pending reconciliation and are never repeated to repair the journal. Use the existing workflow gate before the state DB; keep state transactions short and never hold them across provider/renderer calls.
5. Extend the repository-wide `_has_any_progress` check with a read-only probe of review-ledger progress, through the existing project connection boundary. Apply the same invariant per review thread: a registration alone may bootstrap a thread; a prepared candidate/stage receipt, recorded interrupt, decision intent or result may not. If the saver database or that thread is missing after progress, fail closed with `storage_error`, including when a legacy command opens the shared saver. Distinguish a lost latest checkpoint write with an intact earlier checkpoint (recoverable by journal replay) from deleted checkpoint history (no automatic re-creation).
6. Enforce one immutable intent per `(run_id, round)` as well as unique `decision_id`; include interrupt ID in replay identity. Allocate each successor round once, recording the reviewed candidate/digest as its materialization parent and the original accepted incremental revision as its CAS parent. Atomically record the `revise` intent's successor allocation with its outcome, so a restarted materializer resumes the same successor. A subsequent revise layers its typed edit over the immediately preceding candidate, never the original baseline. Round 0 seals the verified baseline selection (reuse its verified members or assemble missing previews locally); it cannot silently change selected generation or manual overlays.
7. Add versioned generation execution rows in the review ledger before Phase 3: definition keyed by `(review run, round, logical page, stage)` with a unique effect key; immutable provider binding and request/spec digests; attempts keyed by `(effect key, ordinal)`; completed normalized results/cache entries and structured validator findings. Expose the existing gateway storage protocol through a review adapter backed by these rows. Do not pass review units to legacy `_validate_unit_scope`: that validator requires a registered legacy recipe and a legacy page slot, and the existing tables cannot represent multiple rounds with the same page slot. Keep its scope checks and legacy rows unchanged. Under the shared workflow gate, count recent attempts across legacy and review ledgers for the same provider admission policy so the new ledger does not bypass quota; finish/replay by the same effect key. Reserve each retry attempt and its one credit atomically in the review ledger before dispatch; reuse that ordinal on recovery and treat a reservation with unknown delivery as ambiguous.

### Error handling and logging

Return `workflow_conflict` for changed CAS inputs or differing replay, `workflow_busy` for the existing gate timeout and `storage_error` for malformed or incompatible persisted metadata. Log `revision_decision_recorded`/`revision_candidate_accepted` INFO and `revision_write_conflict` WARN with run/revision IDs, operation, disposition and safe error code. Never log intent data or arbitrary SQL errors.

### Tests

`tests/test_revision_review_store.py`: real SQLite from `tests/fixtures/example-project-v2`, additive initialization and repeated open, old workspace read behavior, interrupted schema create, two effective writers (including a `SQLiteProjectStore` head writer), parent/artist CAS and idempotent replay before and after head moves. Reject a second intent under a different decision ID for a reserved round; allow the same page to generate in two rounds without overwriting attempts; verify combined legacy/review admission counters. Inject failures after intent, before commit, after commit before checkpoint and between immutable staging and ledger registration.

### Acceptance criteria and verification

`v1-12-review-incremental-revision` publishes at most one accepted candidate per winning expected parent and makes repeat decisions durable without replaying effects. Run `python -m pytest -q tests/test_revision_review_store.py tests/test_boundaries.py`; migration, crash and concurrent-writer assertions pass.

## Task 4: Implement resumable review threads

### Intent and evidence

Implement manifest R1–R4 with `docs/workflow-runtime.md` and the exact concept command in `docs/krita-contract.md`. Reuse LangGraph only; the dependency DAG declares materialization requirements, not a second orchestration engine.

### Implementation steps and contracts

1. Add `build_incremental_review_graph` to `workflows/incremental_review.py`: `prepare → materialize → preview_ready → review → apply_decision`, with `revise` routing through materialization to the next review round, `reject` terminal, and `approve` CAS then terminal. Represent stage execution as a LangGraph transition on the next unresolved node in stable order (Phase 3). Keep checkpoints v1, using only run/revision/node/round/ref IDs, statuses, safe codes and remaining credits. Create a separate graph binding and checkpoint thread ID equal to the registered review-run UUID; reject IDs already registered to classic/concept runs, and vice versa, under the shared gate. Preserve legacy graph/state shape.
2. Call `interrupt()` exactly once in the generic human review node, after all immutable preview members are verifiable. Keep the interrupt node replay-safe: no writes before the call; payload is the review ID, target/round, candidate ref and its digest, not creative data or notes. The service validates the current interrupt ID, envelope, expected head/parent and candidate, journals it, and resumes using an ID-keyed `Command(resume={interrupt_id: decision_id})`. Invoke with `durability="sync"` and tracing disabled, as in native concept review. `--continue` drives pending non-human work or aligns the checkpoint with an already-journaled exact human decision; it never answers an unanswered human gate. On a revise, do not expose a new human interrupt until the new preview seals; increment the round once and never reset the retry budget.
3. Keep concept/Visual Bible approve, reject, revise on `build_concept_graph` and `concept_decide`, with its native clipboard/file schema, persisted concept thread and exact entry/head checks. Add a read-side concept bridge in the review service: given the registered concept run and committed decision ID, verify native decision outcome and exact published active entry version/creative head, normalize audit/status refs without copying decision content, and diff prior/current approved slot pins using Phase 1. Reject/revise does not invalidate the active approved slot; an approval makes only linked projections stale. The next explicit incremental start may use the prior accepted manifest as provenance and the new current creative head as its CAS base; apply all verified changed approved-slot projections reaching the selected target closure and its dependents. Observe but do not execute the remaining stale nodes. Carry their old refs under a sorted `stale_nodes` list in the candidate/accepted manifest and expose them as historical-only in status; remove a stale marker only after the node is refreshed or proven semantically unchanged. Before any such new acceptance, status derives the stale set from the prior manifest's exact consulted pins and current head without mutating it. The run still previews downstream replacements for explicit approval.
4. Provide transport-neutral `start`, `status`, `continue_run`, `decide` and `preview` service operations; preserve one latest interrupt per thread, with terminal status and audit summaries available after process loss. On `continue_run`, reconcile the decision journal before driving a non-human pending transition. A `status` read must not advance the graph or regenerate anything. Have the transport provide the same gate/saver lifetime used by the chapter runtime; attach the zero-provider fixture stage port for this phase.

### Error handling and logging

Reject missing active interrupt/terminal state with `workflow_conflict`, use `not_found` for unknown run IDs, and fail closed on nonmatching checkpoint identity. Log `revision_review_interrupted`, `revision_review_resumed`, and `revision_review_terminal` with run, round, status, revision and remaining retries; debug recovery paths use a fixed disposition and no intent or interrupt payload.

### Tests

`tests/test_incremental_review_resume.py`: fresh service after interrupt for panel/page/scene; wrong ID or thread, two successive revisions, replay after terminal, status-only no effects, stale callback and stale concept entry, native review contract compatibility, crash between decision and checkpoint, and deleted saver or missing thread after progress. Simulate process restart with new saver connections and reuse the recovery cases in `tests/test_concept_workflow.py` and `tests/test_workflow_checkpoints.py` as precedents; Phase 4 adds subprocess CLI coverage.

### Acceptance criteria and verification

`v1-12-review-incremental-revision` resumes the same persisted thread exactly once for each accepted command, exposes distinct rounds, and preserves the v1-07 concept authority. Run `python -m pytest -q tests/test_incremental_review_resume.py tests/test_revision_review_store.py`; resume and native bridge coverage pass.

## Phase risks and completion

The saver and project ledger cannot share a commit: journal intent before driving the graph and make all outcomes independently replayable. Run both verification commands and update only Tasks 3–4 in the [manifest](index.md).
