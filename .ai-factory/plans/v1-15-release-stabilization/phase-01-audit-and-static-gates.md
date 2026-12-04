# Phase 1: Reconcile the audit and restore the strict gate

Plan: [index.md](index.md)  
Tasks: 1–2  
Depends on: none

## Objective

Establish the candidate's provenance and an evidence-backed defect list. Reproduce and close the specific strict type-check failure.

## Current-Code Evidence

| Path | Anchor | Relevance |
|---|---|---|
| `../v2-01-v1-compatibility-foundation/index.md` | V1 Readiness Preflight | Historical baseline at `783b3b6ac59c0b317d2dbbd6ba465e410c65a7d5` plus uncommitted changes; it is not a clean release result. |
| `../v1-14-end-to-end-mvp/index.md` | Definition of Done | Intended V1 journey; checked tasks are not current integration evidence. |
| `pyproject.toml` | `[tool.mypy]` | Strict mode and unused-ignore diagnostics are intentional gates. |
| `tests/test_local_api_decisions.py`; `tests/test_mvp_restart.py` | `test_review_replay_with_a_different_identity_is_rejected`; `test_review_acceptance_replays_after_a_process_crash` | Existing identity and recovery checks do not by themselves prove a CLI/API race on one interrupted review. |

## Files to Change

| Path | Action |
|---|---|
| `docs/v1-release-evidence.md` | Seed the audit crosswalk; Task 9 freezes the empty candidate matrix, Task 10 publishes measurements. |
| `src/nemu_graph/repositories/revision_reviews.py`, `src/nemu_graph/transport/local_api_commands.py`, `src/nemu_graph/transport/local_api.py` | Remove the four strictly verified stale suppressions. |
| `src/nemu_graph/services/revision_review_runs.py`, `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/transport/local_api_commands.py` | Align completed review replay and API invocation with the existing CLI and journal contract. |
| `tests/test_local_api_decisions.py` | Extend existing review fixture and entry-point tests only where exact actor/body and race cases are missing. |

## Task 1: Reconcile audit and preflight

### Intent and requirement evidence

Use the independent acceptance audit as the primary source of findings, then compare each row against the V2 preflight and tracked V1 implementation. Use the V1-14 ledger for intended behavior and the user acceptance criteria for release gates.

### Implementation steps and contracts

1. Use the audit identification and findings pinned in the index. Record its title, session and message IDs, date, tested full SHA, dirty diff status, environment, commands and evidence class in the evidence matrix. Its reported `.venv` `python -m mypy src/nemu_graph` passed; the historical preflight and this planning session reproduced four errors with the exact no-cache command. Do not infer the reason for the discrepancy or carry the reported cached/default-command result forward as a pass.
2. On `main`, record `git rev-parse HEAD`, `git status --short --branch` and the tracked paths for the build and plug-in. Compare audit and preflight rows by behavior, not historical line number. In `docs/v1-release-evidence.md`, record source anchors, old result, audit result, current reproduction/test, owner task and disposition: confirmed, resolved on candidate, still unverified, or out of V1 scope. Cover mypy, clean install/CLI, packaged Docker/save/host/panel mapping/async/concept, layered artifact spec, review identity/race, and all provider/host evidence independently. Include audit-only findings; defer only out-of-scope work, with a reason.
3. Verify `plugins/krita/nemugraph/workspace_binding.py` and its regression test are tracked. Exercise a real persisted terminal review: decide via CLI first, then use a fresh command API receipt for that decision ID so the native decision is checked, rather than replaying an already-terminal HTTP receipt. In isolated copies test exact replay and mismatches in actor, edit/body, run and interrupt; assert no extra checkpoint or publication. For the race, pre-reserve the API command, then start installed `nemu review decide` in a fresh process and execute the API command through `LocalApiApp` against one real workspace and interrupt with different valid approval IDs. Use a bounded launch barrier and retain the existing gate seam to force overlap at the invocation boundary; neither sleeps nor two sequential successes prove serialization. Reopen the store and verify one terminal decision/publication, unchanged unrelated head/effects and a busy/conflict loser.
4. Fix `RevisionReviewService.decide`: for a persisted decision validate run, recorded interrupt and `review_digest(decision)` against the journal before reading overlay bytes, returning a terminal outcome or invoking recovery. Reject mismatches with `WorkflowConflictError`; keep exact replay and matching journaled crash recovery. Introduce `transport.workflow_runtime.review_decide_command(project_root, run_id, interrupt_id, decision: RevisionDecisionV1) -> ReviewStatus` containing the existing `review_invocation_gate`. The CLI `review_decide` continues reading its workspace-relative `decision_file` with `read_review_decision` and delegates; `LocalApiCommands._review_decision` passes its typed native decision directly to the same entry point, without writing a scratch command file. Preserve app-local receipt handling and avoid a second lock or scheduler.

### Errors and logging

Keep audit/preflight history separate from current result. Record command, exit, safe code and outcome; never copy credentials, raw provider data, checkout/private paths or artist content into the evidence.

### Tests, verification and acceptance

- Run `python -m pytest -q tests/test_local_api_decisions.py tests/test_mvp_restart.py tests/test_project_state_gate.py`. Reopen and check persisted revision/decision counts in the race test. This is offline contract evidence.
- Every material audit and preflight item maps to a V1 action, current evidence, or an explicit unresolved reason. Nothing is marked resolved solely because a related file changed.

## Task 2: Restore exact strict mypy gate

### Intent and requirement evidence

Re-run the precise V2 preflight command and preserve the strict contract. Planning-time output on `a36dbecc00145fffc5cb3af354c37cdf74dc440a`: four `unused-ignore` errors, 121 checked source files.

### Implementation steps and contracts

1. Record `.venv/bin/mypy --version` and run `.venv/bin/mypy --cache-dir /dev/null src/nemu_graph` from the source root before edits. Compare results to `revision_reviews.py:235,1400`, `local_api_commands.py:487`, and `local_api.py:57`. Remove only reproduced stale ignores, or narrow the underlying type at the affected expression if a supported locked toolchain exposes a real error. Do not relax strictness, disable a diagnostic, or change API/review behavior for typing.
2. Close this task by rerunning the identical command in the existing `.venv` and recording version, platform, SHA or dirty-tree scope, summary and exit. Tasks 3 and 10 own the later repeat in pinned fresh environments; their results are not prerequisites for completing Task 2. Keep source tooling evidence separate from installed-wheel evidence.

### Errors and logging

Record normalized diagnostic path, code and count; preserve existing runtime event contracts. If errors differ with dependency versions, record both sets and diagnose the resolution with Task 3 rather than masking the error.

### Tests, verification and acceptance

- Exact command exits zero; `.venv/bin/ruff check --no-cache .` and `.venv/bin/ruff format --no-cache --check .` pass.
- Existing regression tests from Task 1 continue to pass at the same strictness.

## Phase Risks and Mitigations

A mixed historical worktree can conceal missing wheel/plug-in files; use tracked content and stamp each new observation with the exact SHA or label it work-in-progress.

## Phase Completion Checklist

Audit provenance is pinned, preflight rows are reconciled, review negatives and concurrency are exercised, and the exact strict command passes. Update `index.md` only after verification.
