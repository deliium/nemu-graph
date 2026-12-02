# Phase 3: Targeted materialization and immutable previews

Plan: [v1-12-review-incremental-revision](index.md)  
Tasks: 5–7  
Depends on: Phase 2, Tasks 3–4 (and their Phase 1 prerequisites).

## Objective

Run only necessary stage units, show the exact immutable candidate with author overlays intact, and leave the currently accepted selection in place until approval.

## Current-Code Evidence

| Path | Symbols | Why it matters |
|---|---|---|
| `src/nemu_graph/services/story_planning.py`, `src/nemu_graph/services/continuity.py` | `assemble_story_plan`, `verify_plan_against_source`, `bind_continuity_inputs`, `_Reducer.evaluate`, `evaluate_continuity_with_captures` | Narrative coverage must be reverified; continuity has chapter publication and a forward state fold. |
| `src/nemu_graph/services/panel_direction.py`, `src/nemu_graph/transport/workflow_runtime.py` | `_design_evidence`, `build_direction_seed`, `_PanelDirectionProducer`, `load_structural_inputs` | Paid direction is page-scoped; the legacy key includes chapter provenance and cannot prove selective reuse. |
| `src/nemu_graph/layout/structural_layout.py`, `src/nemu_graph/transport/render_runtime.py` | `layout_page`, `validate_layout`, `prepare_panel_render`, `RenderCommandService` | Geometry has a pure page entry point; rendering is a separately invoked effect. |
| `src/nemu_graph/transport/page_export_runtime.py`, `src/nemu_graph/composition/page_raster.py` | `PageExportInputs.load_page`, `_resolve_drafts`, `_resolve_overlays`, `export_pages`, `compose_page` | Verified assembly is reusable; staging and public export are separate decisions. |
| `src/nemu_graph/repositories/render_artifacts.py`, `src/nemu_graph/repositories/page_exports.py`, `src/nemu_graph/domain/editor_map.py` | `read_published_bundle`, manifest-last page publication, `validate_editor_transition` | Consuming a published draft does not confer acceptance or authority over artist files. |

## Files to Change

| Path | Action | Responsibility |
|---|---|---|
| `src/nemu_graph/transport/incremental_revision_runtime.py`, `src/nemu_graph/services/incremental_stages.py` | Create | Bind verified predecessor inputs to the scoped planner, stage ports and effect receipts. |
| `src/nemu_graph/services/story_planning.py`, `src/nemu_graph/services/continuity.py`, `src/nemu_graph/services/panel_direction.py`, `src/nemu_graph/generation/panel_direction_stages.py`, `src/nemu_graph/services/generation_gateway.py` | Modify | Validate authored beat edits, resume the reducer by scene, and add opt-in page-local direction decisions with validated rebinding. |
| `src/nemu_graph/layout/structural_layout.py`, `src/nemu_graph/domain/structural_nemu.py`, `src/nemu_graph/domain/render_drafts.py`, `src/nemu_graph/transport/render_runtime.py` | Modify | Validated placement/template edits and versioned incremental render provenance. |
| `src/nemu_graph/layout/templates.py`, `src/nemu_graph/composition/page_raster.py`, `src/nemu_graph/services/render_jobs.py`, `src/nemu_graph/repositories/render_jobs.py` | Modify | Resolve exact templates, compose versioned crop bindings, and retain incremental render identity through journal replay. |
| `src/nemu_graph/transport/page_export_runtime.py`, `src/nemu_graph/repositories/page_export_inputs.py`, `src/nemu_graph/repositories/page_exports.py`, `src/nemu_graph/repositories/revision_reviews.py` | Modify | Reuse pure assembly and verified member IO; seal candidates separately from previously published packages. |
| `tests/test_incremental_revision_stages.py`, `tests/test_incremental_revision_render.py`, `tests/test_incremental_revision_previews.py` | Create | Exact execution sets, external delivery recovery, preview acceptance and protection. |

## Task 5: Materialize scoped narrative and direction

### Intent and evidence

Implement manifest E4, R4 and C1 from the v1-05 narrative inputs consumed by v1-06 and v1-08, the v1-06 reducer, and v1-07 exact approval/absence semantics. Preserve the old chapter workflows.

### Implementation steps and contracts

1. In `transport/incremental_revision_runtime.py`, load the receipt-backed StoryPlan, continuity, direction and layout for an explicit baseline run/manifest; confirm one exact lineage for project/chapter, source and approved visual ancestor. Rebuild scoped input inventories in `services/incremental_stages.py` using pinned refs plus any previously accepted typed edits (parent-chain manifests). When the baseline pins an older creative head, accept only a verified chain of existing approval-only transitions or artist attestations that preserve source, storyboard and other consumed creative fields; otherwise require a newly published baseline. Resume an interrupted run only against its registered head. First start may read and verify the complete input inventory; future mutation stages never execute unrelated units. Use `StageRequest(node, bindings, effect_key, expected_head, expected_parent)` and `StageResult(artifact_ref, consumed/output projection digests, usage refs)` over the Task 3 ports; recheck returned bindings and pins in the stage receipt commit. A scoped baseline with missing provenance fails; never match foreign data by title/page number alone.
2. Apply an authored beat patch to a copy of the affected scene. Preserve untouched event/spans/dialogue and use existing `StoryPlan` coverage/reveal/page validation on the reconstructed chapter. Retain unchanged IDs; derive stable new beat IDs from the replacement event membership when the partition changes. Do not implicitly repaginate unrelated scenes: require explicit valid assignments for changed beats and reject a patch that would violate full coverage/order/capacity. This authored edit needs no narrative LLM call. Identify page membership/reveal changes explicitly and project them downstream.
3. In `services/continuity.py`, split the reducer at its existing scene boundary. Store verified canonical incoming/outgoing state and source-evidence mapping plus capture digests per scene; include persistent reducer state, not only visible snapshot fields. Resume at the first changed scene, reuse an unchanged scene only if its incoming state and local sources/projections match, and stop forward propagation when the relevant outgoing state/captures converge. Never resurrect obsolete evidence IDs: revalidate against current event IDs and reconstruct aggregate findings and bounds in canonical source order. On initial seeding, run the existing deterministic reducer once and compare the result to the persisted continuity artifact. Keep the old chapter artifact shape and consumers unchanged.
4. In `services/panel_direction.py` build a versioned page-local semantic decision input from exact beats/event text, layout constraints, turn/reveal/coverage rules, page count if consumed, continuity captures, eligible subject evidence, and consulted approval slots (including absence and fallback) via `concept_projection`. Split publisher provenance from the fields provided to the model: a new spec in `generation/panel_direction_stages.py` renders only those local decision fields and pins the new spec/schema versions, without changing legacy seeds or keys. In `services/generation_gateway.py`, let the generation context accept a narrow run identity (run/project/chapter/creative revision), retaining `StartWorkflow` for existing callers. Inject the Task 3 review ledger adapter and register the round/page unit before invoking the gateway. Pin explicit fixture vs structured mode and the existing non-secret provider/model/endpoint/policy identity at start; verify it before resuming a unit that can dispatch, and keep status/preview fully provider-free. Rebind a reused normalized decision to the current seed and validate it before assembling the page. Use the Task 2 logical identity binding when rebinding selected art and comparing panel projections; retain old bytes and producer provenance for unchanged siblings.
5. Emit and compare verified per-panel output projections after a necessary page direction pass. A story edit or accepted concept design may affect several pages, but unchanged consumed panel output stops geometry/prompt propagation. Fixture decisions follow exactly the same validators and ledger as live opt-in settings; offline runs never instantiate a live provider.

### Error handling and logging

Bad authored coverage or a missing explicit remap is `invalid_data`; lineage or cache corruption is `storage_error`. Known safe transient stage failure may consume an assigned durable retry; existing provider ambiguous-attempt handling takes precedence over cache lookup. Log `revision_stage_reuse`, `revision_stage_materialized` DEBUG with stage, entity ID and disposition; use only fixed error codes for failures.

### Tests

`tests/test_incremental_revision_stages.py`: use the compact SFX script/StoryPlan fixture and v1-07 costume reference; edit one scene and count reducer, direction fixture/provider and layout calls. Include downstream fact change vs convergence, watched absence filled vs unrelated slot, changed page membership, approval-only ancestry rejection and semantic-hit provenance rebinding. Change the legacy StoryPlan digest and prove untouched logical panel IDs, selected art and sibling refs stay stable; reject ambiguous split/merge for a protected overlay. Assert zero narrative LLM calls for an authored patch and zero provider calls for no meaningful direction change.

### Acceptance criteria and verification

`v1-12-review-incremental-revision` preserves source/approval semantics and evaluates only the necessary narrative, continuity and direction scope. Run `python -m pytest -q tests/test_incremental_revision_stages.py tests/test_story_plan_cache.py tests/test_continuity_workflow.py tests/test_concept_projection.py tests/test_panel_direction_workflow.py`; selective execution and legacy regression assertions pass.

## Task 6: Isolate lettering layout and render effects

### Intent and evidence

Implement manifest E1–E3, E4 and C2 while preserving v1-09 geometry checks and v1-10's explicit render-only command boundary (`docs/structural-nemu.md`, `docs/comfyui-rendering.md`).

### Implementation steps and contracts

1. For `dialogue_placement`, replace only the selected reservation box/anchor in the existing panel; recompute normalized edges and line wraps with the existing lettering rules. Keep original source text, event membership, geometry/crop and RTL identity. Add a pure incremental delta verifier alongside `validate_layout`: verify the original sealed layout with its legacy verifier, apply the typed edit, recheck containment, collision, safety and text capacity, and reject differences outside requested fields and derived line/normalized values. Do not forge a legacy candidate fingerprint for an authored move. An invalid placement neither falls back to a new layout nor calls a model. An accepted move materializes lettering, composition and export only.
2. For `layout`, add an explicit-template entry point beside `layout_page` that uses `candidate_for_id` and the existing preflight/build/invariant checks; do not filter `ranked_candidates`, which can deduplicate the fallback. Validate the exact result with `validate_layout`; a requested catalog template that fails geometry is an error, with no automatic fallback. Reflow lettering only if its consumed reservations change. Keep v1-11 `_contain` as the default. For an explicit crop, add a versioned placement contract that maps normalized edges to a nonempty integer source rectangle on the verified raster (floor left/top, ceil right/bottom), requires exact aspect match with the art frame after rounding, then resamples deterministically with the existing encoder toolchain. Store the source media digest, crop/fit mode, integer rectangle and aspect separately from the destination position. Default contain-fit may reuse a verified raster after a move or resize; an explicit compatible crop may also reuse it. A well-formed crop that cannot be met by selected media requires a new raster for the requested frame (full-raster placement for that result); an invalid/out-of-bounds request fails validation. No selected media and no explicit generation request is a valid art-free baseline, not a reason to dispatch.
3. For `panel_regeneration`, take the selected verified direction/render projection and apply the scoped typed prompt/seed change; leave sibling panel projections and geometry alone. Reuse a verified draft for an exact same new content key, otherwise register an immutable render requirement. Add a versioned incremental source binding under `domain/render_drafts.py` and use `RenderCommandService`/the existing coordinator to validate it against the ledger, pin settings/recipe/media, and stage the published draft with both supporting provenance and new content identity. Do not loosen checks for existing v1-10 manifests. Rebinding reused media to changed placement requires matching source content identity and verified compatibility, rather than passing an old draft through the legacy exact-layout verifier as if it were newly rendered.
4. A LangGraph materialization node that needs uncached generation records `render_required(node_id, effect_key)` and blocks via an ID-only external interrupt, distinct from human review. Only `workflow review-render` may dispatch/reconcile that exact requirement through the existing discrete coordinator. Pin one deterministic draft ID and versioned binding (run/round, review logical panel, creative head, accepted parent, recipe/model/seed/dimensions and content key); retain it in the render journal across restart and validate it before dispatch and attachment. Reapply `screen_fragments`, `assert_prompt_is_clean` and `bounded_prompt` to typed overrides with the exact lettering payloads, and do not persist the assembled prompt. `workflow review-resume --continue` reads the journal without constructing a backend: missing/unpublished/ambiguous delivery remains waiting; only an exact published bundle advances. Terminal `failed` or `cancelled` closes the review with a safe failure code and leaves the accepted version unchanged; `stale` closes as a version conflict with no attachment. A restart may reconcile the same job only; no automatic resend, new ID or fallback to absent art.

### Error handling and logging

Use fixed `invalid_data` for incompatible edit/crop or nonselected node, `workflow_conflict` on stale parent/job mismatch, and existing render/cancel/reconciliation error codes. Log `revision_render_required`, `revision_render_attached` INFO and `revision_crop_reused` DEBUG with run, stage, entity ID, artifact ID and disposition; never emit prompts/paths/backend URLs.

### Tests

`tests/test_incremental_revision_render.py`: assert zero LLM/render for lettering, zero generation for compatible crop (even after absolute translation), one affected requirement for an incompatible panel crop or prompt edit, and exact match on recipe/binding/published media. Select an exact fallback template omitted by ranking, verify crop rounding/pixels and reject invalid edges. Drive missing, failed, cancelled, stale and ambiguous journal outcomes using the existing `FakeRenderJobBackend`; verify no unintended attachment, fallback or second dispatch. Run under socket-disabled pytest.

### Acceptance criteria and verification

`v1-12-review-incremental-revision` isolates lettering and crop changes, and uses only explicit, journaled render commands for missing media. Run `python -m pytest -q tests/test_incremental_revision_render.py tests/test_structural_input.py tests/test_render_cli.py`; selected dispatch and no-resend assertions pass.

## Task 7: Protect artist overlays through preview and acceptance

### Intent and evidence

Implement manifest E5, R1–R3 and C1 using `docs/project-format.md` (“Editor map and artist ownership”), `docs/page-export.md` and the verified ownership/import rules in `docs/krita-contract.md`.

### Implementation steps and contracts

1. Resolve the exact artist save/version and explicit structural-to-creative binding from Task 1. A panel overlay must map to a protected artist tag; a page overlay maps to the verified working page save and its page-level author slot. For `artist_paint`, verify the explicit bounded regular PNG via `repositories/page_export_inputs.py`; validate digest, alpha and extent, then seal the original bytes in Core-owned immutable storage. Persist ordered snapshot refs and owner separately from generated layers. Round 0 inherits the accepted manual selection or the exact first baseline selection; each new round inherits the previous candidate's manual selection. Only an explicit artist-authored `artist_paint` supersedes the same manual slot. If new geometry or identity cannot place a protected overlay without an invalid transformation, retain the original selection and fail with a fixed code requiring a compatible explicit artist snapshot/remap.
2. In `transport/page_export_runtime.py` share per-page verified input/materialization with the existing `compose_page`, ORA and PNG/PDF encoders, and reuse their exact source-text/layer-map metadata. Reject selectors for an out-of-scope or foreign panel before optional media resolution. Normalize artist order according to the existing “topmost first” contract, and compare flattened pixels with independent ORA blending for overlapping translucent snapshots. Make selected page materialization load only needed page inputs after baseline metadata verification. Keep old v1-11 public artifacts and stable logical layer IDs; working tags and logical export IDs are distinct.
3. Use `repositories/page_exports.py` helpers for exclusive, content-addressed candidate members and a manifest-last seal in a distinct review namespace. The candidate manifest binds input versions, page order, selected immutable generation and overlay refs, exact output digests and the reused unchanged stage/page refs. The current accepted pointer is separate from preview visibility. `preview` reads the sealed manifest and selected members without rebuilding or modifying state; a reject leaves the pointer and all artist content unchanged. `approve` is the CAS in Task 3, with immutable verification (not a reread of the original PNG path). A later attested artist save/head change still makes an old preview stale. Accepting an AI proposal selects machine-owned results beneath inherited author overlays and must never rewrite prior manifests, editor working bindings, or any `.kra`.

### Error handling and logging

Fail malformed snapshots before publishing previews (`invalid_data`); corrupted sealed content is `storage_error`; stale saves or conflicting approval is `workflow_conflict`. Log `revision_preview_sealed`, `revision_overlay_inherited` with safe stage, revision, entity and artifact IDs; warn on fixed stale or ownership error codes. No source path, metadata payload or artist text on stderr.

### Tests

`tests/test_incremental_revision_previews.py`: reuse `publish_structural_direction_fixture`, `publish_bound_draft` and `make_alpha_png` from `tests/support.py`; overlap two translucent snapshots; verify preview bytes, no pointer change on preview/reject, unchanged earlier ORA/export/sibling hashes and byte-for-byte `.kra` sentinels before preview and after accept. Seed from v1-11 and verify first-round inheritance; apply two different edits to one target across rounds, restart, then accept and verify both edits survive. Cover distinct page and panel slot ownership, changed save, mismatched tag, foreign panel, missing original PNG after immutable ingest, tampered sealed data, contested approval and crash before manifest visibility.

### Acceptance criteria and verification

`v1-12-review-incremental-revision` offers the exact candidate for explicit approval and preserves authoritative manual overlays, approved history and artist-owned files across rejection, acceptance and restart. Run `python -m pytest -q tests/test_incremental_revision_previews.py tests/test_editor_map.py tests/test_page_export_cli.py tests/test_page_export_formats.py`; preservation, preview and package assertions pass.

## Phase risks and completion

Chapter-shaped envelopes and exact v1-10 layout bindings can disguise unnecessary recomputation. Rebind only after verifying current scoped semantics and keep new bindings versioned. Run the scope, render and preview checks and update Tasks 5–7 in the [manifest](index.md).
