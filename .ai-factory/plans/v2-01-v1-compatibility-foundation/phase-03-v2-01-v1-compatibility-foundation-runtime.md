# Phase 3: v2-01-v1-compatibility-foundation — Checkpoint continuity

Plan: [v2-01-v1-compatibility-foundation](index.md)  
Tasks: 5  
Depends on: Phase 1 / Task 2 (accepted V1 source runner and fixtures).

## Objective

Keep active V1 work on its original durable contracts and fail closed when a run cannot be interpreted.

## Current-Code Evidence

| Path | Symbols / sections | Why it matters |
|---|---|---|
| `src/nemu_graph/workflows/workflow_state.py`, `src/nemu_graph/workflows/workflow_runtime.py` | `WorkflowState`, `validate_state_shape`, `LangGraphWorkflowRunService._resume_with_graph`, `_validate_values` | Chapter/concept state v1, exact channels, resume routing |
| `src/nemu_graph/workflows/incremental_review.py`, `src/nemu_graph/services/revision_review_runs.py` | `IncrementalReviewState`, `INCREMENTAL_REVIEW_STATE_VERSION`, `_get_state`, `decide`, `continue_run`, `complete_render` | Independent review graph with own saver and decision journal |
| `src/nemu_graph/repositories/workflow_sqlite.py`, `src/nemu_graph/repositories/review_checkpoints.py`, `src/nemu_graph/workflows/checkpoints.py` | `WorkflowRuntimeRepository.open`, `_migrate_effects`, `open_review_checkpoint_connection` | V1 writer/saver selection and migrations |
| `src/nemu_graph/services/workflow_effects.py`, `src/nemu_graph/services/render_jobs.py`, `src/nemu_graph/services/concept_review.py` | `compute_effect_key`, `RenderJobCoordinator.resume`, `ConceptReviewService.apply` | External reconciliation and exact approval proof |
| `src/nemu_graph/transport/local_api_commands.py`, `src/nemu_graph/repositories/local_api_requests.py` | durable API jobs, native effect reconciliation | Separate API identity receipt vs. backing durable operations |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/workflows/workflow_runtime.py` | modify | Distinguish unsupported explicit checkpoint schema without permitting unknown values into the graph |
| `src/nemu_graph/domain/incremental_review.py`, `src/nemu_graph/workflows/incremental_review.py` | modify | Share the existing review state version constant across inward dependencies |
| `src/nemu_graph/services/revision_review_runs.py` | modify | Guard nonempty review state before projection or mutation, including render completion |
| `tests/v1_compat_support.py` | modify | Add old-writer snapshot cases built using exact V1 source and saver |
| `tests/test_v1_checkpoint_compatibility.py` | create | Restart/resume/version/dispatch matrix |
| `docs/workflow-runtime.md`, `docs/project-format.md`, `docs/v2-compatibility.md` | modify | Add version and ownership rules; correct documented effects version to 8 |

## Task 5: Preserve V1 checkpoints and isolate future graph versions

### Intent
Keep a V1 approval, pending render or effect receipt valid across installing the V2 foundation and changing flags.

### Implementation Steps
1. Leave chapter/concept and review graph channels, node names, ordering of interrupt calls, retry budgets and saver dependencies unchanged. V1 remains `thread_id = str(run_id)` with the saver default root namespace (`""`) in `.nemu/workflow-checkpoints.sqlite3` or `.nemu/review-checkpoints.sqlite3`; no SQL edits/copy/rekey of checkpoint records. Keep the existing run and effects layout migration path independent of the graph state version.
2. In chapter `LangGraphWorkflowRunService._validate_values`, check an explicit non-v1 integer version before `validate_state_shape`; retain shape and binding checks. In review, validate nonempty snapshots at `_get_state` before using their contents. In `start`, inspect an existing run from `get_run` before replay registration, policy or baseline writes; preserve request identity checks and the new-run path. In `decide`, read the checkpoint with empty overlay deps before resolving artist overlay bytes; construct the mutation graph with the original validated overlay only when the decision is admissible. In `complete_render`, resolve the exact run-owned requirement, then validate its snapshot under the existing invocation guard before the executor or `store_render_media` / `record_requirement`. Require nonempty valid state for an unresolved requirement; allow an already-published exact requirement to follow existing replay via `continue_run`. Do not hold a new saver connection over renderer I/O. Move the version constant to existing `domain/incremental_review.py` and re-export it from the graph module to preserve inward imports. Empty checkpoint recovery otherwise retains existing ready/missing-progress rules; checking compatibility may open a saver under its normal V1 rules and is not a promise of byte-for-byte SQLite file invariance.
3. Add `capture_checkpoint_cases(root: Path, v1_source: Path) -> None` to `tests/v1_compat_support.py`, reusing Task 2's isolated predecessor runner. Produce native concept wait, older approval wait, review approval wait, review render wait, and effect-commit-before-checkpoint using the crash hook pattern in `tests/test_workflow_restart.py`. Record run/interrupt/draft IDs and receipt counts before closing all predecessor handles; move workspace DBs, sidecars and manifests together into candidate fixtures. No checked-in DB binaries. Keep the default suite archive-free using the same synthetic cases and current V1 graph; for the required separate gate extract the pinned local Git object and pass its verified archive path. Fail if the required run cannot identify that source; no fallback or skip in the pinned run.
4. Document the future persisted contract (no new scheduler/graphs or empty DBs here): graph generation is pinned at durable run registration and outside checkpoint state; missing generation on existing registry means V1. Future V2 registers new IDs under the appropriate `.nemu/v2/checkpoints/<graph-kind>.sqlite3` saver (`chapter`, `concept`, or `review`), root `checkpoint_ns=""`, and `thread_id="v2:<project_uuid>:<chapter_uuid>:<run_uuid>"`. Saver-owned subgraph namespaces are untouched. Version 2 state must reference bounded IDs, statuses/codes and validated hashes only; no media, messages, raw source, prompts or paths. Existing threads cannot change generation or adopt newer permissions mid-run. A future new run from V1 uses only verified completed artifacts with explicit provenance pins, not an interrupt or copied thread. Future effect/cache keys include generation, workspace/chapter, stage/recipe/model version, immutable scoped input hashes and ordered upstream digests; reuse V1 by proof, never by re-keying. Preserve original drafts, prompt UUIDs, normalized request/body identity and actor across retries.

### Required Interfaces and Contracts
V1 `status`, `resume`, decision and render signatures remain unchanged. No future V2 run is registered in this milestone. Old effect schemas can migrate through the existing V1 write path; always back up first and validate rollback. Legacy approvals without journaled proof require their original explicit answer; native concept/review recovery may reuse only exact durable decision proof. A completed render draft is verified and reused; unresolved/ambiguous renders observe original prompt ID or require operator recovery. Already committed provider result/receipt may be reused; possibly sent provider attempt without proof never silently reissues. API retries use the original command ID, actor and canonical body; ambiguous native effects stay `needs_recovery`.

### Requirement Evidence
Original Request 3, 6 and 8; `docs/workflow-runtime.md` restart/decision contracts and `docs/v1-mvp.md` Serve, health, and recovery. V1 snapshots (flags off or on) stay on V1; unknown version and missing checkpoint with progress both refuse; a provably ready run with no checkpoint uses its original input.

### Error Handling and Logging
For unsupported/malformed review schema and unsupported explicit chapter schema use `StorageError` (`storage_error`) with fixed message `"checkpoint schema is incompatible; resume with the matching Core or restore a verified backup"`, retaining existing V1 handling for other state validation failures. Where a V1 machine-readable output intentionally emits only the code, link that code to actionable operator guidance in docs and keep that output shape. Keep existing DEBUG `revision_review_resumed` and existing activity logs; on rejection add only existing allowlisted code/run identifier fields, no serialized state or paths. Missing progress evidence, duplicate actor/body drift and ambiguous external sends stay on their native failure paths.

### Tests
`tests/test_v1_checkpoint_compatibility.py`: use fixed IDs and off/on flags across process reopen; assert the same original thread and interrupt selectors and allow only an exact decision. Use the official saver to seed incompatible state and exercise review `start`, `status`, `decide`, `continue_run` and `complete_render`; assert zero executor invocations, overlay reads, journal/requirement writes or new approvals upon rejection. Exercise missing-checkpoint with progress, receipt-only crash, mock provider possibly sent, one ComfyUI submit then observation on restart, same UUID in separate V1 savers and changed actor/body replay. Assert checkpoint payload allowlist and absence of fixture media/body sentinels; run existing review policy, restart and render reconciliation suites. Task 1 owns any pre-existing race/replay failure.

### Acceptance Criteria
Actual predecessor snapshots resume safely with unchanged identities or return a stable actionable error; no lost/double external effects, inferred approvals, new saver or binary checkpoint values.

### Verification
`python -m pytest -q tests/test_v1_checkpoint_compatibility.py tests/test_workflow_restart.py tests/test_workflow_effects.py tests/test_concept_workflow.py tests/test_incremental_review_resume.py tests/test_mvp_restart.py tests/test_render_cli.py`. Repeat the compatibility file with `NEMU_V1_COMPAT_SOURCE=<temporary archived V1 source path>` after extracting the documented revision; require the pinned-writer cases to run and pass (not skip).

## Phase Risks and Mitigations

- Serializer/table drift can look like state drift: pin both saver dependencies and inspect project copies only.
- Snapshot restore does not undo remote effects: reconcile with original IDs before any retry.

## Phase Completion Checklist

- Task 5 passes both default and predecessor-writer verification; document actual evidence.
- Update progress only in [v2-01-v1-compatibility-foundation](index.md).
