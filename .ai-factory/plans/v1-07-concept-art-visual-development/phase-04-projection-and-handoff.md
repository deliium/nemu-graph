# Phase 4: Project approved designs and verify the subsystem

Plan: [v1-07-concept-art-visual-development](index.md) · Tasks: 8–10 · Depends on: Tasks 1–7 and v1-06.

## Objective

Make approved designs usable in scoped visual outputs, detect stale consumers selectively, and ship a repeatable offline workflow and future editor handoff.

## Current-Code Evidence

| Path | Existing symbols or contract |
| --- | --- |
| `src/nemu_graph/services/continuity.py`, `src/nemu_graph/domain/continuity.py` | `resolve_approved_pins`, `enrich_snapshot_pins`, `ContinuitySnapshotV1`, scoped props with no existing catalog binding |
| `src/nemu_graph/services/generation_context.py`, `src/nemu_graph/generation/models.py` | `build_panel_continuity_context`, `PanelContinuityContext.render_pins`, optional render refs |
| `src/nemu_graph/workflows/workflow_nodes.py` | `_direction` and `_render` are currently stub stages; no production image dispatch is present |
| `docs/krita-contract.md`, `src/nemu_graph/domain/editor_map.py` | Read-only HTTP v1 and generated/artist ownership invariants |
| `tests/support.py`, `tests/fixtures/example-project-v2/`, `tests/fixtures/chapter-story-plan.md`, `tests/fixtures/chapter-continuity.json` | Real publication and normal continuity fixture paths |

## Files to Change

| Path | Action |
| --- | --- |
| `src/nemu_graph/services/concept_projection.py`, `src/nemu_graph/domain/concepts.py` | New scoped visual projection and dependency-bearing envelope |
| `src/nemu_graph/services/continuity.py`, `src/nemu_graph/services/generation_context.py`, `src/nemu_graph/generation/models.py` | Reuse v1-06 scope and context, extend render handoff |
| `src/nemu_graph/services/workflow_effects.py`, `src/nemu_graph/repositories/workflow_sqlite.py`, `src/nemu_graph/repositories/filesystem.py` | Add projection store to v7 and verified immutable fixture render staging |
| `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/cli.py` | Expose projection/freshness commands through composition root |
| `docs/krita-contract.md`, `docs/project-format.md`, `docs/workflow-runtime.md`, `README.md` | Runtime docs and future editor contract |
| `tests/fixtures/visual_bible/v1/`, `tests/test_concept_projection.py`, `tests/test_concept_acceptance.py` | Versioned sample and normal-entrypoint acceptance |

## Task 8: Resolve scoped approved references and freshness

### Intent

Refresh scene, panel direction and opted-in render results without recomputing the StoryPlan or continuity timeline on design-only changes.

### Implementation Steps

1. Add `build_visual_context(continuity, visual_revision, selector, bindings, include_references)` in `services/concept_projection.py`. Load the published v1-06 artifact; require same project/chapter and a verified exact base or approval-only descendant via Task 6. Factor out or reuse the text-only record assembly and byte budget from `services/generation_context.py`; keep legacy `build_panel_continuity_context` and its output unchanged. In the overlay do not consume historical `snapshot.asset_pins`, legacy pin omission counts, or legacy `render_pins()`; resolve all visual approvals once against the chosen catalog. The overlay links by continuity digest + `(scene_id, phase, event_id, panel_id?)`. Scene selection returns ordered entry/exit snapshots with per-snapshot guidance and a union of their exact dependencies; panel selection requires a v1-06 binding or returns `not_found`. Do not mutate historical snapshot bytes, reinterpret `catalog_sha256`, or reopen continuity evidence.
2. Extract slot selection from v1-06’s existing confirmed presence/location/costume logic for reuse. Preserve its legacy defaults. New overlay resolves active exact character/appearance/location records and uses explicit `PropDeclaration.id → VersionRef` binding JSON for props (verify the local ID is in scope, require exact published catalog prop, reject duplicates; never match names). Apply prop designs only to an explicitly scoped confirmed prop at the confirmed location or held by an in-scope confirmed present character, honoring disputed custody/location. Project style is a distinct singleton always consulted for scoped visual projections. Suppress disputed costume entirely; otherwise consult exact costume slot first and use character identity only if no applicable costume approval. Include the **absent** costume dependency when taking that fallback and skip identity dependency when costume alone applies. Consult no out-of-scope slot.
3. Return versioned scene/panel overlays with base context, bounded brief/guide direction (ink, contrast, screentone, mood), exact `entry`/`approval`/`variant`/media refs, and Task 2 dependencies. Per snapshot retain the separate 2 KiB base and 2 KiB guidance budgets. Allocate eight subject slots in style → location → character/appearance → prop and stable UUID order **before** resolution; fallback watches do not count as extra slots. Allocate up to 192 UTF-8 bytes of complete text records per slot plus envelope overhead; omit whole records in fixed order. Keep at most eight primary media entries, one per selected slot: first applicable `DesignVariant.sheets` binding in track order, or first exact asset by `(UUID, version)` for an applicable legacy variant. Consult only the chosen catalog. Count omitted subjects and do not watch out-of-budget slots. Treat each watched approval as one versioned design input; replacing it invalidates that watch even when the primary PNG is identical.
4. Extend `RenderRequest` with optional `concept_references` (default empty). Keep the legacy `continuity_references` field unchanged for existing callers; set it to empty for **every** new overlay render. With `--include-references`, pass only the fresh overlay's renderer-neutral package and verify individual blob hashes on materialization. Without that flag both render reference fields are empty, while textual guidance/exact consumed dependencies still apply. Introduce `nemu workflow visual-context CONTINUITY_RUN_ID --visual-revision UUID (--panel UUID | --scene ID) [--prop-bindings PATH] [--include-references] [--fixture-render]`. `--fixture-render` is panel-only; use the explicit dummy backend to stage an immutable `ArtifactRef(kind="render")` and render dependency envelope. Include opt-in and exact actual request/reference identities in its render key. Keep existing structural defaults and preview text usable without approvals.
5. Use Task 5's projection and audit-link tables for canonical scene overlays, panel directions and fixture renders. Each envelope pins project/chapter, continuity digest/snapshot key, bounded projection, exact ordered dependencies, and optional upstream direction/render artifact. Keep audit revision ID outside the hashed content; unrelated slots and timestamps also do not enter the key. Verify existing staged render bytes before replay. Atomically insert/verify the canonical envelope and audit link after staging any fixture artifact; never rewrite historical records or staged renders.
6. `nemu workflow visual-freshness ARTIFACT_SHA256 --against UUID` verifies the stored envelope and target view then compares each stored exact-slot fingerprint against current applicable canonical entries at that revision. Return `fresh` or `stale` plus sorted changed slots; `stale` is a derived mark, not a mutable flag or background job. An unrelated approval leaves both artifact ID and freshness intact. An absent-to-approved slot affects only selected consumers that had watched that slot. Missing/corrupt pins are integrity errors; historical artifacts remain independently readable at their original revision. To refresh, call the projection again with the newer pinned revision using the same continuity artifact; do not enqueue or regenerate narrative, persistent continuity, or artist media.

### Required Interfaces and Contracts

`VisualProjectionV1` has one `kind` (`scene`, `panel_direction`, `panel_render`), exact snapshot keys, content ID, typed refs and `ConceptDependencyV1` records. Use the same pure resolver for generation and freshness. The fixture render is a genuine exercised offline consumer; v1-10 can use the same dependencies at its future immutable render publication.

### Requirement Evidence

Original Request §§7, 9–11; index cases A, F–G; v1-06 continuity acceptance and existing opt-in render references.

### Error Handling and Logging

Unbound panel/scene is `not_found`, incompatible revision/prop bindings `invalid_data`, corrupt links/media/storage `storage_error`. Emit DEBUG `visual_projection_reused` and INFO `visual_freshness_checked` with IDs, status and count only.

### Tests

Use the checked-in v2 project, published StoryPlan and v1-06 continuity. Verify visible-scene rules with approved character/costume, location, prop and style; exercise exact-version omissions, disputed costume, identity fallback, and legacy primary selection. Publish continuity with an old approved asset already embedded, reapprove the slot, and assert the dummy receives only the new blob hash with opt-in, neither blob with opt-out, and returns the old pin only through the unchanged legacy path. Cover two panels with disjoint watched costume/prop slots plus a shared-style case. Check selective stale results/cache keys, absent-to-approved watches, panel and scene aggregation, blank catalog, no StoryPlan/continuity execution, and historical lookup.

### Acceptance Criteria

`v1-07-concept-art-visual-development` exposes exact approved designs in applicable scene and panel guidance and marks only dependent visual outputs stale after replacement.

### Verification

`python -m pytest -q tests/test_concept_projection.py tests/test_continuity_context.py tests/test_continuity_workflow.py tests/test_generation_context.py`

## Task 9: Specify future editor exchange

### Intent

Give v1-13 a versioned concept-board contract compatible with CLI review and artist ownership.

### Implementation Steps

1. In `docs/krita-contract.md` add a future-only `ConceptBoardExchangeV1` contract: scope IDs (project, chapter, run, round, domain review, active interrupt, expected revision/entry), ordered candidate rows with exact asset/version/hash/size/media type, stable opaque tag IDs for generated groups (candidate + sheet identity), author constraints and separate advisory notes. v1-07 media preview is the exact local CLI read from Task 7. Export paths, if introduced later, refer to explicit workspace-relative snapshots; no absolute paths or arbitrary write parameters. Verify the digest before explicit import; show the revision and candidate versions before any decision.
2. Define working board metadata using artist-issued save revision UUID, stable tags and generated/artist ownership from `editor_map.py`. A generated refresh may update only newly imported or explicitly replaceable generated layers; never mutate artist-owned tags/groups or their descendants, move or replace an artist working document, or overwrite a `.kra`. An artist may claim a generated layer; regeneration creates a separately offered immutable reference. In this milestone manual edits enter only through an explicitly exported/imported PNG snapshot; Core never opens or writes the `.kra` bytes.
3. Specify decision handoff by exported `ConceptReviewCommandV1` JSON consumed by the CLI (the prototype in v1-07). Future v1-13 UI must confirm action, use exact optimistic pins and idempotency ID, and present stale conflict as reload/reselect without automatic resubmit. Keep API v1 read-only; document the exchange independently of any future write transport. No server, routes, plugin, Qt/Krita dependency, or editor widgets are delivered.

### Required Interfaces and Contracts

Board data references existing candidates and assets; it cannot confer approval by editing JSON embedded in `.kra`. Actual actor attribution, explicit approval flow and normal concurrency semantics are identical to Phase 3.

### Requirement Evidence

Original Request §§4, 6, 8, 10; index cases C–E; `docs/krita-contract.md` editor mapping and read-only API.

### Error Handling and Logging

Document bad hash/contract version, stale review and ownership conflict; future client must abort import on integrity failure. Existing CLI errors stay fixed; no new editor logs/runtime today.

### Tests

Use a fixture board/decision exchange JSON in Task 10; round-trip its command through the strict CLI parser and verify immutable snapshot identity and stale rejection. Existing editor ownership tests must remain green.

### Acceptance Criteria

`v1-07-concept-art-visual-development` specifies implementable v1-13 review and editing semantics while preserving artist control and API v1's read-only contract.

### Verification

`python -m pytest -q tests/test_concept_review.py tests/test_editor_map.py` and compare the documented command example with the Phase 3 DTO.

## Task 10: Ship versioned samples and verify normal entrypoints

### Intent

Give artists and implementers a reproducible offline concept path and verify legacy structural operation.

### Implementation Steps

1. Add `tests/fixtures/visual_bible/v1/` with supported input examples, fixture replies for four tracks, distinct normal and revision PNG sheets, plans for two costume alternatives, one prop/style sample each, a review exchange example and small README showing exact requests/IDs derived by inspecting the run. For tests copy these into a temporary workspace's `visual_bible/` tree, extend the real `example-project-v2` catalog with one stable prop through the normal revision transaction, and publish StoryPlan and v1-06 continuity using existing `tests/support.py`. Do not rely on fixture paths that require external media.
2. In `tests/test_concept_acceptance.py` run the normal recipe for each pair in the matrix below from a published v2 fixture with prerequisite StoryPlan and continuity. Use `cli.main` for fixture planning and the composed workflow service with its injected recording provider and real store for structured planning. Assert which adapters were invoked, whether the package is inspectable, and the exact asset refs/digests. In separate normal CLI flows use a fresh process to inspect/open two alternatives, revise then approve, reapprove after an artist import, and verify the scene/panel/render handoff and selective freshness without regenerating prerequisite artifacts. Verify first approval and reapproval after source Markdown removal, rejection leaving HEAD unchanged, first approval to a previously watched empty slot, and structural-only operation from both historical fixtures.
3. Complete the `/aif-docs` checkpoint: document the fixture recipe and versioned `visual_bible/` input layout, exact preview/decision commands and their two IDs, compatibility/version axes, source-free continuation, attestation/backup requirements and migrated DB faults in `docs/project-format.md`, `docs/workflow-runtime.md` and a README pointer. Document exact stale scopes and future v1-10/v1-13 handoff; keep sample graphics labeled as fixtures.

| Planner | Media | Required acceptance evidence |
| --- | --- | --- |
| `fixture` | `fixture` | CLI reaches review with at least two valid alternatives; fixture-provider and dummy-render counts match unit/sheet identity. Compare via binary media read; revise then approve across process restart. |
| `fixture` | `artist` | CLI accepts artist keys with matching snapshots; no render call. Replace source PNG after registration and verify preview/approval still uses the original hash. |
| `structured` (recording injected provider) | `fixture` | Normal service reaches review through the gateway; only the dummy renderer runs. Second identical run reuses brief and media cache without dispatch. |
| `structured` (recording injected provider) | `artist` | Normal service normalizes returned artist keys even in reversed order; no render call. Inspect by exact candidate and assert original artist-to-image pairing. An omitted or invented key must not create an approvable package. |

### Required Interfaces and Contracts

Acceptance uses existing published fixtures plus versioned samples with no GPU, Krita, ComfyUI, live LLM, or sockets. Fixed CLI JSON/exit codes match the preceding phases.

### Requirement Evidence

Original Request §§1–11 and Acceptance; index cases A–G; fixture and offline conventions in `pyproject.toml` and `.ai-factory/RULES.md`.

### Error Handling and Logging

The E2E captures diagnostics and checks failure classes and absence of raw logs. Docs describe standard conflict/storage recovery and immutable history.

### Tests

Execute normal CLI fixture/manual paths and local quality gates below. Assert byte-stable canonical DTO/replay results, scoped stale effects, no unexpected provider/renderer call or artist-file mutation, and unchanged default structural success.

### Acceptance Criteria

`v1-07-concept-art-visual-development` describes, versions, compares and approves samples; downstream direction consumes exact approved entries; only relevant visual outputs become stale; structural-only paths pass offline.

### Verification

`python -m pytest -q tests/test_concept_acceptance.py` and `python -m pytest -q`; `python -m ruff check .`; `python -m ruff format --check .`; `python -m mypy src/nemu_graph`. Run from `main` using the project dev environment; the full pytest suite uses socket blocking from `pyproject.toml`.

## Phase Risks and Mitigations

- A whole-catalog digest would over-invalidate; scope new cache keys to actual slot fingerprints and keep v1-06 artifact bytes immutable.
- A generated board replacement could overwrite manual work; keep board artifacts immutable and editable `.kra` in artist ownership.

## Phase Completion Checklist

- Tasks 8–10 meet acceptance criteria; run targeted and full verification and update only the [v1-07-concept-art-visual-development index](index.md).
