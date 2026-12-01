# Phase 1: Verified inputs and integer geometry

Plan: [v1-09-structural-nemu-layout](index.md)  
Tasks: 1–2  
Depends on: none (external prerequisites are listed in the index)

## Objective

Turn one receipt-backed chapter direction into ordered, offline layout inputs and deterministically enumerate legal RTL slot candidates.

## Current-Code Evidence

| Path | Symbols / sections | Why it matters |
|---|---|---|
| `src/nemu_graph/domain/project.py` | `Canvas`, `LayoutGeometry`, `Page.panels_in_reading_order` | Existing creative geometry is integer and top-left; this milestone produces a derived export without writing the creative revision. |
| `src/nemu_graph/domain/story_plan.py` | `StoryPlan`, `StoryPageRecord`, `StoryDialogue` | Published pagination and verbatim narrative evidence. |
| `src/nemu_graph/domain/panel_direction.py` | `PageDirectionV1`, `DirectionPageSeedV1.text_ledger`, `PanelDirectionManifestV1` | Supplies the ordered panels, UUIDs, scene choices and complete required text ledger. |
| `src/nemu_graph/repositories/workflow_sqlite.py` | `WorkflowRuntimeRepository.open_direction_read`, `_PanelDirectionStore.get_by_id`, `get_seed` | Verifies receipt, canonical bytes, and immutable registrations without a provider. |
| `src/nemu_graph/transport/workflow_runtime.py` | `read_direction`, `_load_revision` | Precedent for a read-only adapter and verified pinned revision. |
| `tests/test_boundaries.py`, `docs/architecture.md` | `ALLOWED`; §Reserved deterministic composition invariants | Layout must stay pure and integer-based. |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/domain/structural_nemu.py` | Create | Frozen versioned input/output and geometry values; strict canonical codecs. |
| `src/nemu_graph/domain/panel_direction.py`, `src/nemu_graph/services/panel_direction.py` | Modify | Share the existing pure speaker-to-lettering classification without changing direction output. |
| `src/nemu_graph/layout/structural_input.py` | Create | Pure verified-input projection and page fingerprint. |
| `src/nemu_graph/services/workflow_effects.py`, `src/nemu_graph/repositories/workflow_sqlite.py` | Modify | Verify exact manifest-pinned seed bytes through the direction store port. |
| `src/nemu_graph/transport/workflow_runtime.py` | Modify | Read the pinned direction, seeds, StoryPlan and project revision; delegate to projection. |
| `src/nemu_graph/layout/templates.py` | Create | Presets and deterministic candidate rectangles and scoring. |
| `tests/test_boundaries.py` | Modify | Allow `transport → layout`; keep all existing forbidden edges. |
| `tests/support.py` | Modify | Share real fixture publication for original and redirected direction, with optional project setup. |
| `tests/test_structural_input.py`, `tests/test_structural_templates.py` | Create | Receipt-backed projection and exact integer geometry checks. |

## Task 1: Verify and project published direction inputs

### Intent

Pin narrative, panel and text identities once before the geometry engine runs; make absence of concept approval immaterial.

### Implementation Steps

1. Add a keyword-only `expected_sha256: str | None = None` to `PanelDirectionStore.get_seed` and `_PanelDirectionStore.get_seed`. Preserve the current default path and verify the stored raw payload against the row digest as today. When given an expected digest, require the raw digest to equal the manifest pin and `encode_direction_seed(decoded) == raw_payload`; a missing pinned row or any mismatch/decode failure is `StorageError`. Do not change the stored schema or legacy callers.
2. Add `load_structural_inputs(project_root: Path, *, direction_id: str, preset: StructuralPreset)` to `transport/workflow_runtime.py`. Require 64 lowercase hex characters. In one `open_direction_read()` context call `get_by_id` and read each seed for `published.run_id` using `ref.seed_sha256` as the expected digest. Read the exact `story_plan_id` via `open_story_plan_read().get_by_id`, and `base_revision_id` via `_load_revision`. Require matching project/chapter/base revision in the direction manifest, pages, seeds and StoryPlan and matching visual revision, story and continuity pins between manifest/pages/seeds. Verify that the pinned revision contains this project/chapter. A missing referenced StoryPlan or revision is inconsistent published evidence; a missing or unready requested direction retains its native error. Never substitute the current head or a later approval revision.
3. Add pure `project_structural_inputs` in `layout/structural_input.py`. Match page count, ordinal and reveal IDs from both the page and seed to `StoryPlan.pages`. Compare both ordered `(beat_id, event_ids)` sequences to the matching `StoryBeatRecord`s in StoryPlan page order. Derive the expected page event set from those records, not the direction or seed. Preserve the `PageDirectionV1.panels` tuple as the explicit RTL sequence; never use storyboard panel array order, infer new panel IDs, group beats again, or repaginate. Keep `PanelDirectionV1.id` and ordered `beat_ids`. Use `uuid5(chapter_id, "nemu:structural-page:v1:<page_number>")` for a page ID; it is stable for redirection of existing page slots, not a claim of identity across repagination in a future schema.
4. Move the pure classifier `services/panel_direction.py::_text_kind` into `domain/panel_direction.py` as `direction_text_kind` and have both consumers call it: exact `SFX` → `sfx`, `Narrator` → `caption`, otherwise `dialogue`. Match the entire `DirectionPageSeedV1.text_ledger` to `StoryPlan.dialogue` filtered to the independently verified page event set and sorted by event ID, checking speaker, classified kind, verbatim payload and digest. Match flattened allocations in their published order (RTL panels, each panel's allocation tuple) one-to-one against the ledger on `(event_id, kind, text, sha256)`; reject out-of-order allocations rather than sorting them. Copy the region preference by `region_ordinal`. Text ID is `uuid5(page_id, "nemu:structural-text:v1:<event_id>")`; keep the event ID, kind, verbatim text and digest. Do not recover absent required text by guessing or by reading mutable authoring sources.
5. Project role, shot, camera, emphasis, ordered blocking and eyelines, region preferences, and a boolean location placeholder flag (selected v2 segment has a location; in v1 use a location present in the first covered beat's snapshot, otherwise false). Keep subject keys only as opaque join identities, with no user labels or art. Ignore approval records, visual assets and design text for structural geometry; direction that was produced with approved or textual references is equally valid. Do not create an approval selector.
6. In `tests/support.py`, pass the existing optional `published_project` seam through `publish_direction_context_fixture` and add a reusable structural direction fixture helper. Follow `tests/test_panel_direction_workflow.py::_provider` and `test_redirect_recomputes_one_page_and_preserves_siblings`: produce a fixed valid initial reply and, on an optional page-2 redirect, change only its first story panel's shot from `medium` to `close`. Return the workspace and exact published direction IDs. Use the checked-in `chapter-story-plan.md` for redirection and `chapter-story-plan-sfx.md` for lettering coverage. For the no-approval setup, publish a v2 base by removing approval records from the example catalog while keeping the character, location and continuity facts; keep the unmodified v2 fixture for mixed evidence.

### Required Interfaces and Contracts

- `StructuralChapterInputV1` contains source project/chapter/base revision, direction ID, StoryPlan ID, ordered source page/seed digests and projected pages. `StructuralPageInputV1` contains schema version, project/chapter/page ID, ordinal, resolved preset, ordered projected panels and text; no source paths, provider config, clock, run ID, mutable head or approval state. Verify supported direction page/seed versions using existing codecs; no mutation of old creative documents.
- Page input fingerprint is lowercase SHA-256 of canonical UTF-8 JSON of `{schema_version: 1, engine_version: 1, svg_version: 1, page: <full StructuralPageInputV1>}` including exactly one final LF. Use `domain/project_codec.encode_json` conventions (sorted keys, UTF-8, compact separators, no floats); preserve array order and code points. Chapter-level source pins and direction/seed digests go in the chapter manifest, outside the page fingerprint. This allows reuse when a new direction changes only another page or non-projected concept evidence. Bump the relevant engine/SVG version on behavior changes.

### Requirement Evidence

Original Request requirements 2, 5, 6 and optional approval; v1-02 creative/revision contracts, v1-05 story pagination and v1-08 immutable page and text contracts; index cases A–C and F.

### Error Handling and Logging

- Invalid selector → fixed `InvalidDataError`; propagate existing not-found/not-ready errors. Corrupted or inconsistent published provenance/text joins → fixed `StorageError("structural input provenance is inconsistent")`. Abort before touching output.
- Pure projection has no logging. At transport, DEBUG `structural_input_verified` with `command`, `project_id`, `revision_id`, `artifact_id` (direction digest); CLI logs one sanitized error code on failure. No source text, paths, or raw exceptions.

### Tests

`tests/test_structural_input.py`: use the shared real fixture helper and test original and redirected direction, dialogue/caption/SFX equality, v1/v2 direction codecs, reordered/duplicate allocations, beat-to-event drift despite matching beat IDs, and absent/mixed approval branches. Against a published fixture, change only seed JSON whitespace and recompute the row digest; the old manifest pin must reject it even though the decoded model is unchanged. Also test a matching expected digest for valid but noncanonical bytes at the store boundary, a missing pinned seed, and a direction without a receipt. Pin one fixture fingerprint and assert source-only change leaves it unchanged while an actual shot, text, UUID, or preset change does not.

### Acceptance Criteria

For `v1-09-structural-nemu-layout`, projection returns the exact published panel and text sequence and requires neither concept approval nor a provider.

### Verification

`python -m pytest -q tests/test_structural_input.py tests/test_boundaries.py` — projection and import rules pass with sockets disabled.

## Task 2: Define presets and deterministic RTL candidates

### Intent

Make the geometry and selection policy implementable using a fixed template catalog and integer arithmetic.

### Implementation Steps

1. Add `RectPx(x, y, width, height)` and the normalized rectangle contract in `domain/structural_nemu.py`. Coordinates and dimensions are strict integers (reject booleans/floats) and widths/heights are positive; rectangles are half-open `[x,x+w) × [y,y+h)`. Trim origin is top-left; +x right, +y down. RTL changes enumeration only. Bleed rectangle is `(-b,-b,W+2b,H+2b)`; safe content rectangle is `(m,m,W-2m,H-2m)`. Panel boxes and all non-background ink stay within trim, with panels in the safe content rectangle; bleed is blank background. Margins are symmetric; no single-panel bleed override.
2. Add exactly two named presets, in pixels: `manga` (default) trim `1200×1800`, bleed `24`, margin `96`, gutter `32`; `compact` trim `960×1440`, bleed `16`, margin `72`, gutter `24`. V1 has no arbitrary size overrides. Persist the resolved trim, bleed and safe rectangles, plus gutter, in the layout and manifest; use trim dimensions for normalization. Put the preset-to-frame mapping in `domain/structural_nemu.py` so codecs, templates and the repository can verify it without new dependencies.
3. Represent each template as rows of positive integer width weights listed in RTL order and a positive height weight per row. Before splitting, subtract `(count−1)*gutter` from the corresponding available dimension. For available content `A`, each share is `floor(A*cumulative_weight/total_weight) − floor(A*previous_cumulative_weight/total_weight)`. Assign heights from top; assign widths from the safe rectangle's right edge stepping left by the width and gutter. No spanning or floating boxes. Assign the nth panel to the nth generated slot, collecting rows top-down, then right-to-left; explicit `reading_order` is the UUID tuple and `z_index` is zero-based in that same sequence.
4. Implement the catalog below with IDs `p<N>-a`, `p<N>-b` where present, and `p<N>-safe`. Each `height:[widths]` tuple is one row. Collapse identical safe/normal geometry during trial, retaining the normal ID. Support 1–8 panels; zero is `invalid_panel_count`, over eight is `page_overfull`; preserve all panels for remediation.

| Count | A | B | Safe |
|---|---|---|---|
| 1 | `1:[1]` | — | same as A |
| 2 | `1:[1,1]` | `3:[1];2:[1]` | `1:[1];1:[1]` |
| 3 | `3:[1];2:[1,1]` | `2:[1,1];3:[1]` | `1:[1];1:[1];1:[1]` |
| 4 | `1:[1,1];1:[1,1]` | `2:[1];1:[1,1];2:[1]` | `1:[1];1:[1,1];1:[1]` |
| 5 | `2:[1];1:[1,1];1:[1,1]` | `1:[1,2];2:[1];1:[2,1]` | `1:[1,1];1:[1,1];1:[1]` |
| 6 | `1:[1,1];1:[1,1];1:[1,1]` | `2:[1];2:[2,1];1:[1,1,1]` | same as A |
| 7 | `1:[1,1];1:[1,1,1];1:[1,1]` | `2:[1];1:[1,1,1];1:[1,1,1]` | `1:[1,1];1:[1,1];1:[1,1,1]` |
| 8 | `1:[1,1,1];1:[1,1];1:[1,1,1]` | `2:[2,1];1:[1,1,1];1:[1,1,1]` | `1:[1,1];1:[1,1,1];1:[1,1,1]` |

5. Score A/B in descending order by `Σ(4*emphasis_weight*area_units + 2*shot_fit + text_demand*width_units)`. `area_units=floor(100*slot_area/safe_area)`, `width_units=floor(100*slot_width/safe_width)`, emphasis `low=0, normal=1, high=3`; `text_demand=min(12, Σ(1+ceil(source_codepoint_count/24)))` over panel allocations. Shot fit is 100 if the following holds, else 0: `establishing/wide` if `2w≥3h`; `close/extreme_close/detail` if `2h≥w`; `medium` if `w≤2h` and `h≤2w`. Break ties by ASCII template ID. Try ranked candidates, then distinct safe candidate from the table. For a count where safe duplicates a normal candidate, that geometry already participated; do not retry it. Candidate validation and fixed diagnostics come from Task 3.

### Required Interfaces and Contracts

- `ranked_candidates(page: StructuralPageInputV1) -> tuple[TemplateCandidate, ...]` in `layout/templates.py`; pure, with semantic failure represented by Task 3 rather than silent empty output. `TemplateCandidate` carries ID, slot rectangles in RTL, the integer score, and whether it is the distinct safe variant.
- Derive normalized edges with exact integer ratios: `{x0_num:x, x1_num:x+w, x_den:W, y0_num:y, y1_num:y+h, y_den:H}` in trim coordinates. For a contained content/region rectangle use the same form after subtracting the panel origin and use panel width/height as denominators. These are ratios in `[0,1]`, unreduced for easy comparison; no decimal floats, and no reverse rounding. Trim and bleed themselves remain integer rectangles. Reject any stored normalized representation that disagrees with px. Export bounding boxes exclude framing stroke.

### Requirement Evidence

Original Request requirements 1–3, 5, 8; `docs/project-format.md` §Explicit Japanese reading order and `docs/architecture.md` §Reserved deterministic composition invariants; index cases B and D.

### Error Handling and Logging

No logging inside arithmetic. Return deterministic candidate/kind status to the caller; transport DEBUG records `structural_template_selected` with allowlisted `entity_id`, `variant` and `disposition`. Unknown preset is invalid input, not fallback.

### Tests

`tests/test_structural_templates.py`: on both presets, exact rects for 1, 2, 4 and 5 slots and 1–8 catalog enumeration; assert row fill after division remainder, gutters, origin, normalized exactness and RTL independently of dict order. Test score ranking for changed emphasis, wide/close and text-heavy panels; equal scores use ID tie-break. Check 0, 9 and non-integer inputs, and no duplicate candidate geometry. For `manga`/`p4-a`, expect `(616,96,488,788)`, `(96,96,488,788)`, `(616,916,488,788)`, `(96,916,488,788)` in RTL.

### Acceptance Criteria

`v1-09-structural-nemu-layout` reproducibly generates positive, reusable integer boxes with exact normalized coordinates and a finite ranked RTL catalog.

### Verification

`python -m pytest -q tests/test_structural_templates.py` — integer reference cases and selection rules pass.

## Phase Risks and Mitigations

- Published direction and StoryPlan have separate lifecycles: bind and validate both by exact digest; never fall back to head or partial data.
- A direction redirection may replace a panel ID upstream; preserve the new upstream ID exactly and do not fabricate continuity across such a replacement.

## Phase Completion Checklist

- Tasks 1–2 satisfy acceptance and the offline commands pass.
- Update only [v1-09-structural-nemu-layout](index.md)'s verified task checkboxes.
