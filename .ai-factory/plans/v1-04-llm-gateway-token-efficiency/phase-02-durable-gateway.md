# Phase 2: Durable generation and bounded retries

Plan: [v1-04-llm-gateway-token-efficiency](index.md)

Tasks: 3–4

Depends on: Phase 1 / Tasks 1–2 and [`v1-03`](../v1-03-langgraph-workflow-runtime/index.md).

## Objective

Record each possible paid effect before dispatch and commit typed result and accounting atomically. Recovery must either replay verified output, continue a definitively retryable stage within its original budget, or stop.

## Current-Code Evidence

| Path | Symbols | Why it matters |
| --- | --- | --- |
| `src/nemu_graph/services/workflow_effects.py` | `GenerationStore`, `AttemptRecord`, `GenerationBinding`, `canonical_json_bytes` | Transport-neutral storage contracts and canonical receipt bytes. |
| `src/nemu_graph/repositories/workflow_sqlite.py` | `WorkflowRuntimeRepository.open`, run store registration, generation store `reserve_attempt`, `commit_generation` | Project gate, schema migration and durable generation writes. |
| `src/nemu_graph/services/generation_gateway.py` | `compute_cache_key`, `StructuredGenerationGateway.generate`, `recover`, `_admit`, `_deadline` | Cache, retry and provider dispatch decisions. |
| `tests/test_workflow_effects.py`, `tests/test_generation_gateway.py` | golden v1 key, atomic rollback, terminal/cache replay | Independent compatibility and failure evidence. |

## Files to Change

| Path | Action | Required change |
| --- | --- | --- |
| `src/nemu_graph/services/workflow_effects.py`, `src/nemu_graph/services/workflow_runs.py`, `src/nemu_graph/repositories/workflow_sqlite.py` | Modify | Atomic registration, additive migration, stage clock, attempt admission and integrity. |
| `src/nemu_graph/services/generation_gateway.py`, `src/nemu_graph/domain/execution.py` | Modify | Use persisted stage budget and cancel-aware waits; keep no-resend boundaries. |
| `tests/test_workflow_effects.py`, `tests/test_workflow_runtime.py`, `tests/test_generation_gateway.py` | Extend | Real SQLite transition and migration checks; fake clocks and fixture transport. |

## Task 3: Make registration, stage progress and reservations durable

### Intent

Make state transitions survive a crash or concurrent access without granting a second dispatch or silently repairing lost checkpoint history.

### Implementation Steps

1. Preserve atomic structured run registration and binding (corrected during conversion). Pin generation mode, source kind, exact content digest, and non-secret policy/backend fingerprint. Store no source path or credential. Add a binding for fresh offline registrations so they are distinguishable from historical absence.
2. Retain the version 3 stage-start table keyed by `effect_key` with `run_id`, stage and UTC start/expiry. Its row precedes the first admission wait on a miss. Use the latest durable stage/attempt observation to detect rollback; extend verification to corrupt timestamps and schemas. Migrate additively under the project gate only for opted-in writers. Check layout, project/saver identity and missing-saver conditions before migration or saver creation. Keep v1 and v2 readable; separate effects DB `user_version` from hashed `EFFECT_SCHEMA_VERSION`.
3. Check request and estimated-input-plus-output reservation limits in the same `BEGIN IMMEDIATE` transaction that appends `(effect_key, attempt_number)`. Use current rolling-minute reservations and the original stage expiry; return the earliest eligible time without creating an intent if full. Enforce contiguous ordinals, one open intent, immutable reservation fields, valid times/costs/states and exact retry predecessor. Bind request digest and non-secret endpoint/model identity to the intent. Do not hold a DB transaction across IO.
4. Preserve `commit_generation(attempt, cache, result)` as one transaction (implemented during conversion). Cache hits atomically associate an already verified immutable cache payload and measured lookup timing with a fresh run-stage result; the stage receipt is committed separately by the existing writer. Read older split-commit result/intent records conservatively: do not invent usage or resend.
5. Check stage-start, intents, results and receipts for run-scoped progress and for shared saver loss; a shared cache row alone does not require a checkpoint. An absent saver with any progressed run fails before migration or creation. An absent thread in a valid saver bootstraps only for a registration with no progress.

### Required Interfaces and Contracts

- `GenerationStore` is the only generation storage seam; the repository owns SQL. Dispatch reservation is project-wide, includes all attempts including repairs, and excludes cache hits. Default limits: six requests and 30,720 reserved tokens per rolling minute.
- The result association carries output digest and schema/contract identity through its cache record; attempt finalization persists classification, variant, retry reason/credits, outcome timestamps and safe `not_before`. Cache/association/usage become visible together for a successful send.

### Requirement Evidence

`.ai-factory/RULES.md` → effect identity and idempotence; `docs/workflow-runtime.md` → Restart and recovery policy, External side effects and Version matrix. Check registration-only versus durable progress, older schemas, corrupt storage, and crash before versus after transactional visibility.

### Error Handling and Logging

Return fixed `storage_error` for corrupt state, impossible transitions or unknown versions. DEBUG safe transition names, INFO successful migration, ERROR fixed storage code; no row payload, paths or secret policy data.

### Tests

Retain `test_effect_key_matches_a_golden_v1_digest` and `test_generation_success_rolls_back_when_accounting_cannot_commit`. Add failed atomic registration, concurrent reservation at the limit, invalid ordinal/timestamp/cost and conflicting finalization, and missing saver/thread for stage-start-only, intent-only, result-only and receipt states, plus cache-only bootstrap. Use a prior-layout v1 database for compatibility.

### Acceptance Criteria

Registration and binding appear together; admissions can never overbook; the missing-saver case leaves storage unchanged; success exposes no half-committed accounting or cache row.

### Verification

`python -m pytest -q tests/test_workflow_effects.py tests/test_workflow_runtime.py` passes, including the durable rollback test.

## Task 4: Enforce cache identity, original deadlines and replay policy

### Intent

Deliver typed output with bounded repairs and project-local reuse while preventing resends after an uncertain or terminal attempt.

### Implementation Steps

1. Compute the project-local cache key from canonical UTF-8 JSON: namespace, stage, project/chapter/pinned revision, selected source identities/digests, typed upstream body digests (no run envelope), primary prompt digest, repair and schema versions, backend/normalized endpoint hash, model/effective options and output ceiling. Exclude pricing/observation data. Keep the run-specific effect key separate (Task 5).
2. Recover a verified same-run association before live inputs. Validate run, stage, cache version/digest and Pydantic body; reconstruct the canonical run-scoped envelope exactly, including original disposition. Validate full envelope bytes using the receipt encoder before any new cache association or paid success. Treat corrupt cache as `storage_error` with no paid refill. Evaluate unresolved/terminal attempts before shared-cache reuse; never mask an unresolved intent with another run's result.
3. Preserve the pre-admission stage-start expiry when reconstructing the lesser of the persisted expiry and caller deadline; reject unusable timestamps and detected rollback. Preserve cancellable admission and throttle waits, rolling-reservation eligibility timing, and effective deadline propagation. Use monotonic time for active waits and IO and recheck before reserving or sending.
4. Only `invalid` and trusted `rate_limited` finalized outcomes can authorize a subsequent attempt. One initial attempt plus at most one repair and one throttle retry by default; credits can be zero. A repair sends the original context plus a fixed validation class, never the prior reply. A throttle retry uses the same primary/repair variant and request digest. Replayed intents and finalized ambiguous/terminal outcomes must never dispatch (guard added during conversion). Check cancellation before admission/send, after response, and before successful commit: proven no send finalizes as local cancellation; possible send without committed success is ambiguous. Receipt/result commit is authoritative after interruption.
5. Persist provider-supplied counts independently, measured attempt latency, ceilings, and decimal USD estimate using prices at the time of the attempt. Compute costs only where the needed counts and prices are known; preserve sub-microdollar positive charges. Preserve reported counts above ceilings and emit a safe budget warning. Cache hits have zero incremental cost; replay keeps the original accounting.

### Required Interfaces and Contracts

- `StructuredGenerationGateway.generate(context, execution) -> StructuredOutcome` uses a typed `StageSpec` and validated `BaseModel` output. Its `recover(context)` works without live stage input, provider settings or credential.
- A receipt uses existing canonical newline-terminated bytes with a 64 KiB ceiling; durable records must never contain raw responses, prompts, credentials or exception text.

### Requirement Evidence

Original Request; `.ai-factory/RULES.md` → prohibit ambiguous resend; `docs/workflow-runtime.md` → Cache, receipts, and restart. Verify miss, hit, result-before-receipt, terminal-after-ledger, trusted 429, invalid answer, cancellation and unknown usage.

### Error Handling and Logging

Return safe fixed `NemuError` classifications and avoid `RetryableStageError` for a possible external send. DEBUG ordinal, budget and cache status; INFO completion/reuse; WARNING safe failure and over-ceiling classification.

### Tests

Use `tests/test_generation_gateway.py` with advancing injected clocks and `FixtureLLMProvider`. Cover deadline across I/O, rollback, interruption during admission/`Retry-After`, running out of original time after restart, retry of a previously throttled repair, terminal outcomes with spare credits and valid shared cache, cache input mutations, exact-limit receipt including its final newline, cancel-before/after-commit, partial/zero usage, and precise prices.

### Acceptance Criteria

Equivalent distinct runs can reuse verified results; result replay recreates the exact envelope and billing identity; no indefinite wait, deadline extension, or ambiguous/terminal resend is possible.

### Verification

`python -m pytest -q tests/test_generation_gateway.py tests/test_workflow_effects.py` passes with zero network requests.

## Phase Risks and Mitigations

- The old v2 DB could contain split-commit rows. Preserve observable legacy data without inventing charge metadata or replaying an unresolved effect.
- A wall-clock discontinuity can extend a resumed budget. Validate persisted times and combine reconstructed expiry with a monotonic cap.

## Phase Completion Checklist

- Both tasks pass rollback, replay, admission and compatibility checks.
- Update Task 3 and Task 4 only in `index.md`.
