# Phase 2: Approved references and consumer context

Plan: [v1-06-visual-continuity](index.md) · Tasks: 3 · Depends on: Tasks 1–2.

## Objective

Turn a validated snapshot into bounded panel-direction context and optional renderer-neutral reference pins. Full text context must work without an approved Visual Bible or a renderer.

## Current-Code Evidence

| Path | Symbols | Reuse |
| --- | --- | --- |
| `src/nemu_graph/domain/visual_bible.py` | `VisualBible._catalog_is_consistent`, `VisualBibleEntry`, `DesignApproval`, `DesignVariant` | Latest logical entry versus exact subject/approval/version pins. |
| `src/nemu_graph/domain/assets.py` | `ConceptAsset`, `CatalogBlobRef`, `GenerationProvenance.references`, `AssetManifest` | Resolve media identity without embedding URLs, paths or media. |
| `src/nemu_graph/services/generation_context.py` | `build_continuity_input` | Existing v1-04 bounded projection pattern; keep its advisory contract and identities unchanged. |
| `src/nemu_graph/generation/models.py`, `src/nemu_graph/services/ports.py` | `RenderRequest`, `RenderBackend` | Existing adapter seam; current render DTO has no reference field. |

## Files to Change

| Path | Action | Responsibility |
| --- | --- | --- |
| `src/nemu_graph/domain/continuity.py` | Extend new file | `ContinuityAssetPin` and reference-bearing snapshot contract. |
| `src/nemu_graph/services/continuity.py` | Extend new file | Resolve approved versions in the pinned revision; enrich relevant snapshots. |
| `src/nemu_graph/services/generation_context.py` | Modify | New bounded, typed panel-direction projection alongside existing v1-04 builder. |
| `src/nemu_graph/generation/models.py` | Modify | Backward-compatible opt-in render reference metadata. |
| `tests/test_continuity_context.py` | Create | Reference resolution, bounded context and fake renderer payload tests. |

## Task 3: Project compact context and approved references

### Intent

Make continuity usable by panel direction with or without optional v1-07 design data, and give later render adapters exact asset identities to resolve.

### Implementation Steps

1. Add `ContinuityAssetPin` with typed subject identity, exact `VisualBibleEntry`, approval, and `ConceptAsset` `VersionRef`s plus blob ID and SHA-256. `resolve_approved_pins(snapshot, assets)` indexes the pinned `AssetManifest.visual_bible`. Consider only the latest version for each logical entry and then only entries with status `approved`, an approved decision, and an exact subject-version match. For a confirmed present character, prefer pins for its confirmed costume; if no applicable costume approval exists, the exact character binding may supply an identity reference only. Omit all reference pins for a character with a disputed costume, rather than fall back to another visual design. Also consider the confirmed location. No speculative character/prop image matches or name fallback. Follow approval → variant → exact concept asset versions; rely on the validated `VisualBible` and `AssetManifest` subject/brief relationships, never an older entry version to replace a retired or superseded one.
2. No eligible entry or catalog binding is a valid text-only result. An approved variant with no concept assets or with broken links violates the catalog contract (`VisualBible._catalog_is_consistent` and `AssetManifest` link validation); report `storage_error` rather than treating it as absent. Deduplicate by exact asset version, retaining the first full provenance record in stable subject-kind/UUID/asset-version order. Do not open media while resolving metadata.
3. Add `build_panel_continuity_context(artifact, panel_id) -> PanelContinuityContext | None` in `services/generation_context.py`. Return `None` for an unmapped or unknown panel. Produce deterministic structured compact JSON for prompt context, a separate tuple of reference pins, and counts of text records and pins omitted by their respective budgets. Include confirmed location, visible cast traits/costumes, environment and spatial/facing facts involving confirmed applicable participants. Include a prop custody assertion only for an explicitly scoped prop with a confirmed present holder, or where the prop is explicitly placed at the confirmed scene location; do not turn off-panel custody or unknown prop locations into prompt facts. Emit fixed omission markers for applicable disputed or missing slots. Include no dialogue, raw evidence, source paths, or findings text. Serialize in location → cast/costume → props → environment → spatial order, then ID/field order; cap at 2,048 UTF-8 bytes including the JSON envelope by omitting complete trailing records, and cap pins at eight. Return the canonical artifact digest and panel UUID with the projection.
4. Extend `RenderRequest` with `continuity_references: tuple[ContinuityAssetPin, ...] = ()`. Expose the typed projection independently for panel direction and provide a pure method on `PanelContinuityContext` to select its pins for a render request only with explicit opt-in. Default remains empty; no flag is needed to use the textual projection. The consumer code builds its own prompt from the bounded projection; the metadata contains no file path, pixels, SDK object or adapter settings. The future ComfyUI adapter can materialize those pins via verified asset reads and include their IDs/digests in its own dispatch identity. No uploader, model, training, recognition, or live adapter is introduced.

### Required Interfaces and Contracts

- Text and metadata use separate outputs. v1-04 `build_continuity_input`, `ContinuityReportV1`, provider dispatch and rendering defaults remain compatible; new callers explicitly request the new panel projection.
- The v1-07 handoff consumes approved versioned records when present in the same pinned revision. It requires no v1-07 API, provider, media reads, or approval changes during a run.
- Digest verification of media is an adapter/repository responsibility at actual load time. A future injection must surface missing/corrupt opt-in media rather than substitute an arbitrary or current-head asset.

### Requirement Evidence

Original Request (compact panel direction and optional approved v1-07/ComfyUI metadata); Requirements Reconciliation C–D; `docs/project-format.md` §§ Visual bible and Markdown sources, Assets and immutable paths; `docs/workflow-runtime.md` § Stages, context, and budgets.

### Error Handling and Logging

Pure projection and pin resolution are silent. Absence is valid; workflows emit DEBUG `continuity_context_projected` only if invoked at a runtime boundary, with safe `stage`/`status`; broken pins produce safe `storage_error` and never log values, asset paths or prompts.

### Tests

Use the checked-in v2 fixture via `tests.support.publish_example_project` plus an exact historical approval/version fixture. Verify active costume preference, character identity fallback, disputed-costume suppression, wrong-version and retired/superseded entries, and corrupt approval data versus ordinary absence. Test stable deduplication, present/absent cast and off-panel prop filtering, omission counts for both caps, and valid UTF-8 JSON at the byte limit with Japanese labels. Feed default and opt-in `RenderRequest` to a recording fake renderer and assert only pinned reference IDs/digests are available; use no sockets or media inspection.

### Acceptance Criteria

`v1-06-visual-continuity` yields stable compact prompt context with no image dependency and selects only applicable, exact approved asset pins for an opt-in render request.

### Verification

`python -m pytest -q tests/test_continuity_context.py tests/test_generation_context.py tests/test_visual_bible.py tests/test_boundaries.py` — new projections and prior v1-04 and catalog contracts pass offline.

## Phase Risks and Mitigations

- Old or draft designs could become default by accident. Filter active approved entries and verify exact version pins before exposure.
- Oversized prompts can hide important facts. Project relevant slots in fixed priority, omit only complete records, and expose the count.

## Phase Completion Checklist

- Task 3 passes its acceptance criteria and commands.
- Update only the [v1-06-visual-continuity index](index.md) progress ledger.
