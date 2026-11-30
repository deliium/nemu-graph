# Phase 3: Durable publication and workflow handoff

Plan: [v1-06-visual-continuity](index.md) · Tasks: 4–6 · Depends on: Tasks 1–3.

## Objective

Run deterministic continuity over a published StoryPlan by explicit selection, with restart-safe artifact reads, complete invalidation, and an offline fixture route.

## Current-Code Evidence

| Path | Symbols | Reuse |
| --- | --- | --- |
| `src/nemu_graph/services/workflow_runs.py`, `src/nemu_graph/services/workflow_effects.py` | `StartWorkflow`, `WorkflowService`, `StoryPlanStore`, `EffectReceipt`, `compute_effect_key` | Request versioning, ports and safe workflow identity. |
| `src/nemu_graph/repositories/workflow_sqlite.py` | `_RunStore`, `_StoryPlanStore`, `_migrate_effects`, `SQLiteWorkflowStorage.open_story_plan_read` | Independent artifact and link tables, read-only opens, transactional advances. |
| `src/nemu_graph/repositories/script_inputs.py` | `load_markdown_source`, `_read_owned_text` | Explicit bounded owned reads; no source discovery. |
| `src/nemu_graph/workflows/chapter_workflow.py`, `src/nemu_graph/workflows/workflow_nodes.py` | `build_chapter_graph`, `_prerequisites`, `StageNodes._run_stage`, `_mark_done` | Use the existing `continuity` stage and official SQLite saver. |
| `src/nemu_graph/workflows/workflow_runtime.py`, `src/nemu_graph/transport/workflow_runtime.py` | workflow service `start/status/resume`, `open_workflow_service`, `read_story_plan` | Reuse runtime locks, producer factory and independent read entrypoint. |
| `tests/test_story_plan_workflow.py`, `tests/test_workflow_restart.py` | Published-plan and restart integration tests | Real SQLite, stubbed provider only for producing the prerequisite plan. |

## Files to Change

| Path | Action | Responsibility |
| --- | --- | --- |
| `src/nemu_graph/services/workflow_runs.py`, `src/nemu_graph/services/workflow_effects.py` | Modify | Safe immutable selectors, continuity result/store port, versioned identity. |
| `src/nemu_graph/repositories/workflow_sqlite.py`, `src/nemu_graph/repositories/script_inputs.py` | Modify | Additive v6 artifact/link storage, request codec, owned JSON reader. |
| `src/nemu_graph/workflows/chapter_workflow.py`, `src/nemu_graph/workflows/workflow_nodes.py`, `src/nemu_graph/workflows/workflow_runtime.py`, `src/nemu_graph/workflows/workflow_state.py` | Modify | Explicit recipe, stage restore and completion checks. |
| `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/cli.py`, `src/nemu_graph/errors.py` | Modify | Composition, command parsing, independent artifact reads and fixed error codes. |
| `tests/test_continuity_workflow.py`, `docs/project-format.md`, `docs/workflow-runtime.md` | Create tests; modify docs | Real storage/CLI verification and operational contract. |

## Task 4: Add immutable publication and invalidation

### Intent

Version continuity separately from the creative schema, with transactional run linkage and verified historical reads.

### Implementation Steps

1. Extend `StartWorkflow` with `ContinuityRunInputs(story_plan_run_id, story_plan_id, input_sha256, storyboard_sha256, catalog_sha256, recipe_version=1)` in `services/workflow_runs.py`, valid only in generation mode `visual-continuity`. Require `structural`, no concept/approval flags or StoryPlan options. Store v4 canonical request JSON for this recipe only in `_request_payload`/`_decode_request`; keep prior request encoding identical. Obtain `storyboard_sha256` and `catalog_sha256` from the pinned revision's manifest, using the `project_codec` canonical normalized `AssetManifest` digest for the legacy catalog. Verify pinned digests against the revision on the execution path; persist the digest, not the catalog or storyboard.
2. In `services/workflow_effects.py` add `ContinuityStore.publish(run_id, effect_key, artifact)`, `get_for_run(run_id) -> PublishedContinuity | None`, and `has_publication(run_id)` for progress checks. Extend `compute_effect_key` only for the new recipe's `continuity` stage: use the pinned storyboard digest and an empty same-run upstream receipt sequence, adding a namespaced v1 block with story plan artifact digest, source evidence digest, catalog digest and recipe version. The StoryPlan run UUID selects the source run and participates in request equality; content identity uses the StoryPlan digest. Artifact content includes project/chapter/base revision, storyboard/plan/evidence/catalog digests, and schema and recipe versions, but no run ID, timestamp, renderer/config, or filesystem path.
3. Add v6 tables at the v5 story-plan baseline in `repositories/workflow_sqlite.py`: `workflow_continuity_artifact (continuity_id TEXT PRIMARY KEY, schema_version INTEGER NOT NULL, payload BLOB NOT NULL)` and `workflow_continuity_publication (run_id TEXT PRIMARY KEY REFERENCES workflow_run, effect_key TEXT NOT NULL UNIQUE, continuity_id TEXT NOT NULL REFERENCES workflow_continuity_artifact)`. Keep `GENERATION_STORY_PLAN_STORAGE_VERSION = 5` explicitly in `_validate_effects_schema` after advancing `STORAGE_SCHEMA_VERSION` to 6. Update `_initialize_effects`, `_migrate_effects`, and `_has_any_progress` (version-gated query for a publication); update `WorkflowSessionPort` and concrete `WorkflowSession` to supply the continuity store. Add a read-only open with no saver, project write gate or migration. For a v1–v5 database, query the run registry without looking for continuity tables; the continuity lookup returns `not_found` for missing or other-mode runs. A v4 visual-continuity request found below effects schema v6 is invalid storage.
4. In one transaction write/deduplicate canonical bytes and the run link. On write and read, recompute the expected effect key from the registered request and verify it equals the link; verify scope, provenance, SHA-256, supported schema and strict canonical re-encode. On an identical replay verify stored bytes before returning success; a different link or inconsistent bytes is `storage_error`. Use a read transaction or a single-query projection for request/link/body verification; distinguish a missing link from a dangling link. Reads through status also compare the stage receipt's effect key and content ID. Do not put snapshots in checkpoints or in receipt payloads; the new marker adds only continuity ID and schema version to the standard envelope.
5. Treat changes in StoryPlan, authored input, revision/catalog, or recipe as a new run. Reject reusing a run UUID with changed inputs (`workflow_conflict`). Keep historical artifacts independently readable. Recompute the full timeline on new inputs: forward state and recurring locations make local-only cache invalidation unsafe. Identical results under identical provenance deduplicate by content across runs.

### Required Interfaces and Contracts

- No changes to `Project`, `AssetManifest`, storyboard/manifest encoding, creative `user_version`, or existing StoryPlan codec. No creative HEAD advancement or file writes to artist-owned data.
- Missing publication is `not_found` for an unknown or other-mode run and `continuity_not_ready` for a registered nonpublished continuity run. A receipt without a backing link, a dangling link, or mismatched digest/key is `storage_error`. Independent reads check a stored receipt when present, but a valid publication without a receipt is already readable during the acknowledgment window.

### Requirement Evidence

Original Request (schema dependencies and revision invalidation); Requirements Reconciliation E–G; `.ai-factory/RULES.md` (safe idempotency and repository ownership); `docs/project-format.md` §§ Version axes, Publication and reads; `docs/workflow-runtime.md` § Unit cache and restart.

### Error Handling and Logging

Follow existing migration INFO `workflow_storage_migrated` and emit DEBUG `continuity_published`/`continuity_replayed` with allowlisted `run_id`, `stage`, `artifact_id`. Raise sanitized `StorageError` on SQLite errors/corruption; rollback the whole publication transaction, and classify a mismatched caller registration as `workflow_conflict`.

### Tests

Add storage tests in `tests/test_continuity_workflow.py` for v5 read-only access and v5→v6 using a published StoryPlan, migrations from each supported v1–v4 version, same-input deduplication across runs, atomic rollback, wrong effect key, historical reads across revision/approval changes, receipt/link mismatch and corrupt/missing bodies. Verify v5 stays v5 on read and older creative fixture bytes and HEAD are retained.

### Acceptance Criteria

`v1-06-visual-continuity` has a verified independent artifact; changed inputs never return a stale artifact, and prior artifacts remain readable.

### Verification

`python -m pytest -q tests/test_continuity_workflow.py -k "storage or invalidation or migration"` — verified bytes and migrations pass offline.

## Task 5: Run and recover continuity in LangGraph

### Intent

Offer an explicit renderer-free workflow over an already published plan without changing the v1-03 and v1-04 default routes or the v1-05 terminal behavior.

### Implementation Steps

1. Add `load_continuity_source(workspace, relative_path)` in `repositories/script_inputs.py` using the owned-file pattern: canonical caller-supplied `.json` path under `scripts/`, rejecting symlinks and nonregular files, bounded 1 MiB strict UTF-8, returning exact bytes and SHA-256. Fresh-start transport pins the bytes and obtains the external StoryPlan via `StoryPlanStore` by its run. Require the exact artifact ID in the document and same project/chapter/base revision; validate these pins before registration. Reject StoryPlan options, renderer selection and approval for this mode. Do not start the source plan run, parse its Markdown again, or instantiate its provider.
2. In `build_chapter_graph`, use `load → continuity → END` for `visual-continuity`, retaining failure/retry routing and extending the `load` route map. Make `_prerequisites` select by bound `StartWorkflow`: require `load == "done"` (not merely `skipped`) in the new recipe without creating a load receipt. Set all other stages to `skipped` at `initial_stage_statuses` for the new mode and mark completion only when continuity succeeds. Add a `continuity_binding_sha256` checkpoint field only for this recipe; derive it from the canonical pinned request selectors and compare it in `_binding_matches`. Preserve old checkpoint shape and routes. Report zero provider usage without creating a generation ledger entry.
3. Inject a continuity-only producer factory and store through `WorkflowRuntime`/`StageDeps`. In `LangGraphWorkflowRunService._binding_for_start` bypass the provider binding factory for this recipe; `_graph` selects the continuity factory without consulting live provider/renderer settings. Add a strict `visual_continuity_v1` discriminator to `_validate_marker` that is accepted only for this recipe/stage, with exact continuity digest and schema version; reject a legacy/stub marker for this recipe. Validate same-run receipt/backing first. If only the publication exists, verify the key and reconstruct the marker before opening evidence or StoryPlan. Otherwise load only digest-matching evidence and the exact published StoryPlan, reduce/enrich, publish and return the marker. Add the same backing checks to completed `_project` status. No independent artifact read instantiates a saver, provider or renderer.
4. If publication succeeds but receipt storage or checkpoint acknowledgment fails, use the existing interruption path and let `resume --continue` acknowledge it without fresh source or publication. Treat a publication alone as durable progress in both `LangGraphWorkflowRunService._has_progress` and repository `_has_any_progress`; a missing checkpoint with progress is `storage_error`, while the independent artifact read still succeeds. Registration-only or pending analysis can resume with matching evidence; missing or changed evidence yields recoverable `workflow_conflict` without consuming retries, writing findings, or overwriting pins. Syntactically invalid or oversized input on fresh start fails before registration; a semantically invalid fact set that reaches the stage fails with a safe terminal code and no artifact. Valid contradictions remain findings on a completed run.
5. Thread `continuity_input_path` as a separate optional invocation-only keyword through the `WorkflowRunService` protocol and `start`/`resume`; keep `script_path` behavior unchanged. Forward raw bytes only within source adapters/producer; never store the path. Validate wrong-mode invocation options in service and CLI. Recheck registration equality under the existing project gate; fixed settings, status/history and safe logging stay within the existing runtime.

### Required Interfaces and Contracts

- Transport resolves an explicit source only for fresh execution or pending analysis, and passes the typed bytes via dependency injection. The immutable registered request can be inspected even if the caller later moves or deletes the file.
- Existing offline, structured, and story-plan tests must pass unchanged; new mode does not reinterpret the v1-04 advisory report or mutate story-plan status/usage.

### Requirement Evidence

Original Request (v1-03/v1-04 integration, offline deterministic operation, error recovery); Requirements Reconciliation A, E–G; `docs/workflow-runtime.md` §§ Restart and recovery policy, Structured generation, Artifact and visual handoff.

### Error Handling and Logging

Reuse existing run/restart logging. Emit DEBUG `continuity_input_verified` and INFO `continuity_completed`; fixed `stage`, `run_id`, `status`, `error_code` only. No file paths, selectors containing free text, facts, prompts, or raw exceptions. Publication-to-receipt errors surface recoverable interruption; corruption is `storage_error` and never permits silent recomputation.

### Tests

Exercise registered-only restart, prepublication recovery requiring matching evidence and unchanged retries, publication-before-receipt and receipt-before-checkpoint fault injection, source deletion after commit, bad marker, altered checkpoint binding, load marked `skipped`, and publication-only with missing checkpoint. Verify status/usage and independent artifact reads using the public entrypoints, real effects DB and checkpointer. Inject a provider/renderer that fails if constructed or called in this recipe.

### Acceptance Criteria

`v1-06-visual-continuity` runs exactly `load` and `continuity`; both interruption boundaries recover a single immutable publication without external calls or duplicate receipt effects.

### Verification

`python -m pytest -q tests/test_continuity_workflow.py tests/test_chapter_workflow.py tests/test_workflow_restart.py tests/test_story_plan_workflow.py` — new and legacy routing and restart cases pass offline.

## Task 6: Expose CLI entrypoints and verify the shipped fixture

### Intent

Make author inputs, outputs and recovery usable through the normal CLI and document the feature contract.

### Implementation Steps

1. Add `nemu workflow start --generation visual-continuity --story-plan-run UUID --continuity-input scripts/chapter-continuity.json` with existing run/chapter/revision arguments. Both new flags are required on a start, including an idempotent duplicate start; the same pins reuse its status, different pins conflict. `workflow status` and committed artifact reads need no input; `workflow resume --continue` accepts `--continuity-input` only for this recipe and requires matching evidence only for uncommitted analysis. Reject `--script`, StoryPlan options and approval for this mode; reject continuity flags on other modes. Route CLI strictly through `transport.workflow_runtime`.
2. Add `nemu workflow continuity RUN_ID`, mirroring `workflow story-plan` for project selection and JSON/exit codes. Invoke `read_continuity` and return exactly one canonical JSON response with `continuity_id` and `continuity` on success. In `errors.py` add a fixed `continuity_not_ready` error and map it with `not_found` and `workflow_conflict` to the existing conflict exit class (2). Use the existing CLI failure map for invalid/storage errors; return fixed `continuity_output_limit` when the reducer rejects the artifact size and recognize it as a nonretryable continuity failure. On command failure emit one sanitized JSON diagnostic and no partial stdout. Findings in a valid artifact are schema data and do not flip the CLI exit status.
3. Run the checked-in `tests/fixtures/example-project-v2/` with `tests.support.publish_example_project` through normal entrypoints: publish a StoryPlan with mocked v1-05 replies over the checked-in chapter Markdown fixture, build owned continuity input with exact IDs/digests, and run start, status, artifact read and panel context projection. Use the multi-scene authored fixture for clothing change, prop transfer and later contradictions; exercise absent and approved references in separate fixture runs. Do not connect to a live provider or renderer.
4. Complete the mandatory `/aif-docs` checkpoint. Add JSON examples and versioning/invalidation to `docs/project-format.md`; describe commands, status, repair by authored correction/new run, restart, optional references, and the three unchanged generation paths in `docs/workflow-runtime.md`.

### Required Interfaces and Contracts

- Documentation identifies the exact `v1-06-visual-continuity` feature and distinguishes source authoring, decisions, hints, missing values and diagnostics. It describes accepted ownership and names the recipe/schema separately from creative schema versions.
- Artifact read is safe after deletion of source JSON/Markdown and independent of the running graph. Existing CLI output for unrelated routes stays compatible.

### Requirement Evidence

Original Request (offline acceptance and diagnostics); Requirements Reconciliation A–G; `docs/workflow-runtime.md` §§ CLI, Restart and recovery policy.

### Error Handling and Logging

Use CLI sanitized JSON error handling and existing logging formatter. INFO on successful completion at the workflow boundary; WARN on actionable contradictions if an aggregate event is emitted. No raw evidence in stderr or logs.

### Tests

Cover the normal CLI service with real published fixture data, legacy CLI paths, wrong-mode flags, unready/corrupt reads, output/exit semantics, authored change and contradiction diagnostics, and stable serialized bytes in repeated runs. Use `pytest-socket` configuration from `pyproject.toml`.

### Acceptance Criteria

`v1-06-visual-continuity` completes the published fixture route offline, exposes bounded diagnostics and prompt context, and preserves legacy/sanitized CLI behavior.

### Verification

- `python -m pytest -q` — all regression and scoped acceptance scenarios pass with sockets disabled.
- `python -m ruff check .`, `python -m ruff format --check .`, `python -m mypy src/nemu_graph` — project checks pass.

## Phase Risks and Mitigations

- A commit before checkpoint acknowledgment can be replayed. Recover by validated publication effect key/content ID before opening mutable inputs.
- Upstream working-tree v1-05 code is a dependency. Start from a verified already-published StoryPlan, and do not mix upstream modifications into this plan’s future local commits.

## Phase Completion Checklist

- Tasks 4–6 each pass acceptance and verification.
- Update only the [v1-06-visual-continuity index](index.md) progress ledger.
