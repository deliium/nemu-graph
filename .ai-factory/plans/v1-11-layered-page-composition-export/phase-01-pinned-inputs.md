# Phase 1: Pinned inputs and layer contracts

Plan: [v1-11-layered-page-composition-export](index.md)
Tasks: 1–2
Depends on: external v1-02, v1-09, v1-10 contracts; no earlier plan tasks.

## Objective

Resolve a validated, read-only composition input for one exact structural page. The same geometry and text are used with or without optional imagery.

## Current-Code Evidence

| Path | Symbols | Why it matters |
|---|---|---|
| `src/nemu_graph/domain/structural_nemu.py` | `StructuralManifestV1`, `StructuralPageRefV1`, `StructuralPageLayoutV1`, `PanelLayoutV1`, `TextReservationV1` | Canonical source of page and panel IDs, trim, art and text boxes, RTL sequence, and original and display text. |
| `src/nemu_graph/repositories/structural_exports.py` | `StructuralExportRepository.read_manifest`, `.read_page_layout` | Existing full-manifest hash, membership, layout and SVG checks; no need to recreate layout. |
| `src/nemu_graph/repositories/workflow_sqlite.py` | `WorkflowRuntimeRepository.open_direction_read`, `_PanelDirectionStore.get_by_id`, `.get_seed` | Verified direction publication receipts and exact seeded evidence. |
| `src/nemu_graph/transport/render_runtime.py` | `prepare_panel_render`; `_reference_from_pin`, `_ordered` | Existing verified approved-reference selection, panel seed/layout identity and conversion to immutable pins. |
| `src/nemu_graph/integrations/panel_prompt.py` | `_design_lines`, `assemble_comfyui_panel_prompt_fragments` | Scopes approved refs to the depicted subjects and segment; does not resolve the latest head. |
| `src/nemu_graph/repositories/render_jobs.py`, `src/nemu_graph/repositories/render_artifacts.py` | `SQLiteRenderJobStore.get`, `FilesystemRenderArtifactStore.read_published_manifest`, `.read_published_media` | Read exact published draft bytes via the journal; no server required. |
| `src/nemu_graph/domain/editor_map.py`; `docs/project-format.md` — Editor map and artist ownership | `editor-map.json` binding and ownership constraints | An export map must not change the working mapping or claim ownership of artist layers. |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/domain/page_composition.py` | Create | Immutable request, provenance, layer and exchange models. |
| `src/nemu_graph/layout/structural_input.py` | Modify | Expose verified single-page projection shared by the existing chapter path. |
| `src/nemu_graph/repositories/page_export_inputs.py` | Create | Read the explicit workspace-local request and hash-verified font/overlay files. |
| `src/nemu_graph/transport/page_export_runtime.py` | Create | Verify structural/direction contracts and assemble selected page inputs. |
| `src/nemu_graph/transport/render_runtime.py` | Modify | Factor verified panel-reference conversion/readback for reuse while preserving existing behavior. |
| `src/nemu_graph/integrations/panel_prompt.py` | Modify | Expose scoped approved references without assembling or persisting a prompt. |
| `src/nemu_graph/repositories/render_artifacts.py` | Modify | Share manifest/link validation with a bounded single-read bundle operation. |
| `tests/test_page_composition_inputs.py` | Create | Exercise input validation with actual published layout and offline render artifacts. |
| `tests/test_render_inputs.py` | Extend if needed | Assert existing renderer receives the same ordered pins. |

## Task 1: Pin page geometry and source text

### Intent
Establish page/revision identity and stable logical layer keys before any raster work.

### Implementation Steps
1. Add strict, frozen `PageExportRequestV1`, `PageCompositionInputV1`, `PageLayerRole`, `PageTextSourceV1` and `PageExportFindingV1` models in `domain/page_composition.py`. Reuse typed UUIDs, digest constraints and `RectPx`; use version `1` and reject unknown fields and duplicate JSON keys. Domain types carry values only. Byte payloads used by the renderer are a separate transient composition input, never dumped into JSON.
2. Accept one required `--inputs` document via `PageExportInputRepository.read_request`, workspace-relative under `scripts/` and at most 256 KiB. The CLI structural ID remains the source selector. Schema: `{"schema_version":1,"font":null,"pages":[]}`. `font`, when present, is `{path,sha256,index}` (index defaults to zero); each optional `pages` row is `{page_id,drafts,overlays}` with empty arrays as defaults. `drafts` rows are `{panel_id,draft_id}`; `overlays` rows are `{overlay_id,panel_id,path,sha256}` with `panel_id:null` for page-wide overlays. A page not listed has no selected draft or overlay. Reject unknown pages, duplicate page or draft-panel selectors, duplicate overlay UUIDs within the request, more than eight drafts or overlays per page, and selected panels outside their page. Overlay array order is explicitly topmost first. Draft request array order is immaterial: normalize by layout RTL panel order. No implicit latest-page/draft selection.
3. In new `transport/page_export_runtime.py`, add `load_page_composition_inputs` over the existing structural repository, receipt store, `open_story_plan_read().get_by_id`, and pinned revision read (`SQLiteProjectStore.open_existing`, following `load_structural_inputs`). Validate project, chapter, base/visual revision, direction, StoryPlan, page number, and page/source/seed digests. Expose a public `project_structural_page` in `layout/structural_input.py` that checks `_verify_plan_scope` and calls `_project_page`; guard the page-number range before `_verify_beats` indexes `plan.pages`. Preserve the existing chapter-wide checks. Recompute `page_input_fingerprint` from the verified projection and require equality with `StructuralPageRefV1.input_sha256`. Use `validate_layout(projected, stored)` to rebuild and compare only the pinned template candidate, including RTL, text anchors and display lines. Use the stored layout for composition; never call `layout_page` or select a different template. Structural and receipt readers may validate chapter-wide upstream objects. Parse the request schema and check page IDs against manifest membership globally; validate panel membership, resolve optional media, and decode only for selected pages.
4. Create the canonical text exchange fields: page ID, structural manifest/layout IDs, base and visual revision IDs, StoryPlan ID, RTL panel IDs, then per text item panel/text IDs, event ID, kind, exact text/digest, available source anchor and ordered display lines/source slices from the verified ledger/reservation. No whole Markdown, mutable source reads, normalization or generated replacement text. Keep geometry immutable and omit visual-reference pins and image content from it.
5. Use logical group roles `author_overlays`, `sfx`, `balloons_and_captions`, `panel_borders`, `structural_guides`, `generated_drafts` and `paper`. Assign page-scoped UUIDv5 using page ID as namespace and the string `nemu:page-export:v1:<role>:<kind>:<subject>`; kind is `group` or `layer`; subject is `page`, panel UUID, text UUID or overlay UUID as applicable. Revision and source digests pin an occurrence in the sidecar; they do not change a surviving logical UUID.

### Required Interfaces and Contracts
- One selector is one-based `page_number` or absent for all pages; each output input contains the exact original page UUID and RTL sequence. `Layout.reading_order` is authoritative after verification; never sort by x or flip pixels.
- The structural manifest `base_revision_id` and verified direction `visual_revision_id` stay distinct. No implicit comparison to current HEAD and no migration writes for historical v1/v2 data.

### Requirement Evidence
Index cases A, D, E; v1-02 project format and ownership; v1-09 structural geometry/JSON; original request on IDs and source dialogue/SFX.

### Error Handling and Logging
Fixed `invalid_data` for malformed requests and invalid selectors, `not_found` for absent selected page number, and the existing stable storage/readiness errors for invalid published dependencies. DEBUG `page_export_input_verified` with `command`, page `entity_id` and base `revision_id`; never log text, paths or Pydantic errors.

### Tests
Use `tests.support.publish_structural_direction_fixture` with `chapter-story-plan-sfx.md` in `tests/test_page_composition_inputs.py`. Assert exact source hashes and Japanese text, text ID and slice coverage, panel order, historical pins after head advance, duplicate/unknown selections, and rejection of a mismatched layout/seed digest. Construct self-consistent stored hash envelopes with a wrong projected input fingerprint or changed display line and require `storage_error` at export readback. Cover a real compact layout and prove export does not call `layout_page`.

### Acceptance Criteria
`v1-11-layered-page-composition-export` derives exact published IDs, an unchanged layout and verbatim JSON text for a real RTL fixture, and fails closed on misbound published data.

### Verification
`python -m pytest -q tests/test_page_composition_inputs.py tests/test_structural_input.py tests/test_structural_nemu_cli.py` — selected inputs and existing structural export pass.

## Task 2: Resolve selected drafts and author overlays

### Intent
Bind optional art inputs to their correct owner and provenance without contacting a renderer or reading `.kra`.

### Implementation Steps
1. Refactor `integrations/panel_prompt.py` to expose the exact reference selection used by `assemble_comfyui_panel_prompt_fragments`. Share the existing depicted segment/subject filter, legacy ambiguity suppression and deterministic ordering. Factor the existing reference conversion and `verify_concept_references` blob checks in transport so v1-10 keeps its current behavior. For export, resolve each selected pin's exact entry in the pinned visual revision, call `domain.concepts.resolve_dependency` with that entry's `EntrySubject`, and require equal active entry, approval, variant and ordered media `{asset,blob_id,sha256}`. This also verifies pins as a whole before converting to per-asset refs; checking a blob alone cannot prove current applicability inside that snapshot. No pins is valid; a direction pin that disagrees with its pinned catalog is `storage_error`. Resolve per selected panel even without a draft. No reference images are used as page art or embedded in geometry.
2. For each selected draft require a read-only journal record with state `published`, exact project/chapter, target kind and `target_key(PanelRenderTargetV1(...))`. Use `RenderJobV1.provenance` to match direction, structural manifest, page/seed/layout digests, visual revision and frame. In `FilesystemRenderArtifactStore`, add `read_published_bundle(job, *, max_media_bytes)` that shares manifest canonical/link checks with `read_published_manifest`, then checks the manifest byte count against the caller's remaining budget before I/O and reads the PNG once. Cap manifest reads at 128 KiB and media reads at the smaller of the caller's remaining budget and the existing 32 MiB render cap. Read at most expected length plus one; verify length, SHA-256 and dimensions on the bytes returned to composition. A manifest over the caller's media budget is a page `layer_limit`; missing, oversized relative to the manifest, corrupted or bad-header objects are `storage_error`. Compare verified ordered references and frame with the draft manifest and retain immutable draft/manifest/media IDs. Keep existing public render reads and result behavior. Never use `expected_head` to resolve approvals.
3. Read font and overlays through `PageExportInputRepository` only. Require canonical `scripts/` paths, expected suffixes, no symlink components, regular files, and the exact SHA-256. Read at most the bound plus one: 32 MiB for font, and the smaller of 16 MiB and remaining page budget for each overlay. Charge drafts and overlays together against 64 MiB per page before decoding, in stable RTL draft and declared overlay order. Hold only one selected page's verified image bytes through composition, then release them before the next page. Load the shared font once, only when a selected page needs it. Decode selected overlays as static PNG with alpha in Task 3. No file discovery, writes to author inputs or backend dispatch.

### Required Interfaces and Contracts
- No draft yields no `generated_draft` layer for that panel; a bad explicitly selected draft does not fall back. No overlay means no `author_overlay` layer; selected overlay snapshots never alter the original.
- Approved reference provenance is per panel, pinned to the verified visual revision even if the current head disagrees. Paths, image bytes and prompt strings are excluded from provenance JSON.

### Requirement Evidence
Index cases A–C and F; `docs/comfyui-rendering.md` — Published drafts and what is rendered; `docs/project-format.md` — approved pins and artist ownership.

### Error Handling and Logging
Use fixed `not_found` for unknown drafts, `invalid_data` with safe findings for pending/stale/wrong-target selections and user snapshot failures, and `storage_error` for journal/manifest/blob corruption or mismatched approved evidence within a correctly targeted published draft. DEBUG `page_export_assets_verified` with safe `entity_id` and `disposition`; no asset names, paths, prompts or pixels.

### Tests
Extend `tests/test_page_composition_inputs.py` using the existing offline journal/publication fixture style from `tests/test_render_artifacts.py`: explicit selection between two published drafts for one panel, wrong structural preset, unpublished record, corrupted object, mixed approvals, mismatched variant, and a newer draft entry superseding a cited approved version within the pinned revision. A historical pinned approval remains valid after a different current head is published. Add a bounded-read/one-open assertion for draft PNGs, over-budget rejection before media open, and missing, changed, nonregular and symlinked overlay snapshots. Preserve the existing render-input and artifact tests.

### Acceptance Criteria
`v1-11-layered-page-composition-export` exposes valid optional immutable draft and artist bytes for exactly the selected page, with applicable approved pins and no renderer or editor side effects.

### Verification
`python -m pytest -q tests/test_page_composition_inputs.py tests/test_render_inputs.py tests/test_render_artifacts.py tests/test_boundaries.py` — all selected provenance and boundary checks pass.

## Phase Risks and Mitigations

- Chapter readers validate more than a single page. Reuse these checks; do not compose or read optional render/artist inputs for sibling pages.
- A naming convention cannot prove ownership. Keep owner, UUID and source digest in typed records and reject a mismatched pinned draft.

## Phase Completion Checklist

- Tasks 1–2 satisfy their acceptance criteria and verification commands.
- Update Tasks 1–2 only in [v1-11-layered-page-composition-export](index.md) after verification.
