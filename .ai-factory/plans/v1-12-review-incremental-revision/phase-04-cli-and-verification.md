# Phase 4: CLI, retry accounting and offline acceptance

Plan: [v1-12-review-incremental-revision](index.md)  
Tasks: 8–9  
Depends on: Phase 3, Tasks 5–7 (and their earlier prerequisites).

## Objective

Make review, preview, explicit rendering, restart and acceptance usable from the installed CLI, with durable stage accounting and offline end-to-end evidence.

## Current-Code Evidence

| Path | Symbols | Why it matters |
|---|---|---|
| `src/nemu_graph/cli.py` | `_build_workflow_parser`, `_workflow`, `_workflow_failure` | Existing CLI grouping, JSON output and stable validation/runtime exit codes. |
| `src/nemu_graph/transport/workflow_runtime.py` | `open_workflow_service`, `read_concept_command` | Facade and bounded repository-backed command reads already exist. |
| `src/nemu_graph/services/generation_report.py`, `src/nemu_graph/services/workflow_runs.py` | `build_usage_report`, `_rollup_stage`, `AttemptUsage`, `StageUsage`, `UnitUsage`, `WorkflowUsage` | Real/unknown usage semantics are established; reuse is not observed consumption. |
| `tests/test_page_export_cli.py`, `pyproject.toml` | `test_krita_acceptance_package_manifest_is_addressable`; pytest `--disable-socket --allow-unix-socket` | Reuse the compact fixture and sealed outputs in socket-disabled subprocess tests. |

## Files to Change

| Path | Action | Responsibility |
|---|---|---|
| `src/nemu_graph/services/generation_report.py`, `src/nemu_graph/services/revision_review_runs.py`, `src/nemu_graph/services/incremental_stages.py` | Modify | Reporting, retry ownership and usage attribution. |
| `src/nemu_graph/repositories/revision_reviews.py`, `src/nemu_graph/services/generation_gateway.py`, `src/nemu_graph/workflows/incremental_review.py` | Modify | Idempotent retry/usage receipts and bounded pending/failed transitions. |
| `src/nemu_graph/cli.py`, `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/repositories/revision_review_inputs.py` | Modify / create | Thin command wiring, bounded request intake and verified read-only output. |
| `tests/test_revision_review_usage.py`, `tests/test_revision_review_cli.py` | Create | Retry/accounting verification and cross-process fixture acceptance. |
| `docs/workflow-runtime.md`, `docs/project-format.md`, `docs/page-export.md`, `README.md` | Modify via `/aif-docs` | Document workflows, audit/ownership, overlay preview and compatibility at the implementation checkpoint. |

## Task 8: Persist retry and token accounting

### Intent and evidence

Implement manifest C2–C3. Follow `docs/workflow-runtime.md` (“Failure and retry path”, usage and replay) and the generation usage DTOs, with no estimated savings reported as measured tokens.

### Implementation steps and contracts

1. Report and verify the Task 3 atomic reservation/credit contract wired into the gateway in Task 5. The gateway chooses a successor from the last durable known-safe attempt outcome under its existing repair/throttle caps; its review adapter reserves that ordinal and consumes one run-wide credit in the same transaction. A rejected admission before reservation consumes no credit. Initial attempts consume no credit; the graph must not separately spend or dispatch provider retries. For a retryable local stage, apply the same reservation rule at the graph transition. An unresolved reservation uses the gateway's existing ambiguous outcome handling; render reconciliation never spends a credit to resend. Permanent failure terminates; exhaustion records `retry_exhausted`. Set a finite LangGraph step allowance from the bounded node inventory, rounds and retry budget.
2. Add `RevisionReviewUsageV1` read projection with per-stage and run totals: planned and executed units, verified reused units, provider fixture/live attempt counts, nullable observed input/output/total and their known subtotals, explicit skipped LLM units, estimated input tokens avoided (and count of avoided units with unknown estimates), failed attempts keyed by effect/ordinal, initial and remaining credits. Use the existing usage adapters for paid attempts. For an avoided paid unit use a comparable pinned estimate from the current request or the matching previously verified decision receipt; never call a provider to produce a counterfactual. No estimate means `null` for the unit; aggregate known estimates separately from units with missing data. Deterministic nodes/artist edits/render stages do not get LLM savings merely for being skipped. Deduplicate reused savings by `(stage, scope, content key)` per review run and attempts by stable attempt identity; old cache producer attempts do not count as current consumption. A no-LLM edit reports zero attempts and zero observed usage when there are no attempts, distinct from unknown usage for an attempted provider call.
3. Persist the bounded per-node accounting and actual attempt refs with the stage receipt or failure record; reconstruct reports from the ledger, including pending/rejected/failed runs. Do not infer token totals from unknown fields or log token counts/request contents. Keep classic run usage unchanged.

### Error handling and logging

Use `retry_exhausted` for depleted safe retry capacity; interrupted/unknown delivery remains pending inspection under existing sanitized codes. Log `revision_retry_scheduled`, `revision_retry_exhausted`, `revision_stage_accounted` with run ID, stage, disposition, attempt, retries remaining and safe error code only.

### Tests

`tests/test_revision_review_usage.py`: safe retries at 0 and 3, storage fault around reservation, no double spend across process restart and rounds, permanent/ambiguous outcomes, known+unknown provider usage, duplicate cached nodes, inherited sibling reuse, and zero LLM attempts for lettering/layout/artist snapshots. Compare independent fake-provider call counts and journal attempts.

### Acceptance criteria and verification

`v1-12-review-incremental-revision` reports stage savings separately from measured usage and never replenishes or double-spends budget on restart. Run `python -m pytest -q tests/test_revision_review_usage.py tests/test_generation_gateway.py`; stable count, unknown-data and delivery assertions pass.

## Task 9: Expose review CLI and verify offline

### Intent and evidence

Exercise manifest R1–R4, E1–E5 and C1–C3 through the normal CLI, the real verified project/preview stores and the official checkpoint saver; reuse the existing v1-07 concept commands unchanged.

### Implementation steps and contracts

1. Add under `nemu workflow`:
   - `review-start --project-root ROOT --request-file RELATIVE_JSON` using Task 1 start schema with the explicit verified baseline selector, `fixture|structured` direction binding and optional source concept run/decision refs. Default to fixture/offline; when an affected paid unit requires a fixture reply, consume only its explicit, digest-pinned reply and fail closed if absent. Same request/run ID returns existing progress; a changed request with that ID conflicts.
   - `review-status RUN_ID --project-root ROOT` and `review-usage RUN_ID --project-root ROOT` for bounded JSON, including thread/review/round versions, status, active interrupt ID/kind, fixed diagnostics and preview ref when present.
   - `review-preview RUN_ID --project-root ROOT --candidate UUID [--member MEMBER_ID]` for verified preview manifest JSON by default, or the exact selected PNG/PDF/ORA bytes on stdout when a matching member is requested. Resolve only machine-generated member IDs. No arbitrary output path, save or editor action.
   - `review-resume RUN_ID --project-root ROOT` with exclusive `--interrupt-id ID --decision-file RELATIVE_JSON` (human), or `--continue` (journal recovery/pending stage/verified external completion). Reject `--continue` on an unanswered human gate and reject decisions on an external gate. When a render is published, `--continue` resumes the current `render_required` interrupt using only that verified requirement/result ID. If absent or unpublished, status remains waiting.
   - `review-render RUN_ID --project-root ROOT --requirement UUID` explicitly runs/reconciles the staged job in Task 6. This is the only new command that builds a renderer, and does not accept the result or drive a human decision. Use the existing render configuration; no new endpoint, provider settings or credentials are part of the request schema.
2. Route facade/DTO imports via `transport.workflow_runtime` and pass secure bounded, regular, workspace-relative request reads through `repositories/revision_review_inputs.py` using the existing concept input pattern and `owned_path`. Do not accept symlinks or arbitrary paths. Use `_workflow_failure` semantics, sanitized stderr and the existing successful one-result stdout convention (excluding explicit binary reads); terminal rejection/failure is indicated by result status. No application startup migration, new settings or behavior changes for old `workflow`/`render`/`page-export` commands. Opt-in review runs are the rollout boundary; legacy projects may start a review after a verified baseline is available.
3. Extend `tests/test_revision_review_cli.py` around the existing compact Japanese dialogue/SFX and render fixtures from `tests/support.py`, published fixture inputs plus `example-project-v2` ownership data, real file/digest verifiers and SQLite in temporary project roots. Invoke the real `nemu_graph.cli.main` in a fresh interpreter for start/status/resume/preview/decision, using `tests/conftest.py::clean_environment` and a test-only bootstrap that activates `pytest_socket.disable_socket(allow_unix_socket=True)` before importing application code. Verify the guard by testing that the child refuses an AF_INET socket while the CLI can still resume from SQLite. Inject fake render only in a guarded child or offline fixture setup, not via inherited parent monkeypatches. Verify exactly affected units and retained sibling digests across all edit kinds, including consecutive edits in one review and an artist snapshot followed by an AI candidate. Exercise native concept replay, competing accepts, lost acknowledgments and dropped render response. Compare `.kra` sentinel bytes, working metadata, author snapshot and approved digests, and verify preview/reject leave accepted output unchanged.
4. Complete mandatory `/aif-docs` checkpoint: document request/decision schema, restart, status codes, candidate snapshots vs accepted selections, manual authority, durable credits and estimated savings, explicit render policy, and how a v1-07 approval becomes a verified derived invalidation. Keep read-only API, Krita plugin/automation and direct `.kra` manipulation out of this release.

### Error handling and logging

Reuse fixed CLI error envelopes and existing codes (`invalid_data`, `not_found`, `workflow_conflict`, `workflow_busy`, `storage_error`); no path or payload in diagnostics. Log `revision_command_completed` with command, run and status; emit nothing on read-only stdout except the selected contract.

### Tests

`tests/test_revision_review_cli.py`: CLI argument exclusivity/unknown schema, full offline fixture paths for all edit classes, stale exact interrupt and optimistic parent checks, selective effects, explicit render/accept, restart, and no-write preservation. Include socket-disabled subprocess setup used by existing CLI tests so default configuration cannot reach a provider.

### Acceptance criteria and verification

`v1-12-review-incremental-revision` meets the manifest definition of done from separate CLI invocations on existing artifacts. Run `python -m pytest -q tests/test_revision_review_cli.py tests/test_boundaries.py`, then `python -m pytest -q`, `python -m ruff check src tests`, and `python -m mypy`. All pass offline, and docs examples match the CLI help and verified fixtures.

## Phase risks and completion

Black-box outputs can look correct while unrelated units run. Assert stage/attempt counters and immutable sibling refs as well as final pixels. Run all listed verification, complete the documentation checkpoint, and update Tasks 8–9 in the [manifest](index.md).
