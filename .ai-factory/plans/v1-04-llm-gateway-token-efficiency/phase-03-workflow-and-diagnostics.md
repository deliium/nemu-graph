# Phase 3: Workflow integration, diagnostics and compatibility

Plan: [v1-04-llm-gateway-token-efficiency](index.md)

Tasks: 5–7

Depends on: Phase 2 / Tasks 3–4.

## Objective

Run the structured stages through the normal chapter graph while preserving offline runs, explicit approval and read-only inspection.

## Current-Code Evidence

| Path | Symbols | Why it matters |
| --- | --- | --- |
| `src/nemu_graph/transport/workflow_runtime.py` | `open_workflow_service`, `_StructuredStageProducer`, `_LazyProvider` | Injects stages and defers provider access until dispatch. |
| `src/nemu_graph/workflows/workflow_nodes.py`, `src/nemu_graph/workflows/workflow_runtime.py` | `StageNodes._run_stage`, `_upstream_receipts`, `LangGraphWorkflowRunService` | Receipt lookup, graph restart, and read-only inspection seams. |
| `src/nemu_graph/services/generation_report.py`, `src/nemu_graph/cli.py` | `_stage_row`, `build_usage_report`, `_workflow`, `_FOLLOW_UP` | Stable usage projection and CLI diagnostics. |
| `tests/support.py`, `tests/test_workflow_restart.py` | `publish_example_project`, `test_structured_process_loss_after_result_commit_does_not_redispatch` | Real published fixture and subprocess recovery harness. |

## Files to Change

| Path | Action | Required change |
| --- | --- | --- |
| `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/workflows/workflow_runtime.py`, `src/nemu_graph/workflows/workflow_nodes.py`, `src/nemu_graph/workflows/workflow_state.py` | Modify | Inject structured dependencies and validate ordered receipts and exact identity on replay. |
| `src/nemu_graph/cli.py`, `src/nemu_graph/logging.py`, `src/nemu_graph/services/workflow_runs.py`, `src/nemu_graph/services/generation_report.py`, `.env.example` | Modify | Preserve public CLI, report durable measurements, redact inherited logging and error output. |
| `tests/test_chapter_workflow.py`, `tests/test_workflow_restart.py`, `tests/test_workflow_runtime.py`, `tests/test_cli.py`, `tests/test_logging.py`, `tests/test_generation_report.py`, `tests/support.py` | Extend | CLI, resume, privacy and historical compatibility integration. |
| `README.md`, `docs/workflow-runtime.md`, `docs/architecture.md` | Modify through docs checkpoint | Document contracts, operational recovery, safe errors and invocation examples. |

## Task 5: Bind structured stages to pinned durable workflow identities

### Intent

Keep the established graph and offline path while making newly written structured effects unambiguous.

### Implementation Steps

1. Continue through `open_workflow_service` → producers/`StageDeps` → `StageNodes`. Keep the `StateGraph` topology, concept interrupts, offline render selector, and separate project-status graph. Validate the pinned chapter in `load`; pass normalized direct upstream output between structured stages and only envelope pointers, codes and bounded metadata into checkpoints.
2. Preserve the versioned structured identity added during conversion. Binding version 3 adds the generation identity version and pinned source/policy identity to the v1-03 recipe for the three generation stages. Version 2 bindings retain the old structured identity, and offline/other stages retain the v1-03 key bytes. Verify old pending structured work through the normal entry point. Never fall back from a new key to blindly recomputing an old effect.
3. Check decoded upstream stage names, run/revision identity, exact ordered prerequisites and verified digests. Validate an existing structured receipt before marking its stage done. Resolve run-owned receipt, association and terminal/uncertain state before reopening the script or touching live settings. An unresolved explicit-script parse must verify the supplied exact bytes; the path can change if bytes match. Keep the current backend/endpoint/model drift guard before dispatch and test it on cold resume.
4. Enforce the missing-thread rule before graph bootstrap using Task 3's progress query. A committed result can be converted into the same receipt without source bytes, provider settings or credentials. Preserve the existing head, script and media bytes.

### Required Interfaces and Contracts

- Existing start/resume/status service entry points and checkpoint schema remain compatible; retain fixed `NemuError` codes. No adapter imports in the graph, one composition root, and no second scheduler.

### Requirement Evidence

Original Request; `.ai-factory/ARCHITECTURE.md` → dependency rules; `docs/adr/0001-standalone-core.md` → explicit opt-in; `docs/workflow-runtime.md` → Mode and approval matrix and Restart and recovery policy.

### Error Handling and Logging

Fail closed on wrong-stage/corrupt upstream or missing checkpoint history. DEBUG stage/edge and state code, INFO verified reuse, ERROR fixed safe terminal code. Disable inherited remote tracing on every invoke path.

### Tests

In chapter/restart tests, use two run IDs with shared cache, inject fresh process loss before intent, after intent/finalization, after result/cache-hit association and after receipt before checkpoint; prove exact ordered refs and dispatch counts. Exercise missing or changed scripts, policy drift, corrupt/wrong-stage prerequisite, absent thread/saver, credential-free replay and structured concept approval with offline rendering.

### Acceptance Criteria

Official workflow entry points preserve source data and legacy behavior; receipt recovery is exact and neither corrupt prerequisites nor possible external sends cause another dispatch.

### Verification

`python -m pytest -q tests/test_chapter_workflow.py tests/test_workflow_restart.py tests/test_workflow_runtime.py tests/test_boundaries.py` passes.

## Task 6: Expose read-only usage and actionable CLI outcomes

### Intent

Support explicit structured runs and provider-free diagnostics with truthful, stable accounting.

### Implementation Steps

1. Keep `nemu workflow start … --generation structured [--script-path scripts/chapter.txt] [--env-file PATH]` and `nemu workflow resume … --continue [--script-path scripts/chapter.txt] [--env-file PATH]`. Reject a script selector for offline start. Preserve approval resume, default offline, status fields and ordinary exit semantics.
2. Retain invocation-scoped main-thread SIGINT handling. Pass a thread-safe token through the workflow to the active wait/transport owner; block until cleanup and durable outcome handling finish and restore the prior handler. CLI interrupt exits `130`; independent status and usage still inspect state.
3. Produce `nemu workflow usage --project-root PATH --run-id UUID` from the read-only ledger with no settings, credentials, migration or writes. Return every stage in order; distinguish new `offline` from historical `null`. Keep `unavailable`, `not_started`, `cache_hit`, `completed`, `failed`, `unresolved`, and `in_progress`. Persist/expose actual lookup time and stage elapsed time separately from attempt/provider latency; historical missing timings stay null.
4. Preserve independent aggregation of token fields and cost (corrected during conversion). Emit null if a field has no complete total, with explicitly named known subtotal/completeness. Cross-run hit has no attempts or provider counts and USD `"0"`; recovered success retains the original disposition and charges. An unresolved intent has null latency, usage and cost and does not imply processing. Preserve observed zero as distinct from null.
5. Map fixed follow-up text for configuration/auth, rate limit, bad input/budget, exhausted output, timeout/cancel and ambiguity. Keep durable status JSON and use sanitized stderr for guidance. Never route raw Pydantic/JSON/HTTP errors to the raw CLI `ValueError` path.

### Required Interfaces and Contracts

- Usage schema `1` returns `run_id`, `generation_mode` and ordered `script_parse`, `narrative_plan`, `continuity` stage rows. Each attempt exposes ordinal, safe outcome, nullable latency, admission estimate, input/output ceilings, independent nullable provider counts and nullable decimal USD string. Keep existing version-1 fields compatible while adding explicit per-field completeness where needed.

### Requirement Evidence

Original Request; `docs/workflow-runtime.md` → CLI, `workflow usage` output and Exit codes and cancellation.

### Error Handling and Logging

Fixed stderr and JSON Lines allowlisted numeric/enum fields only. Suppress inherited request/tracing emission. Exclude paths, prompts, raw payloads and exceptions, URLs and secrets at every boundary.

### Tests

Add exact CLI JSON cases for unresolved, finalized ambiguous, failed, recovered, complete, partial, cached, offline and historical rows. Exercise actual graph SIGINT, token propagation and prompt cleanup; verify handler restoration and provider-free diagnostics. Test invalid dotenv/config and override precedence, unknown run, fixed guidance and sentinel redaction on stdout/stderr/logs/checkpoints.

### Acceptance Criteria

Usage is stable, complete for available facts, free of synthetic usage/timing and inspectable without credentials. SIGINT returns `130` after cleanup and never triggers a resend.

### Verification

`python -m pytest -q tests/test_cli.py tests/test_logging.py tests/test_generation_report.py` passes.

## Task 7: Verify real fixture routes and document operations

### Intent

Prove backward compatibility and the supported combinations through ordinary offline entry points.

### Implementation Steps

1. Publish `tests/fixtures/example-project-v2` through `tests/support.py::publish_example_project` and the real verifier. Run offline and both structured input paths with fixture transport. Verify typed outputs, cache reuse, `workflow usage`, concept approval, restart and byte-for-byte preservation of head/source/media.
2. Resume a pending v1 run using a checkpoint and database seeded independently of the current writer, keeping the golden v1 effect key test. Exercise tracing tripwires on structured start, continue and approval, as well as CLI diagnostics; inspect allowlisted telemetry under retries, failures and restarts.
3. Run the `/aif-docs` checkpoint. Document runnable structured start and continue commands and service DTOs, provider opt-in, storage/migration, budgets, pricing and unknown fields, terminal versus ambiguous outcomes and recovery. Do not promise provider idempotency or a reconciliation endpoint.

### Required Interfaces and Contracts

- Use the normal local CLI and service APIs with no credentials, network or cost. Keep historical v1 read/resume and existing structured receipt/checkpoint versions usable.

### Requirement Evidence

Original Request; roadmap v1-04; `docs/project-format.md` → version axes; `docs/workflow-runtime.md` → Restart and recovery and Version matrix.

### Error Handling and Logging

Assert fixed allowlisted events and error codes under debug and failure; examples show only safe output fields.

### Tests

Run the ordinary-entry integration fixtures and independently seeded v1 replay. Verify exact outputs against phase requirements and retain the no-network guard.

### Acceptance Criteria

Representative real artifacts pass the full route; old databases resume without hidden rewrites; docs and diagnostics match the verified behavior.

### Verification

- `python -m pytest -q`
- `python -m ruff check .`
- `python -m ruff format --check .`
- `python -m mypy src/nemu_graph`

## Phase Risks and Mitigations

- Identity changes can strand older persisted workflows. Select decoding/key strategy from registered version and use a separate cache namespace when output bytes change.
- Snapshots can accidentally normalize missing data. Assert nulls, zeros and disposition independently for every report field.

## Phase Completion Checklist

- Tasks 5–7 pass their verification commands and the docs checkpoint is complete.
- Update Task 5, Task 6 and Task 7 only in `index.md`.
