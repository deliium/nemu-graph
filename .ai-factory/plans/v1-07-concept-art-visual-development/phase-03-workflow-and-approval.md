# Phase 3: Persist review and publish explicit approvals

Plan: [v1-07-concept-art-visual-development](index.md) · Tasks: 5–7 · Depends on: Tasks 1–4 and v1-03.

## Objective

Deliver a standalone restart-safe concept run whose only canonical mutation is an explicit, verified human approval.

## Current-Code Evidence

| Path under `src/nemu_graph/` | Existing contract |
| --- | --- |
| `services/workflow_runs.py`, `services/workflow_effects.py` | `StartWorkflow`, `WorkflowSessionPort`, `compute_effect_key`, `ContinuityStore`, v6 storage constant |
| `repositories/workflow_sqlite.py` | `_RunStore`, `_request_payload`, `_decode_request`, `_initialize_effects`, `_migrate_effects`, `_has_any_progress`, gate and read-only opens |
| `workflows/chapter_workflow.py`, `workflows/workflow_nodes.py`, `workflows/workflow_runtime.py`, `workflows/workflow_state.py` | Recipes, existing stub approval interrupt, checkpoint binding, projection/restore |
| `repositories/sqlite.py`, `services/ports.py`, `transport/workflow_runtime.py` | `_commit_project`, `_validate_publication`, `ProjectRevisionTransaction`, `open_workflow_service` |

## Files to Change

| Path | Action |
| --- | --- |
| `src/nemu_graph/services/workflow_runs.py`, `src/nemu_graph/services/workflow_effects.py`, `src/nemu_graph/repositories/workflow_sqlite.py` | Add the v5 request codec, v7 effects tables and concept store port |
| `src/nemu_graph/services/generation_report.py` | Reuse reporting helpers for concept units; retain legacy report shapes |
| `src/nemu_graph/services/concept_review.py`, `src/nemu_graph/services/ports.py`, `src/nemu_graph/repositories/sqlite.py` | Add review orchestration and atomic canonical publication |
| `src/nemu_graph/workflows/concept_workflow.py`, `src/nemu_graph/workflows/chapter_workflow.py`, `src/nemu_graph/workflows/workflow_nodes.py`, `src/nemu_graph/workflows/workflow_state.py`, `src/nemu_graph/workflows/workflow_runtime.py` | Add opt-in concept graph route, safe resume and restore |
| `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/errors.py`, `src/nemu_graph/cli.py` | Assemble dependencies and expose CLI |
| `tests/test_concept_storage.py`, `tests/test_concept_review.py`, `tests/test_concept_workflow.py` | Migrations, CAS and offline workflow tests |

## Task 5: Add immutable workflow storage and migration

### Intent

Store preapproval work independently of creative HEAD, with auditable and restart-safe decisions.

### Implementation Steps

1. Encode Task 2's `ConceptRunInputsV1` in `_request_payload`/`_decode_request` using registry request JSON v5 only for `visual-development`; the new `GenerationBinding` also uses v5 with its existing independent version axis. Store the normalized seed/media snapshots outside the registry and checkpoint. Extend `_RunStore.register` with a keyword-only concept seed/snapshot binding; insert it and the v5 generation policy binding in the existing registry transaction. Verify the digest on read; missing mandatory seed/binding on a registered concept run is corruption. Legacy encoded requests and status stay unchanged.
2. Advance effects `.nemu/workflow-effects.sqlite3` `user_version` from 6 to 7 using existing migration/initialization transactions and fixed historical version thresholds. Install the tables below in Task 5, including the projection tables that Task 8 consumes; no creative DB or checkpointer `user_version` bump.
3. Add `ConceptStore.put_round/get_round`, `get_decision/reserve_decision/finish_decision`, `get_seed`, `put_round_input/get_round_input`, `has_progress`, and independent `open_concept_read` analogous to continuity. Required publication keys: `(run ID, recipe, registered selector digest, round, stage, ordered preceding package/decision digests)`; shared bytes deduplicate by SHA-256. Validate canonical re-encoding, registered run, scope, expected predecessor and effect key on read/replay, plus receipt agreement where present. Limit decisions to guarded `intent → applied|conflict`; identical replays verify records, then return stored results. Tie the decision's review ID/candidate to the persisted complete candidate set. `review_id` is derived from run/round/package digest outside the shared package payload.
4. Reuse `workflow_story_plan_unit` and stage-start tables: branch on registered recipe and enforce stage/kind/slot combinations in row reads/writes with v7 gating for concepts. Route usage in the run service to a concept unit rollup in `services/generation_report.py` using `concept_brief` and `unit_slot=round+1`; reuse existing counters and outcome normalization, without passing concept rows to the StoryPlan-specific stage order. Preserve legacy usage JSON, keys and validation. Validate actual v7 table shapes/columns on opens; do not query concept tables on legitimate v1–v6 read-only opens. Older concept reads yield `not_found` unless invalid concept rows are detected.
5. Count round inputs, generation activity, packages and decisions as durable run progress; seed registration alone is not progress. Include round/decision/gateway progress in per-run checks and version-gate the corresponding queries in `_has_any_progress`. Missing checkpoint with post-registration progress is `storage_error` for status/resume; independently inspect committed packages and decision state without the saver. Missing rows/required tables, wrong kind/scope/hash and dangling links are `storage_error`. If the original inputs have disappeared, exercise `_recover` with the stored round DTO; a corrupt round DTO or wrong result key must not trigger a new provider attempt.

#### Effects schema v7 additions

Use canonical SHA-256 text keys for content and UUID text for entity IDs. Columns below are `NOT NULL` unless indicated; explicitly mark non-integer primary keys `NOT NULL` in SQLite.

| Table | Columns and constraints |
| --- | --- |
| `workflow_concept_input` | `run_id TEXT PRIMARY KEY REFERENCES workflow_run`, `input_sha256 TEXT`, `payload BLOB` (seed and optional artist-media snapshot metadata; normalized refs, staged blobs, validated DTOs only) |
| `workflow_concept_round_input` | `run_id TEXT REFERENCES workflow_run`, `round INTEGER CHECK(round BETWEEN 0 AND 2)`, `input_sha256 TEXT`, `payload BLOB`, `PRIMARY KEY(run_id,round)` |
| `workflow_concept_package` | `package_id TEXT PRIMARY KEY`, `schema_version INTEGER`, `payload BLOB` |
| `workflow_concept_round` | `run_id TEXT REFERENCES workflow_run`, bounded `round INTEGER`, `stage TEXT CHECK(stage IN ('brief','candidates'))`, `effect_key TEXT UNIQUE`, `package_id TEXT REFERENCES workflow_concept_package`, `PRIMARY KEY(run_id,round,stage)` |
| `workflow_concept_decision` | `decision_id TEXT PRIMARY KEY`, `run_id TEXT REFERENCES workflow_run`, bounded `round INTEGER`, `review_id TEXT`, `interrupt_id TEXT`, `command_sha256 TEXT`, `payload BLOB`, `state TEXT CHECK(state IN ('intent','applied','conflict'))`, `published_revision_id TEXT NULL UNIQUE`, `UNIQUE(run_id,round)`; the creative revision ID is populated only after applied approval |
| `workflow_concept_media` | `cache_key TEXT PRIMARY KEY`, `payload BLOB` (canonical `CatalogBlobRef`) |
| `workflow_visual_projection` | `artifact_id TEXT PRIMARY KEY`, `schema_version INTEGER`, `payload BLOB` |
| `workflow_visual_projection_revision` | `artifact_id TEXT REFERENCES workflow_visual_projection`, `revision_id TEXT`, `PRIMARY KEY(artifact_id,revision_id)` |

### Required Interfaces and Contracts

`ConceptStore` is provided by `WorkflowSessionPort` for the new route only. Same registration/run ID with changed immutable bindings conflicts; normal legacy start and status need no concept rows, sources, or provider.

### Requirement Evidence

Original Request §§4–6, 10–11; index cases A, C–E; `docs/workflow-runtime.md` restart and storage contracts.

### Error Handling and Logging

Rollback failed migration/row writes and use fixed `StorageError`; existing INFO migration event plus DEBUG `concept_package_committed` with run/stage/ID only. No payloads or source paths in receipts or logs.

### Tests

Use actual v6 legacy fixture with continuity artifacts plus v1–v5 migration fixtures; check read-only non-migration, atomic registration rollback, digest/corruption refusal (including missing v7 tables), duplicate effect and decision IDs, scope isolation, v5 request codec only on v7, source-free gateway recovery after result commit, per-round concept usage and byte-stable historical reads without saver.

### Acceptance Criteria

`v1-07-concept-art-visual-development` reads older projects with no migration on read and preserves inspectable, immutable round packages across fresh processes.

### Verification

`python -m pytest -q tests/test_concept_storage.py tests/test_continuity_workflow.py tests/test_workflow_runtime.py`

## Task 6: Publish a human decision with compare-and-swap

### Intent

Make an exact human selection the sole v1-07 route to a canonical entry version and recover the result after interruption.

### Implementation Steps

1. Require the local CLI operator's explicit reviewer UUID and `action: "approve"` in a decision file supplied to `concept-decide`; receipt of provider output, file import, candidate ranking and `--continue` without stored intent cannot approve. CLI trusts the local operator's supplied reviewer identity as an attribution, not authentication; future clients must establish the actor outside this DTO. Reject stale interrupt/review/head/entry/candidate pins, incomplete media and same decision ID with different canonical command bytes before reserving. Hold the existing workflow write gate for checking/reserving; creative CAS remains authoritative against outside writes. Reject a same action with a different ID after a round consumes its decision.
2. `ConceptReviewService.apply(command) -> ConceptDecisionResultV1`: use the reserved intent and derive `revision_id = uuid5(namespace, "approval:" + decision_id)`; resolve pinned project/board and verify every selected immutable blob, including inherited references. Build a child using the exact review base, unchanged storyboard, unchanged editor mappings (only the editor sidecar's revision ID changes), cumulative assets and exact chosen brief, variant, concept assets, `DesignApproval(id=decision_id, version=1, ...)` and approved `VisualBibleEntry`. Adopt the existing entry ID if its logical slot was already approved; otherwise use the latest existing entry for that slot (highest version, then smallest UUID) or a deterministic new ID. Append the next version; a replaced approval remains in history. Add only absent or byte-equivalent candidate records; any UUID/version conflict halts. If this exact variant already has a catalog decision and this is not a replay of its decision UUID, reject before reserving: compare another variant or start a revised concept. Publish with `project_revision_transaction(expected_head, verifier).commit(..., origin="artist", concept_approval=...)`. Do not append page/panel `ReviewDecision` records for a concept review.
3. Add a keyword-only `concept_approval: ConceptApprovalPublication | None = None` to the existing transaction `commit`, with an IO-free value in `domain/concepts.py` holding accepted command digest/decision ID, exact variant ref, old entry ref and new entry ref. Only the review service provides it from a verified intent. In `_validate_publication`, compare latest canonical maps pre/post for newly managed slots (new approved structured brief or previously managed slot). Changed binding requires this exact authorization, `origin="artist"`, a new `DesignApproval` whose UUID matches the explicit decision, the selected variant/entry and an incremented entry version (or initial version 1). Reject one authorization covering multiple slots, generated substitutions, draft/retired replacement, rewrite, removal, and reuse of an old approval. Legacy v1-02 publications of previously unmanaged legacy slots remain compatible. An externally authored import can register draft art but cannot silently replace a managed approval. This is an in-process contract under the local operator trust boundary, not authentication against direct database edits.
4. On replay verify the stored decision/command hashes and original registered scope, review and interrupt ID. If the deterministic revision already exists, verify parent, exact decision/variant/entry and full expected child payload, including unchanged storyboard, editor content and all unrelated asset records. Return the original revision even after HEAD moved. If it is absent, repeat the CAS with the original parent; if stale, mark `conflict` and terminate the run with `workflow_conflict`. Never reserve a second intent or reread original source/media to recover.
5. For `reject`, store the same `ApprovalDecision` shape with `decision="rejected"` in the decision record and finish without a canonical revision. For `revise`, store the exact note and selected candidate ref, finish the round, and open the next; rounds `0,1,2` mean one initial plus at most two human-triggered revisions, independent of LLM retry counts. A revise on round 2 returns `concept_revision_limit` before reservation; check artist next-round availability from Task 4 before reserving. In both cases keep approval/reject available. Unknown result or changed scope/hash is corruption and never permits silent recomputation.
6. Implement the descendant predicate in `services/concept_review.py`, backed by a read-only decision lookup by published revision ID and the existing `ProjectStore` revision reader. Walk each parent to the exact structural base; every intervening child must have an applied decision and the reconstructed approval-only delta from step 4. Compare canonical v2 storyboard bytes after v1 read-through normalization (do not compare a legacy raw digest to a v2 digest). If the creative commit is intact but its intent has not been acknowledged, require `workflow resume --continue` on the original run before the child qualifies; ancestry lookup itself never writes or acknowledges. Missing effects DB/attestation for a descendant returns a fixed `concept_ancestry_unverified` conflict; a malformed proof is `storage_error`. Exact-base validation does not require concept attestation; structural runs and normal revision reads remain usable when effects storage is absent (workflow reads still require their own stored artifacts). Document that history/approval replay and reuse of an older StoryPlan across approval-only descendants require preserving the effects DB with the creative revision store.

### Required Interfaces and Contracts

`ConceptDecisionResultV1` includes decision ID, review ID/round, action, resulting entry/revision refs (approve only), and outcome. The DB approval and editor ownership are governed by the existing commit. New decisions cannot reuse workflow chapter stub approvals or a prior approval token.

### Requirement Evidence

Original Request §§4, 6, 8–9; index cases C–E; v1-02 cumulative sidecar and editor invariants.

### Error Handling and Logging

Fixed `workflow_conflict` for CAS/stale review/idempotency mismatch, `concept_revision_limit` for capped revise, `concept_media_required` for unavailable artist rounds, `concept_ancestry_unverified` for missing approval-only ancestry evidence, `storage_error` for corrupt committed data, and interruption if acknowledgment fails after publication. INFO `concept_review_applied` with safe decision/run/revision IDs and action/status; never note, actor text, media, source or paths.

### Tests

Concurrent duplicate approve, two distinct contenders, stale head/entry, wrong candidate or existing decision ID with changed payload, reject/revise/no prior approval, revision cap, undeclared artist round, reapproval using the same StoryPlan across multiple exact child attestations, immutable historical selection, generated/caller bypass attempts, and crash between creative publish and effects acknowledgment. Verify ancestry fails for missing/unacknowledged/forged proof and succeeds after original-run recovery; base and legacy reads still work. Assert unchanged editor working map and unchanged source `.kra` when a test fixture has one.

### Acceptance Criteria

`v1-07-concept-art-visual-development` advances the canonical Visual Bible once per explicit human approval, with deterministic replay and no artist-file overwrite.

### Verification

`python -m pytest -q tests/test_concept_review.py tests/test_project_persistence.py tests/test_editor_map.py`

## Task 7: Run and review via LangGraph and CLI

### Intent

Integrate a staffed preproduction branch without putting concept review on the Structural Nemu critical path.

### Implementation Steps

1. Add a mode-specific route to existing graph assembly: `load → concept_brief → concept_candidates → concept_review → END` on approve/reject; on revise loop to `concept_brief` with the next round. Reuse the existing service/saver, sync durability and per-run thread ID. Keep the legacy `STAGES`/`ARTIFACT_STAGES` tuples intact: the old checkpoint validator requires the exact key set, and `WorkflowStatus` serializes from that set. Add explicit recipe stage and artifact orders for concept runs and use them in `initial_stage_statuses`, checkpoint/binding validation, `WorkflowStatus` serialization, history and receipt projection. Add the concept binding digest and round field only for this recipe. Concept markers are v1 and keyed by round; verify backing stores. Inject planner/media/review only for this recipe; keep the legacy chapter `concept` stub/approval and graph routes intact.
2. In `concept_review`, verify the persisted review pointer and call exactly one `interrupt` with `{kind:"visual_development_review", review_id, round, package_id}`. The preamble is side-effect-free. Extend `_approval_prompt`/`WorkflowStatus` for this recipe with a separate `ConceptReviewPrompt` exposing both the LangGraph `interrupt_id` and the domain `review_id`; keep legacy `ApprovalPrompt`/JSON unchanged. Before reserving a new decision under the write gate, verify the current checkpoint, active interrupt and exact candidate pins. Invoke `Command(resume={interrupt_id: {"decision_id": ...}})` with sync durability and tracing disabled. The node loads and applies that stored intent. `--continue` at an active concept interrupt resumes only its verified intent; without one it conflicts.
3. Check command history **before** rejecting an old/terminal interrupt: an identical decision UUID, run/interrupt and command digest returns the stored disposition after verifying its backing records, even after the graph reaches a newer review. If the same interrupt is still active with that reserved/applied decision, acknowledge only that interrupt. An unequal replay or new decision for a consumed round conflicts and never advances a newer round. If the workflow has an unfinished post-interrupt continuation, `--continue` advances from the current checkpoint using stored state. Bind round-specific effect prerequisites to the same selectors used for graph routing; on revise reset only the concept stage pointers/statuses and increment the round once, after verifying the prior decision. When no complete candidate exists, publish the draft and end failed with `concept_media_required` (no interrupt). Verify completed/rejected status against its exact terminal decision and markers.
4. Checkpoint bindings contain only IDs/digests, round, safe stage statuses and bounded codes/budgets. Recover in order: verified package/receipt; then persisted round DTO plus existing gateway result/attempt identity; then new dispatch using the registered seed and pinned policy if no existing result or ambiguous attempt. Instantiate a structured provider only if a new external attempt is needed. Inspections and approval replay do not load live adapters. An already registered run checks the public selectors and any explicitly supplied expected digests before reading paths or configuration. Identical duplicates may omit invocation-only file flags; they return status and never rebind from changed local files. Changed selectors/digests conflict; changed source content needs a new run. `--continue` uses committed snapshots, not invocation paths. Validate/commit seed and binding atomically before this guarantee applies; an unregistered fresh start requires its source files.
5. Extend CLI `workflow start --generation visual-development --story-plan-id SHA256 --concept-input visual_bible/inputs/brief.json --planner structured|fixture --media artist|fixture` alongside existing base args. Require `--fixture-replies PATH` only for a fresh fixture planner start and `--media-input PATH` only for a fresh artist media start; reject wrong-mode flags. Expose `workflow concepts RUN_ID [--round {0,1,2}]` with labels, descriptions/constraints, status, candidate/variant refs, asset refs and hashes, and current review, interrupt and expected revision/entry pins when pending. The latest or chosen historical package is readable without the saver; that independent path must omit the active interrupt rather than invent it when the checkpoint is unavailable. Direct an operator to `workflow status` for live review state.
6. Expose `workflow concept-media RUN_ID --round N --asset UUID --asset-version N` to stream a verified PNG on stdout for an exact asset in that run and round, with no workspace paths accepted or returned. Resolve through the package/repository, verify the entire bounded blob before writing bytes, and return sanitized errors on stderr with no partial stdout. Expose `workflow concept-decide RUN_ID --interrupt-id ID --decision-file PATH`; read owned strict JSON under `visual_bible/inputs/`. Do not route concept decisions through the legacy `--decision approve|reject` flags. Use `transport.workflow_runtime` for all CLI assembly and preserve the shape of legacy usage reports.

### Required Interfaces and Contracts

Save each package before its pointer, and the intent before sending a resume command. Independent reads use the existing revision/effects reader pattern; for published new approvals verify creative payload before reporting success. Use existing CLI exit classes: bad input maps to validation; stale/unready/limit to conflict (2); storage failure uses existing storage exit.

### Requirement Evidence

Original Request §§5–7, 10–11; index cases A–E; v1-03 runtime, v1-06 opt-in route precedent.

### Error Handling and Logging

Reuse fixed workflow logging. DEBUG `concept_round_resumed` and INFO `concept_waiting_for_review`/`concept_run_completed` with run/stage/round/status/error code, with safe allowlist updates if required. Never log interrupt payloads or review notes.

### Tests

Real SQLite saver and fresh-process CLI: inspect/compare and read an exact PNG; reject and revise then approve; inject crashes after round projection, gateway result, package, intent, creative commit and receipt but before checkpoint; remove original inputs and verify the correct continuation; assert changed selectors/digest and duplicate paths do not rebind; replay an old revise at a newer interrupt without consuming it. Cover max rounds, unavailable media, stale/wrong IDs, bad stored media (empty binary stdout), status/provider-free package inspection, checkpoint allowlist, missing checkpoint and tracing suppression on resume. Run legacy modes with old checkpoints and their existing approval cases.

### Acceptance Criteria

`v1-07-concept-art-visual-development` can pause, inspect, revise and approve on the ordinary CLI and recover an explicitly authorized decision after restart without duplicate effects.

### Verification

`python -m pytest -q tests/test_concept_workflow.py tests/test_chapter_workflow.py tests/test_workflow_restart.py tests/test_workflow_checkpoints.py tests/test_cli.py`

## Phase Risks and Mitigations

- Runner and creative catalog commit separately. Intent precedes CAS; verify the deterministic revision independently before acknowledging effects.
- Re-entering an interrupted node can replay its preamble. Keep that preamble read-only and apply the intent idempotently after interrupt return.

## Phase Completion Checklist

- Tasks 5–7 meet acceptance criteria; run their verification commands and update only the [v1-07-concept-art-visual-development index](index.md).
