# Phase 3: Planning workflow and independent artifact publication

Plan: [v1-05-script-narrative-planning](index.md)

Tasks: 5–6

Depends on: Tasks 1–4

## Objective

Deliver a CLI-accessible planning-only run that publishes a versioned StoryPlan and can recover without redoing dispatched work or touching the creative revision.

## Current-Code Evidence

| Path | Symbols | Why it matters |
| --- | --- | --- |
| `src/nemu_graph/services/workflow_runs.py`, `src/nemu_graph/services/workflow_effects.py` | `StartWorkflow`, `GenerationBinding`, `compute_effect_key`, `ArtifactPointer` | Registration and effect contracts are versioned, and receipt IDs are not publication IDs. |
| `src/nemu_graph/transport/workflow_runtime.py` | `open_workflow_service`, `_StructuredStageProducer`, `_LazyProvider` | Source, provider and database composition stay here; provider should remain lazy on readback and replay. |
| `src/nemu_graph/workflows/chapter_workflow.py`, `src/nemu_graph/workflows/workflow_nodes.py`, `src/nemu_graph/workflows/workflow_state.py` | `build_chapter_graph`, `_STAGE_PREREQUISITES`, `_validate_marker`, `StageNodes._run_stage`, `validate_state_shape` | Keep the existing stage set and receipt-first verification; adapt completion only for the new recipe. |
| `src/nemu_graph/workflows/workflow_runtime.py`, `src/nemu_graph/repositories/workflow_sqlite.py` | `_start_with_session`, `_resume_with_graph`, `_request_payload`, `_decode_request`, `_has_any_progress` | Duplicate-start, prior-schema decoding, and missing checkpoint behavior are compatibility gates. |
| `src/nemu_graph/repositories/sqlite.py`, `src/nemu_graph/domain/revisions.py` | `_commit_project`, `ArtifactKind` | Creative revision publishing advances head and the media port is unsuitable for independent StoryPlan storage. |
| `src/nemu_graph/cli.py`, `tests/test_chapter_workflow.py`, `tests/test_workflow_restart.py`, `tests/test_cli.py` | `_build_workflow_parser`, `_workflow`, existing fixture-driven and restart scenarios | Acceptance should use normal entry points and the real SQLite saver. |

## Files to Change

| Path | Action | Required change |
| --- | --- | --- |
| `src/nemu_graph/services/workflow_runs.py`, `src/nemu_graph/services/workflow_effects.py` | Modify | New run selector and policy binding, plus a narrow StoryPlan store/read contract. |
| `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/transport/story_plan_runtime.py` | Modify/create | Compose the recipe and implement the source/segment/scene gateway adapters against injected ports. |
| `src/nemu_graph/workflows/chapter_workflow.py`, `src/nemu_graph/workflows/workflow_nodes.py`, `src/nemu_graph/workflows/workflow_runtime.py` | Modify | Conditional terminal route, production/recovery of safe receipts and read-only plan access. |
| `src/nemu_graph/repositories/workflow_sqlite.py` | Modify | Specify publication, parse and diagnostics tables for Task 4's v5 migration; implement their adapters in Task 5. |
| `src/nemu_graph/cli.py` | Modify | Configure start and read commands and limit new diagnostic output to this recipe. |
| `tests/test_story_plan_workflow.py`, `tests/test_workflow_restart.py`, `tests/test_cli.py` | Create/modify | Pinned-source workflow, failure reports, CLI and process restart acceptance. |
| `docs/workflow-runtime.md`, `docs/project-format.md` | Modify via `/aif-docs` | Command, behavior matrix, grammar, version and storage guarantees. |

## Task 5: Wire a planning-only recipe and publish immutable artifacts

### Intent

Complete planning through the real LangGraph path and make the artifact independently retrievable even when no panels are ever generated.

### Implementation Steps

1. Add generation mode `story-plan` to `StartWorkflow`, valid only with `mode=structural`, no concept/approval flags, and effective `StoryPlanOptions`. Version its request encoding separately (run request v3 and generation binding v4). Bind `markdown` source kind, exact file digest, effective options, recipe revision and v1-04 provider policy at registration; do not persist the input path. Validate agreement between request and binding (including options) in `_require_generation_binding`, extend `_graph` and `compute_effect_key` explicitly for this mode, and preserve offline and `structured` encodings and keys byte-for-byte. A new registration requires a bounded owned `.md` read and configured policy; matching duplicate start follows `_start_with_session` and projects an existing checkpoint without advancing it. A registration without checkpoint or durable progress may bootstrap only with matching source and policy. Changed selectors require a new run. Resume uses the persisted policy to reproduce unit inputs and only resolves live provider configuration if dispatch is needed; fail closed on policy drift before new dispatch.
2. Inject story-plan producers through `open_workflow_service`. Retain `load → script_parse → narrative_plan`; compile the narrative node's success route to `END` for this pinned recipe, preserving all legacy routes and stage names. Make `StageNodes` set the run's completed outcome on successful `narrative_plan` for this recipe only; downstream stages report skipped (versus planning failure, where they have not run). Keep checkpoint shape and allowed state data unchanged.
3. The `script_parse` producer runs Task 1 and Task 3 segmentation; commit safe versioned parse metadata (ledger digests and canonical ranges, no raw source) in a bounded repository record keyed by run and recipe-specific stage identity. Return a marker with only an opaque record identifier and digest. The `narrative_plan` producer verifies that record, re-reads the pinned source when needed, rebuilds/verifies anchors and selected scene partitions, recovers or generates units in source order, assembles and validates `StoryPlan`, and publishes it before returning its marker. New graph receipt identities include the recipe binding, ordered prerequisites, and the pinned IDs/digests. Add explicit marker validation for both kinds; keep structured-v1 markers intact.
4. Consume the tables created by Task 4: `workflow_story_plan_parse` (one row per run, unique parse effect key, metadata version, digest and canonical anchor/range bytes); `workflow_story_plan` (`plan_id` lowercase SHA-256 of canonical bytes, project/chapter/base revision IDs, schema version, payload); `workflow_story_plan_run` (run primary key, unique narrative effect key, foreign-key plan ID); and `workflow_story_plan_failure` (run primary key, failed stage, terminal safe error code, bounded canonical findings and overflow flag), with run foreign keys for all run-owned rows. Limit parse metadata and artifact bytes to 512 KiB each; reject overflow, and cap terminal findings to the first 32 in event order. Persist the terminal failure record even when findings are empty, before updating the checkpoint; replay an existing failure record before any new work. A run with a committed plan cannot also gain a terminal failure record. Implement `StoryPlanStore.publish(run_id, effect_key, plan)` as one content-and-link transaction; exact replay returns the same reference, conflicts fail closed. Validate canonical bytes, digest, provenance and typed invariants before exposure. Identical provenance and bytes deduplicate across runs. Exclude run IDs, time, usage and cache disposition from the artifact; keep its version axis independent.
5. On parse receipt replay verify the backing metadata and match its digest and run/effect ID. On narrative replay with no receipt, verify the existing plan association and reconstruct the exact safe marker before opening source or provider. After scene-result commit but before publication, require the pinned source for final assembly; recover committed units without redispatch. `StageNodes._run_stage` validates backing storage on receipt reuse. Add the same plan/association/receipt validation to `LangGraphWorkflowRunService._project` for a completed story-plan checkpoint, since duplicate start, `status` and completed `resume` can return without invoking a node. Verify the checkpoint's narrative pointer selects the committed receipt. If a receipt write fails after publication, surface an interrupted/recoverable run so `resume --continue` can finish the receipt; never mark terminal failed merely because that acknowledgment was lost. Keep validation read-only on projection.
6. Update both `_has_any_progress` (missing shared saver) and `_has_progress` (missing per-run thread) to include registered units, parse records, terminal failure records and plan associations; do not count unassociated cache or content rows as run progress. A missing checkpoint with durable progress blocks start/resume, while standalone plan read by ID or run ID uses an effects-only read-only repository path that does not open or require a saver. No writes to `state.sqlite3`, revision directories, assets or artist-owned files; no visual stages run.

### Required Interfaces and Contracts

- Define `StoryPlanStore` in `services/workflow_effects.py` so the repository may implement it under the existing import allowlist. Expose `publish`, `get_by_id` and `get_for_run`; typed plans are returned from a read-only service. `StoryPlanRef` carries the plan ID, pinned revision ID and schema version; `ArtifactPointer` remains a checkpoint-safe effect reference. The per-run terminal failure record is separate from artifact content and checkpoint history.
- `resume --continue` with no path when source is needed, or with a digest mismatch, returns a fixed input/conflict error without converting a resumable checkpoint into a terminal failure; retry with the pinned bytes. Committed publication replay and completed reads need neither source nor credentials. Check an unresolved unit intent before attempting any new sends; keep it terminal regardless of a replacement source or provider.

### Requirement Evidence

- Original Request: LangGraph integration, cache use, independent versioned StoryPlan and no image/geometry stages; manifest cases A–H. `.ai-factory/RULES.md`, `docs/workflow-runtime.md` §§ Process and storage model, Restart and recovery policy, Cache, receipts, and restart; `docs/project-format.md` §§ Version axes and Publication and reads.

### Error Handling and Logging

- Use fixed source-mismatch, invalid-input, workflow conflict and storage-corruption errors. Return failures before registration in the start response; for registered runs, persist safe blocking findings before marking failure, using a fixed code, severity and event/line/byte ranges as available. Never clear terminal uncertainty on resume. DEBUG counts, stage and disposition; WARN fixed terminal error code or missing dependency, never source, path, dialogue, provider payload or raw exception.

### Tests

- `tests/test_story_plan_workflow.py` and `tests/test_workflow_restart.py`: registration-only retry with original source; prior state/receipt byte identity; missing or wrong source on pending resume then success with pinned bytes; missing credentials with committed outputs versus policy drift before new dispatch; resumable receipt-write fault and process loss before/after publication; completed start/status/resume with missing or corrupt association, receipt or plan; independent reads without a saver; missing shared saver and missing thread with durable progress; unchanged revision head and files.

### Acceptance Criteria

- `v1-05-script-narrative-planning` completes at `narrative_plan`, publishes a typed artifact once per run, and can recover after a committed publication without source or provider access. No failed run publishes a partial plan.

### Verification

- `python -m pytest tests/test_story_plan_workflow.py tests/test_workflow_restart.py tests/test_project_persistence.py tests/test_boundaries.py` — real SQLite/revision compatibility and read checks pass offline.

## Task 6: Expose CLI inputs and verify the fixture workflow

### Intent

Make author controls and source-anchored failures usable through the normal entry point and prove the entire recipe offline.

### Implementation Steps

1. In `cli.py` add `workflow start ... --generation story-plan --script-path scripts/chapter.md [--scene-boundaries hybrid|explicit] [--scene-boundary-line N ...] [--max-pages N]`. Require the path for new registration at the service boundary; duplicate starts of registered runs may omit it. Reject new option flags in other modes and approval resumes for story-plan. Keep `workflow resume ... --continue [--script-path ...]`; options cannot change. Existing start/resume/status keep their status JSON and existing exit/cancellation behavior, including status on a terminal node failure. For source/option errors raised before registration, emit the safe diagnostic JSON described below on stderr in the story-plan start path only; preserve the existing invalid-data exit class. Argparse syntax errors retain its normal usage output.
2. Add `nemu workflow story-plan --project-root ROOT (--run-id UUID | --plan-id SHA256)` through `transport/workflow_runtime.py`. Print `{"plan_id": ..., "story_plan": ...}` to stdout and exit 0 on success. For failures print exactly one diagnostic JSON object to stderr with `error_code`, `findings` (each `code`, `severity`, `event_ids`, `spans`, and fixed `remediation` code), and `findings_truncated`, with no stdout. Use `not_found` for absent plan/run, `story_plan_not_ready` for a known unpublished nonfailed planning run, the recorded safe error code for terminal failure, and `storage_error` for a corrupt publication. Map not-ready to the existing conflict exit class; map other codes through the existing workflow failure exit classes. Reject a non-planning run with `invalid_data`; do not expose source lines or raw provider/error strings in diagnostics. Return successful advisories inside the typed plan.
3. Use `tests/support.py` fixture publication helpers with `tests/fixtures/example-project-v2/`; copy `tests/fixtures/chapter-story-plan.md` to a test project's `scripts/`, and inject `FixtureLLMProvider` via the transport seam. Drive mixed explicit/hybrid handling, multiple pages and authored dialogue, compare anchors against the source bytes, inspect character/location/prop/style requirements and a reveal, and verify no concept activity. Test `tests/fixtures/chapter-script.txt` through the existing structured route as a compatibility case; additionally use its three lines as an unheaded Markdown input to verify source provenance and opaque Japanese dialogue handling.
4. With `/aif-docs`, document the Markdown grammar and boundary options, cap/defaults and page algorithm, ownership and resume behavior, safe diagnostics, cache invalidation rules, artifact/DB version axes, and the visual-requirement handoff. Demonstrate an explicit provider opt-in invocation plus a provider-free read. Leave roadmap renumbering to its owner; no milestone checkbox changes.

### Required Interfaces and Contracts

- CLI machine-readable output reports plan ID, schema version (in the body), source digest and source anchors; failure output uses fixed codes such as `ambiguous_segmentation`, `dropped_dialogue`, `dialogue_rewrite` and `unsupported_assumption` where applicable. Reports do not expose an inferred replacement line.
- The acceptance workflow requires no network, provider token or image backend. Use valid deterministic mocked replies and count attempted gateway transports; a fresh run after an unrelated scene edit calls the provider only for affected scene/segmentation units.

### Requirement Evidence

- Original Request acceptance, manifest cases A–H; `docs/workflow-runtime.md` §§ CLI, Failure, repair, and accounting and Exit codes and cancellation; `tests/fixtures/example-project-v2/` supplies real shipped catalog and revision content.

### Error Handling and Logging

- Follow existing CLI exit classes; preserve provider/workflow error codes and expose actionable safe findings to the caller. DEBUG command kind, run outcome and counts; WARN fixed validation/corruption code; do not log StoryPlan output bodies, identifiers derived from secret prompts, script paths, or raw errors.

### Tests

- Add CLI tests for typed read by run and ID with no settings or saver, stderr JSON fields and exit classes for invalid/unready/missing/corrupt inputs, terminal ambiguity and omitted-dialogue reports including anchored findings, and preserved status output on terminal node failures. Assert stable multi-page output and unchanged-scene cache hits through the normal workflow; retain legacy offline and structured CLI cases.

### Acceptance Criteria

- `v1-05-script-narrative-planning` produces a validated multi-page fixture StoryPlan with zero untraced source events; invalid/ambiguous inputs produce safe reports and no published plan. All acceptance tests use a mocked LLM and sockets disabled.

### Verification

- `python -m pytest` — full offline suite passes.
- `python -m ruff check src tests` and `python -m mypy` — lint and strict type checks pass.
- Verify documented examples match the CLI parser and no planning-run scenario changes revision head or schedules visual work.

## Phase Risks and Mitigations

- Publishing after updating the checkpoint would risk completion with no plan. Commit the artifact and run link first and prove replay at the receipt boundary.
- Adding a graph stage would change historical state validation. Reuse existing stage names and bind behavior to the registered recipe.

## Phase Completion Checklist

- Verify Tasks 5–6 and update only the checkboxes in the `v1-05-script-narrative-planning` manifest.
