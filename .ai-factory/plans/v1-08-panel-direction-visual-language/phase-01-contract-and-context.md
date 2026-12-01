# Phase 1: Typed contract and evidence — v1-08-panel-direction-visual-language

Plan: [v1-08-panel-direction-visual-language](index.md)  
Tasks: 1–2  
Depends on: none (external prerequisites in the index)

## Objective

Define the layout-independent page contract and build reproducible page inputs from verified narrative, continuity, and approved visual evidence.

## Current-Code Evidence

| Path | Symbols | Reuse |
|---|---|---|
| `src/nemu_graph/domain/story_plan.py` | `StoryPlan`, `StoryPageRecord`, `StoryBeatRecord`, `StoryDialogue` | Authoritative pagination, event/beat order, reveal placement, and verbatim text. |
| `src/nemu_graph/domain/project.py` | `Panel`, `CameraDirection`, `ReadingOrder`, `SFX` | Existing storyboard panels have one optional `beat_id` and may have geometry; do not overload this schema. |
| `src/nemu_graph/services/continuity.py` | `bind_continuity_inputs`, `_Reducer.evaluate`, `_snapshot` | Capture exact state after applying a source event using the existing reducer. |
| `src/nemu_graph/services/concept_projection.py` | `_subject_slots`, `_project_snapshot`, `build_visual_context` | Same approval-only, scope-aware selection; the existing public projection does not accept newly planned panel IDs. |
| `src/nemu_graph/services/story_planning.py`, `src/nemu_graph/repositories/script_inputs.py` | `verify_plan_against_source`, `verify_plan_against_projection`, `load_markdown_source`, `load_continuity_source` | Verify source bytes; use owned project-root paths at the repository boundary. |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/domain/panel_direction.py` | Create | Frozen artifact and page contracts, canonical codecs and keys. |
| `src/nemu_graph/services/panel_direction.py` | Create | Verified page seed and evidence projection. |
| `src/nemu_graph/services/continuity.py` | Modify | Optional event captures from the same deterministic pass; existing publication unchanged. |
| `src/nemu_graph/services/concept_projection.py` | Modify | Share approval resolution with the direction projector; preserve existing public output. |
| `tests/test_panel_direction.py`, `tests/test_panel_direction_context.py` | Create | Domain, source, continuity, and visual evidence verification. |

## Task 1: Define the typed plan contract

### Intent

Give layout and later rendering a versioned, renderer-neutral contract independent of the storyboard schema.

### Implementation Steps

1. In `domain/panel_direction.py` add frozen, extra-forbidden `PanelDirection`, `PageDirectionV1`, `PanelDirectionManifestV1` and the types below. Use the version rejection and canonical JSON/hash patterns from `domain/story_plan.py`. Explicitly reject a boolean or unsupported integer as `schema_version`. Revalidate on decode; do not round-trip through unchecked `model_copy`.
2. Serialize a page independently and address it by SHA-256 of its canonical bytes. The chapter manifest pins project/chapter/base/visual revision UUIDs, StoryPlan ID and continuity ID, and holds one `(page_number, page_sha256, seed_sha256)` per upstream page in order plus optional `(parent_direction_id, redirected_page_number)`. Its digest is the direction ID. There is no implicit mutable head.
3. Use `uuid5(chapter_id, "nemu:panel-direction:v1:<story_plan_id>:<page_number>:<rtl_ordinal>")` after normalization to identify narrative slots. RTL order is the panel tuple order; never derive it from screen position. Numbering is stable for unchanged inputs/order; an edited page can add/remove/reuse ordinal slots, and downstream identity uses the page digest as well as panel UUID. Legacy `Project`, `Panel`, and revision codecs are unchanged.

### Required Interfaces and Contracts

- `PanelDirection`: `id`, ordered nonempty `beat_ids`, `role` (`story`, `silent`, `reaction`), `shot_scale` (`establishing`, `wide`, `medium`, `close`, `extreme_close`, `detail`), `camera_angle` (`eye_level`, `high`, `low`, `overhead`, `over_shoulder`, `oblique`), typed `blocking`, typed `eyelines`, nonblank `action_focus` and `emotional_intent`, `emphasis` (`low`, `normal`, `high`), `pacing` (`quick`, `steady`, `hold`), `incoming_transition` (`start`, `moment`, `action`, `subject`, `scene`, `aspect`, `page_turn`), `axis` (`establish`, `maintain`, `reset`, `neutral`), `turn_out` (`none`, `hold`, `tease`), and `reveal` (`none`, `reveal`). Free creative fields are capped at 240 characters each; no prompt fields.
- Blocking is one entry per character with `subject_key`, screen lane (`left`, `center`, `right`, `offscreen`), depth (`foreground`, `middle`, `background`); an eyeline is one per visible looker with `look` (`left`, `center`, `right`, `offscreen`, `averted`) and optional `target_subject_key`. Semantic lanes are not page coordinates. Authoritative state remains separate from suggested blocking.
- `PanelDirection` also holds ordered text allocations and region reservations. Each text allocation stores a source `event_id`, kind (`dialogue`, `caption`, `sfx`), exact text and digest, and one region ordinal. Regions are ordered semantic slots with kind (`visual_focus`, `dialogue`, `caption`, `sfx`) and preference (`any`, `upper`, `lower`, `leading`, `trailing`); `leading` means reading-order side. Exactly one `visual_focus`; each text allocation needs a distinct matching text region, and every text region is used. Silent/reaction panels have no text regions. No dimensions, overlap tests, render syntax, or layout geometry.
- Each panel stores ordered beat-continuity references and associated versioned approval references with their digests; the page stores immutable snapshots/design evidence once, deduplicated by identity. Persist typed full state/evidence in the page and give the LLM only the bounded view. Cap a page at 32 panels, 32 regions per panel, and 256 KiB canonical stored bytes; over-limit inputs fail closed. Preserve upstream page count limits.

### Requirement Evidence

- Original Request: multi-beat panels, pacing, RTL, text, snapshots, regions; index cases A–C. `docs/project-format.md` §Explicit Japanese reading order refines the RTL rule; its existing storyboard `Panel` is a different artifact.

### Error Handling and Logging

- Pure validation has no logger; errors are fixed validation classes. Reject forbidden or dangling fields, duplicate identities, bad versions and incorrect canonical digests. Transport maps bad inputs to `invalid_data` and corrupt stored bytes to `storage_error` without exposing validation payloads.

### Tests

- In `tests/test_panel_direction.py`, construct a two-page RTL plan with two beats in a story panel plus a silent/reaction panel, all three text kinds and a reveal. Assert canonical round-trip, stable slot IDs and digest, explicit RTL order, and rejection of missing visual/text regions, duplicate assignments, extraneous geometry/prompt fields and schema version `true`.

### Acceptance Criteria

- `v1-08-panel-direction-visual-language` produces a canonical typed chapter manifest and pages with source-traceable text, coverage and semantic reservations. Existing v1/v2 storyboard reads require no migration.

### Verification

- `python -m pytest -q tests/test_panel_direction.py tests/test_project_codec.py tests/test_storyboard.py` — contracts pass and existing formats still decode.

## Task 2: Bind narrative, continuity and visual evidence

### Intent

Supply bounded page-local facts and pin approved design choices before creative generation.

### Implementation Steps

1. Add `build_direction_seed` in `services/panel_direction.py`. Accept a published StoryPlan, its exact Markdown bytes, a published continuity record, exact continuity-input bytes, base revision and pinned visual revision plus an ancestry verifier. Verify source bytes and source-backed requirements with the existing story verifiers. Rebind the evidence using `bind_continuity_inputs`; match story-plan ID, project/chapter/base, storyboard/catalog/evidence digests and continuity recipe. Require the visual revision to be the base or an attested approval-only descendant through `verify_concept_ancestry`. Snapshot one seed per upstream page before dispatch; retain exact beat/event ordering and immutable reveal constraints.
2. Extend the continuity reducer with an optional capture map keyed by event ID, after the event’s facts have been applied. Capture a separate `DirectionBeatSnapshotV1` (scene, event, confirmed/missing/disputed state, scoped subjects and location) at each beat's final event, or at the final event of each beat/scene intersection if a beat crosses a scene boundary. Leave the existing `evaluate_continuity` return and serialized `ContinuityArtifactV1` unchanged. Compare the rebuilt core scene/bound-panel snapshots with the publication, excluding the `asset_pins` enrichment. Retain references to existing bound-panel snapshots whose bound event belongs to the selected beat, without reusing those storyboard panel UUIDs for new slots. Never use a later scene-exit snapshot as an earlier beat's state.
3. Factor the slot/approval resolution in `concept_projection.py` to operate on the shared typed continuity fields and return versioned design records, dependencies and approved refs without constructing artificial panel IDs. Pin project style, confirmed location and character/appearance approvals for the applicable beats; deduplicate by exact identity in stable order. Persist hashes for approved assets and exact slot dependencies (including consulted slots with no approval). The core path resolves metadata only. Missing approvals use exact-version catalog descriptions, then evidence-backed declaration names/traits and source labels/excerpts. Do not use pending/rejected/superseded alternatives or promote missing/disputed state to fact. Approval data enriches only approved slots; the fallback is per slot, including mixed pages.
4. Build a stable page-local subject table: verified continuity UUIDs first, then exact catalog tokens or unique source-literal anchors from page `VisualRequirement` records. Alias these as one-based integers for the model. A confirmed absence cannot be overridden by a literal mention. Keep scene/beat membership for each alias; require an unambiguous mapping before coalescing two aliases. Include locations as context, never as character targets.
5. Build the text ledger from `StoryDialogue` by event ID, restricted to page beats. In this panel-only convention, the exact author marker `SFX` classifies an anchored line as `sfx`, `Narrator` as `caption`, and other speaker labels as `dialogue`; preserve payload and span digest verbatim. Do not infer an SFX line from opaque prose or alter the upstream scanner. Include verified excerpts of page events and contextualize creative beats from those excerpts. Borrow no text or beat from neighboring pages; supply only immutable turn/scene boundary hints. Do not persist rendered messages or external payloads.

### Required Interfaces and Contracts

- `DirectionPageSeedV1` carries project/chapter/base/visual revision, StoryPlan/continuity IDs, page/order, exact beat→scene/event tables, source excerpts/text ledger, page-local aliases, full beat state pins, scoped visual metadata, and page-turn constraints. Its encoding is deterministic. The bounded provider projection excludes raw image bytes, filesystem paths, and raw artifacts; mandatory IDs/text/evidence are never silently dropped. Cap each stored seed at 256 KiB; preflight provider token ceilings in Tasks 3 and 5.
- Source and evidence paths are required only when creating an initial seed. On resume and redirection use the registered immutable seed from Task 5, never re-read mutable authoring files.

### Requirement Evidence

- Original Request and index cases A–C and E; `v1-05` source-and-contract phase, `v1-06` approved-references-and-context phase, `v1-07` projection-and-handoff phase.

### Error Handling and Logging

- Emit `direction_context_bound` at DEBUG with allowlisted run/scope/stage/status metadata only. Mismatched sources, pins, ancestry or oversized input fail before registration/dispatch with a fixed `NemuError`. Absent approval is a normal fallback; corrupt verified publication/catalog data is `storage_error`. Never log evidence, excerpts, paths, raw prompts or exception text.

### Tests

- `tests/test_panel_direction_context.py`: use `tests/fixtures/chapter-story-plan.md` and `tests/fixtures/chapter-continuity.json` with the real predecessor builders/verifiers. Assert Japanese dialogue slices match byte-for-byte; add an explicit `**SFX:**` source line in a separate fixture variant and assert its exact allocation input. Verify early/late facts and existing bound-panel snapshot references, missing/disputed states, fallback vs approved/mixed style and character refs, no pending media, mismatch/oversize refusal, and that continuity publication bytes do not change. Reuse offline approval fixtures under `tests/fixtures/visual_bible/v1/`.

### Acceptance Criteria

- `v1-08-panel-direction-visual-language` binds exact beat-end continuity and only approved, versioned overlays; textual fallback works per slot with no assets or provider calls.

### Verification

- `python -m pytest -q tests/test_panel_direction_context.py tests/test_continuity.py tests/test_concept_projection.py` — exact capture and approval compatibility pass.

## Phase Risks and Mitigations

- Using scene-exit state for a newly proposed panel leaks future facts; capture exact beat endpoints in the deterministic reducer.
- Changing the storyboard format would conflate creative direction with layout; separate codecs and leave project formats unchanged.

## Phase Completion Checklist

- Tasks 1–2 meet acceptance; run both verification commands.
- Update the applicable checkboxes in the `v1-08-panel-direction-visual-language` index after verified completion.
