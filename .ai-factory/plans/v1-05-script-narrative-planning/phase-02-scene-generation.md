# Phase 2: Scene decisions, allocation and durable reuse

Plan: [v1-05-script-narrative-planning](index.md)

Tasks: 3–4

Depends on: Tasks 1–2

## Objective

Use the v1-04 gateway for bounded local narrative decisions; turn valid decisions into an ordered page plan and reuse validated unchanged scene outputs across runs.

## Current-Code Evidence

| Path | Symbols | Why it matters |
| --- | --- | --- |
| `src/nemu_graph/generation/stages.py`, `src/nemu_graph/services/generation_context.py` | `StageSpec`, `StageInput`, `_fit_stage_input`, `build_narrative_plan_input` | Reuse schema/prompt and bounded context patterns; v1-04's chapter-wide contracts stay unchanged. |
| `src/nemu_graph/services/generation_gateway.py` | `GenerationContext`, `compute_cache_key`, `StructuredGenerationGateway.generate`, `recover` | Existing repair, cancellation, rate limits, result validation and recovery. |
| `src/nemu_graph/repositories/workflow_sqlite.py` | `_STAGE_START_SCHEMA`, `_GenerationStore`, `_migrate_effects` | Stage-start uniqueness currently prevents separate durable deadlines for multiple paid units in one stage. |
| `src/nemu_graph/services/generation_report.py` | `build_usage_report`, `_stage_row` | Legacy report assumes one logical result per graph stage. |

## Files to Change

| Path | Action | Required change |
| --- | --- | --- |
| `src/nemu_graph/generation/story_plan_stages.py`, `src/nemu_graph/services/story_planning.py` | Create | Versioned unit specs, scene projection and validation, allocation, assembly. |
| `src/nemu_graph/services/generation_gateway.py`, `src/nemu_graph/services/workflow_effects.py`, `src/nemu_graph/services/ports.py` | Modify | Add optional unit scope and safe validation findings to existing gateway/ledger interfaces. |
| `src/nemu_graph/repositories/workflow_sqlite.py` | Modify | Own the complete v5 initialization and upgrade, including tables consumed by Task 5; add durable unit registration, deadlines and safe findings. |
| `src/nemu_graph/services/generation_report.py`, `src/nemu_graph/services/workflow_runs.py` | Modify | Add v1-05-only unit usage; leave old DTO serialization intact. |
| `tests/test_story_planning.py`, `tests/test_story_plan_cache.py` | Create | Exercise projections, malformed model outputs, allocations and real SQLite cache identity. |

## Task 3: Validate scene-sized decisions and allocate pages

### Intent

Let the model suggest segmentation, beats and pacing under an explicit contract; only deterministic assembly may write a StoryPlan.

### Implementation Steps

1. Add versioned `segment_unheaded_v1` and `plan_scene_v1` specs in `generation/story_plan_stages.py`, using v1-04 structured JSON/schema and fixed repair categories. In `services/story_planning.py`, project unheaded hard-cut ranges as segmentation units in `hybrid`; single-event ranges are deterministic. Pass local event ordinals, types and exact event text, never chapter history or global offsets. A segmentation reply gives ordered nonempty contiguous ranges by local IDs, and an `ambiguous` list of event anchors if evidence is insufficient. Validate every local ID exactly once in original order; fail with `ambiguous_segmentation` on unresolved ambiguity after bounded repair. Reject oversized units without dropping required events; error guidance tells users to add headings or explicit boundaries.
2. Project one scene per `plan_scene_v1` call. Include exact local event content and heading label, plus only relevant version-pinned character/location/style facts from the pinned chapter or exact literal names in the scene. Include pinned chapter style constraints applicable to all its scenes; sort optional facts deterministically and use the existing reduction ladder, preserving required events and authoritative reference pairs. The chapter page cap, other scenes, global offsets, and whole-source/revision digest must not enter scene prompts. Provider output gives ordered beat ranges, emphasis, integer pacing weights `1..3`, optional preferred break after a beat, optional reveal at the beat start, opaque-event speech classification, and source-backed mention claims (`kind`, local event IDs, literal label or supplied fact ID). It has no rewritten dialogue or narrative prose fields; use a strict extra-forbid schema. Rebase local IDs only after validation.
3. Reject missing, duplicate, reordered, or cross-scene event references. Report missing explicitly spoken events as `dropped_dialogue` as well as their missing anchor, and extra dialogue replacement fields as `dialogue_rewrite`. Reject invalid fields and unknown references. For nonessential unsupported character/location/prop/style or speculative reveal claims, omit the claim and emit `unsupported_assumption` on its event anchors; evidence means exact source literal or supplied pinned fact tied to the event, and a reveal must cite an event in that beat. Flag model-classified speech without an explicit syntax marker as `ambiguous_dialogue` and anchor the full unmodified source event. Keep literal explicit speaker mentions even if no model claim is returned.
4. In `assemble_story_plan`, set `K = min(max_pages, number_of_beats, max(1, ceil(sum(weights)/3)))`. Partition the ordered beats into exactly `K` nonempty contiguous slices; do not split a beat. Use bounded dynamic programming to minimize `sum((K * page_weight - total_weight)^2)`; on equal cost prefer more requested breaks/reveal starts fulfilled, then the lexicographically earliest break vector. A reveal is recorded only at the start of a non-first page; report any unplaced requested reveal as `reveal_not_placed`. Rebase scene-local anchors, rebuild source-backed mentions/findings, then run the Task 2 validator. Allocation is deterministic across cache and provider paths and runs again when the cap changes.

### Required Interfaces and Contracts

- `build_segmentation_unit`, `build_scene_unit` and `assemble_story_plan` operate on immutable DTOs and return typed decisions, findings or `StoryPlan`. Each provider unit has an input/spec digest; all local IDs start at one. Keep candidate normalization separate from a normalized-output validator shared by fresh replies, cache hits and same-run recovery. Cache accepted decisions and sanitized advisory codes with local event anchors; a rejected claim's raw text is never stored. Rebase advisories only when assembling against the current source. Publication recovery (Task 5) reads the already-validated artifact and needs no unit projection.
- A segmentation change can change scene identity; only scenes with identical projected inputs qualify as unchanged. Do not infer dialogue rewrites, final page geometry or concept assets.

### Requirement Evidence

- Original Request: deterministic syntax plus assisted ambiguity, pacing, page allocation and visual requirements; manifest cases A–F. `docs/workflow-runtime.md` §§ Stages, context, and budgets; Failure, repair, and accounting govern input admission and repair.

### Error Handling and Logging

- Route invalid complete replies through the existing bounded repair path. Capture fixed validation codes and bounded local coordinates per definitive invalid attempt; map them to original line ranges for user-visible reports. After successful repair report findings from the accepted output; do not report repaired omissions as final plan defects. DEBUG unit kind, ordinal, input estimate and outcome; WARN safe terminal code. No source, catalog names, raw model output or prompts in logs.

### Tests

- `tests/test_story_planning.py`: malformed segmentation, local ID overlap/order/coverage, dropped and extra-field dialogue, unsupported mentions and reveal anchors, strict ceilings, explicit-mode no segmentation calls, deterministic optimal/tied allocations, cap 1 and higher caps, same-content rebasing, preserved source dialogue and visual evidence using seeded v2 catalog facts.

### Acceptance Criteria

- `v1-05-script-narrative-planning` produces the same valid page plan for the same accepted scene decisions, with actionable findings for ambiguous input and no unsupported suggestion silently adopted.

### Verification

- `python -m pytest tests/test_story_planning.py tests/test_generation_context.py` — new and old context/decision contracts pass offline.

## Task 4: Persist generation units and reuse unchanged scenes

### Intent

Guarantee that batching inherits v1-04's durable dispatch behavior and that source edits do not invalidate unrelated scene decisions.

### Implementation Steps

1. Extend `GenerationContext` with an optional `GenerationUnit` (kind, ordinal, input digest and exact local source digest). For story-plan units derive an effect key with a new namespace from run ID, graph stage, unit kind and ordinal, pinned project/chapter/revision, source digest, binding fingerprint, and ordered input/spec digests. For the cross-run cache use a separate namespace keyed by project/chapter, unit kind, exact local bytes digest, projected facts and context digest, messages/template/schema, and non-secret provider policy identity. Omit run/revision IDs, whole-source digest, unit positions and page cap from this cache key; relevant pinned fact versions remain part of the context. Preserve the old `compute_cache_key` behavior exactly when there is no unit.
2. Own the entire v5 layout in `_initialize_effects`, `_validate_effects_schema` and `_migrate_effects`. Under the writer gate bring v1–v3 through their existing ledger, stage-start and metrics steps; accept v4 explicitly for read-only inspection and upgrade. Rebuild `workflow_generation_stage_start` with `unit_slot NOT NULL DEFAULT 0` and uniqueness `(run_id, stage, unit_slot)`; copy all prior rows to slot 0 without changing keys or timestamps. In the same transaction create unit registration, attempt findings, and all parse/artifact/run-link/run-findings tables specified in Task 5, then set `user_version=5` last. Initialize fresh databases with the same final layout. Roll back DDL, copies and schema version together on error; never migrate during a read.
3. Register units by effect key and unique `(run_id, graph_stage, slot)` with kind, ordered input/spec digests, expected cache key, and bounded local-to-source coordinate map (no text). Require both keys to identify the same complete row on replay, including the expected cache key; reject a conflicting fingerprint, slot or effect linkage before reading cache or calling the provider. Use registered slots for deadlines; use slot 0 for legacy runs. Recover a verified exact result first, fail closed on unresolved attempts, then check shared cache and only then reserve/dispatch. In `_recover` and `_from_cache`, validate the normalized result against the reproduced pinned local projection from Task 3 and match the registered cache key, rather than accepting the result's stored key as its own evidence. Corrupt/misbound rows are storage errors, never repairable replies or misses. Commit a valid normalized payload, result and successful attempt together; atomically finalize definitive invalid attempts with only safe codes and local coordinates. Preserve per-unit gateway limits and shared project quota.
4. Add a `units` list only for v1-05 `workflow usage`. Each entry is ordered by graph stage then slot and contains `stage`, `slot`, `kind` and the existing `StageUsage` fields, grouped by effect key. For stage rollup, `cache_hit` means any unit hit; disposition precedence is unresolved, failed, in progress, completed if there was a paid success, cache hit if every observed result was a hit, otherwise not started; use stage status to distinguish a partly completed stage from a terminal one. Order attempt records by unit slot and unit-local attempt number, include the slot and keep ordinals local. Reuse v1-04 per-field known subtotals and completeness logic across actual attempt records; cache hits contribute zero cost and no token observations, missing paid measurements remain unknown, elapsed/lookup totals are null when any applicable observation is missing. Leave legacy JSON and meanings unchanged.

### Required Interfaces and Contracts

- A local cache entry is immutable and hash-verified. A migrated legacy row or a registered scene in a different position cannot become a v1-05 replay identity by accident. A replay uses exact registered unit identity, not the most recent cache entry.
- A new run is required for changed source or options; a resumed run with incompatible source/options cannot silently adopt new values. Persisted unit/finding coordinates do not affect reuse.

### Requirement Evidence

- Original Request: cache unchanged outputs and scene-sized batches. Manifest cases B–G. `.ai-factory/RULES.md` requires idempotency and forbids ambiguous resends; `docs/workflow-runtime.md` §§ Cache, receipts, and restart and Usage define gateway accounting and legacy compatibility.

### Error Handling and Logging

- Conflicting registration, corrupt cache bytes, or missing dependency state fail closed with stable storage/workflow codes. Use DEBUG lookup hit/miss, unit kind, ordinal and elapsed milliseconds, WARN unresolved/corrupt state; no raw exceptions, content, keys, or paths.

### Tests

- `tests/test_story_plan_cache.py`: seed v1–v4 layouts, compare read-only schema/version before and after inspection, migrate each under the real writer and inject rollback before the version bump. Compare fresh and migrated v5 layouts; resume a legacy registration with unchanged key/receipt framing. Cover edits, insert/reorder, duplicates, caps, relevant inputs causing misses, conflicting unit slots, semantically invalid but well-formed cache bodies, wrong cache associations, and advisory anchors rebased on fresh/hit/recovered paths. Exercise mixed hit/paid/unknown usage and a stage interrupted after only some units; compare old usage JSON.

### Acceptance Criteria

- `v1-05-script-narrative-planning` reuses unchanged validated scene decisions after an unrelated edit and never resends a possibly executed unit after restart. Cache hits and misses are independently visible.

### Verification

- `python -m pytest tests/test_story_plan_cache.py tests/test_workflow_restart.py tests/test_boundaries.py` — real-store replay and compatibility pass offline.

## Phase Risks and Mitigations

- A whole-chapter digest in the scene cache key would make batching ineffective. Test edits and reordering through concrete key computation and the normal graph.
- A repeated scene can share a cache record but cannot share an effect or result identity. Use separate local output cache and run-unit keys.

## Phase Completion Checklist

- Verify Tasks 3–4 and update only the checkboxes in the `v1-05-script-narrative-planning` manifest.
