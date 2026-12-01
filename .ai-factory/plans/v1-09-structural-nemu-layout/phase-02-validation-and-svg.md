# Phase 2: Validate reservations and render structural SVG

Plan: [v1-09-structural-nemu-layout](index.md)  
Tasks: 3–4  
Depends on: Phase 1 / Tasks 1–2

## Objective

Accept only complete, legible RTL geometry, then serialize it to self-contained, deterministic SVG without a renderer or font-measurement runtime.

## Current-Code Evidence

| Path | Symbols / sections | Why it matters |
|---|---|---|
| `src/nemu_graph/domain/project.py` | `LayoutGeometry`, `Page` | Existing validation covers bounds and explicit ID order, but not panel overlap, lettering space or visual order. |
| `src/nemu_graph/domain/panel_direction.py` | `PanelDirectionV1`, `BlockingEntryV1`, `EyelineEntryV1`, `RegionV1` | Typed source for notes, marks, RTL allocation and text region preferences. |
| `src/nemu_graph/composition/__init__.py`, `tests/test_boundaries.py` | reserved package; `ALLOWED` | Composition can consume layout and domain, without I/O or editor code. |
| `docs/architecture.md` | §Reserved deterministic composition invariants | Stable element IDs and byte output; SVG has no scripts or external references. |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/domain/structural_nemu.py` | Modify | Validated page, slot, reservation, line and diagnostic models. |
| `src/nemu_graph/layout/structural_layout.py` | Create | Deterministic lettering measurement, geometry validation, candidate selection and fallback. |
| `src/nemu_graph/composition/structural_svg.py` | Create | Pure SVG serialization of validated layout and projected marks. |
| `tests/test_structural_layout.py`, `tests/test_structural_svg.py` | Create | Geometry, coverage, overflow and render contract tests. |
| `tests/fixtures/structural-nemu/` | Create | Reviewable fixed-ID inputs, JSON and SVG goldens for one-, two-, four- and irregular five-panel pages. |

## Task 3: Reserve letter space and validate candidates

### Intent

Make panel geometry, reading order and lettering capacity enforceable. A bad fit must be diagnosed or retried with an enumerated template, never repaired by dropping material.

### Implementation Steps

1. Add `layout_page(page: StructuralPageInputV1) -> StructuralPageResult` and `validate_layout(page, layout) -> tuple[LayoutDiagnosticV1, ...]` in `layout/structural_layout.py`. Preflight the count, preset, nonempty exact panel/text IDs and allowed XML text (defined below); never try fallback for malformed input. For each ranked candidate, construct slots and reserve lettering. Validate; choose the first valid candidate. A distinct passing safe candidate emits `fallback_template_used`; passing another ranked candidate is ordinary selection. If all fail, emit `page_overfull` plus the first-ranked candidate's sorted issues so remediation is reproducible. A page over eight panels is diagnosed without splitting or reducing it.
2. Geometry minimums: slot at least `216×192` px; inset its content by `12` on all sides. Reserve a `40` px shot-note band at the top, then an `8` px gap. Reserve one full inner-width box per text allocation, in source-event order with `8` px between boxes. Use a bottom stack only if all allocations are `lower` and at least one exists; otherwise the whole ordered stack is above art. `trailing` anchors its lines to the left padding (right is leading in RTL); all other preferences default to right anchoring. Upper/lower are hints, and a mixed request preserves text order first. Reserve a gap of `8` px between text and art when text exists. Art receives the remaining full inner width and at least `96×96` px. Set no extra text-dependent minimum outside these rules.
3. Measure without platform fonts: use `24` px font size, `24` px fixed budget per non-tab Unicode scalar, line pitch `32` and padding `12` on each side. Treat CRLF, CR and LF as explicit line breaks in display only, preserve empty lines, and count each tab as four spaces. At scalar level, prevent breaks before U+0300–036F, U+3099–309A, U+FE00–FE0F, U+E0100–E01EF or U+1F3FB–1F3FF, and on either side of U+200D. Greedily wrap at the largest fitting boundary from left to right; no trimming, word dropping or hyphen insertion. Max line cells are `floor((box_width−24)/24)`; a nonempty indivisible group that exceeds capacity fails with `text_unfit`. Box height is `24+32*n_lines`; baseline of line `i` (zero-based) is `box_y+12+24+32*i`. Store source offsets and display lines (tab expansion and break handling are display-only) and preserve the full original text/digest. This is deterministic storyboard lettering, with horizontal Japanese text inside boxes; Japanese page/panel order is RTL. Final typography, vertical typesetting, and font-dependent ink metrics are separate.
   - Each line stores zero-based half-open Unicode code-point offsets `source_start`, `source_end`, and `break_end` into the verbatim allocation, plus `display_text` and `cell_count`. Split hard breaks before wrapping. The `[source_start, source_end)` slice covers the unexpanded text; a tab is one indivisible source scalar with display width four cells. `[source_end, break_end)` consumes a hard break (two scalars for CRLF, one for CR or LF), or is empty for a soft wrap or final line. The next line starts at `break_end`. Include a final empty line after a terminal hard break and an empty line between consecutive breaks. Validate full source coverage, tab expansion and line coordinates independently of SVG.
4. Independently validate safe-rectangle containment, slot minima, unique IDs/z-indices, exact ordered coverage, exact RTL slot sequence, pairwise non-overlap and minimum gutter (if vertical projections overlap require horizontal gap ≥ `g`; if horizontal projections overlap require vertical gap ≥ `g`; also reject area intersections). Check all child boxes are in their own panel inset; note, art and allocations must be pairwise disjoint with the specified gaps. Check normalized edges against source rectangles, minimum art area, and recompute line/reservation positions and text coverage against the typed input. Missing, substituted or duplicate text and noncanonical wrap fail validation even if geometric rectangles otherwise fit. Compare template and slots against the preset catalog; cached data cannot introduce custom or clipped geometry.
5. Use diagnostic codes `invalid_panel_count`, `invalid_text_character`, `reading_order`, `panel_overlap`, `gutter_too_small`, `panel_clipped`, `panel_too_small`, `text_coverage`, `text_unfit`, `region_clipped`, `region_overlap`, `art_too_small`, `page_overfull`, `fallback_template_used`. Each finding carries severity, page number and optional panel UUID/event ID/template ID. Order by page number, RTL index (page-wide findings first), event ID (absent first), code, template ID; deduplicate exact equal findings. Report remedies with a fixed code-to-message map (choose `manga` for compact fit failures, or revise upstream page size in panels/lettering and rerun). Never echo creative content in diagnostics. Collect at most the first 32 ordered findings per page, with omitted count separated; a chapter error retains failed page numbers. No pages publish if any page fails.
   - Fit findings carry a fixed `capacity_unit` (`panels`, `cells`, `width_px`, `height_px`), `required` and `available` nonnegative integers. Over-count uses actual panel count versus 8; `text_unfit` reports the first overwide indivisible group's cells versus line capacity, or required stack height (including inter-box gaps) versus the available height after note, art minimum and gaps. For minimum-size violations report deficient axes separately; add `capacity_unit` as the final diagnostic sort tie-breaker. Clamp negative availability to zero. Only choose candidate fit remedies for capacity failures.

### Required Interfaces and Contracts

- `StructuralPageResult` is a frozen success/failure union: accepted `StructuralPageLayoutV1` plus advisory findings, or blocking findings with no geometry. A layout contains IDs, preset/pixel frames, template, explicit reading UUIDs, ordered panel rectangles and normalized edges, `z_index`, note/visual/letter boxes with panel-local normalized edges, beat IDs, text identities, verbatim text and layout display lines. Box order within a panel is typed, not inferred from XML.
- `validate_layout` verifies without file I/O or mutable global state. XML 1.0 allowed scalars: U+0009, U+000A, U+000D, U+0020–D7FF, U+E000–FFFD, U+10000–10FFFF. Reject all others before text SVG or output, with `invalid_text_character`, never substitute glyphs or corrupt source offsets.

### Requirement Evidence

Original Request requirements 1–3 and 8; v1-08 text/region and explicit RTL sequence; `docs/project-format.md` §Creative document (v2); index cases B, D and E.

### Error Handling and Logging

Pure layout returns findings with no logging. Transport logs DEBUG fixed template choice, WARNING a safe fallback (page UUID, fixed template ID, `status`), and one ERROR on failure with `error_code=invalid_data`. CLI renders the bounded diagnostic separately from logs. No user text.

### Tests

`tests/test_structural_layout.py`: check touching/intersecting rectangles and gutter violations, incorrect RTL, normalized/pixel mismatch, missing/duplicate/reordered text, out-of-bounds regions, explicit blank lines, tabs, combining marks, Japanese, max fit and one-line-over. Force distinct `p3-safe` on `manga` with 19 indivisible cells in the second panel (one Japanese scalar followed by 18 U+0301 combining marks); both ranked candidates put that panel in a short-width column, while safe has full-width rows. Test a count and a text overload that all candidates reject. Assert rejected results include every failed page number at integration and no silently deleted elements.

### Acceptance Criteria

`v1-09-structural-nemu-layout` accepts only complete nonoverlapping RTL layouts. Compact overfull inputs either fit a safe template at the same contract minimums or yield an actionable blocking diagnostic.

### Verification

`python -m pytest -q tests/test_structural_layout.py` — positive geometry and negative validation cases pass.

## Task 4: Render deterministic offline structural SVG

### Intent

Render the exact accepted boxes as an editable, readable storyboard preview, with no external assets or renderer integration.

### Implementation Steps

1. Add `render_structural_svg(page, layout) -> bytes` in `composition/structural_svg.py`; revalidate geometry/input before rendering. Use the root SVG namespace, UTF-8 with one final LF, explicit integer `width`, `height` and `viewBox` equal to bleed dimensions/frame, and `xml:lang="ja"`. Emit white bleed background, then panel groups in ascending `z_index`, with documented within-panel order: fill/frame → art/placeholder and arrows → shot notes → lettering. Use panel group ID `panel-<uuid>`, clip ID `clip-<uuid>`, text group ID `text-<uuid>`; use suffixes for children where needed. Root ID is `page-<uuid>`; data attributes include one-based RTL ordinal and event ID where applicable.
2. Use integer primitives: black 2 px panel frames stroked inside the boxes (inset the stroke center by `1`), 2 px art strokes, and per-panel clip paths as defense. Place art placeholders inside the art rect. Add a horizon line at half height when the projected location flag is true; otherwise use a dashed art outline inset `2` px when no subject is visible. For visible blocking entries, use lane centers at quarters `1/4`, `2/4`, `3/4`, and depth centers at `2/3` foreground, `1/2` middle, `1/3` background; floor all divisions. Group same lane/depth subjects in declared order; use one circle plus count indicator for groups of two or more. Circle radii are `12`, `9`, `6` from foreground to background. Draw arrows from 18 px from the relevant center to 36 px from it for left/right eyelines, clamp tips to a 4 px art inset, reverse the offset for left, and form arrowheads with two 4 px diagonal legs. `center`, `offscreen` or `averted` gets no arrow. Offscreen blocking entries get no visible subject marker. Draw the fixed shot/camera enum names on two note rows at 16 px font, baselines `note.y+16`, `note.y+34`, and no creative text in this band.
3. Draw each dialogue balloon as a rounded rectangle (`rx=12`, no tail beyond its box), captions as straight rectangles, SFX as dashed rectangles marked by `data-kind="sfx"`; show all allocated verbatim content via the display lines. Frame strokes center 1 px inside their box. Use explicit `<tspan>` positions and SVG `textLength=24*line_cells` with `lengthAdjust="spacingAndGlyphs"` for nonempty lines, `xml:space="preserve"` and right or left anchor as assigned. Include exact verbatim text as an escaped `<desc>` child per allocation for readback (numeric reference for CR); never put authoring text into IDs, URLs or markup. Empty lines keep their vertical reservation. No background font files, images, dynamic CSS or links; the SVG viewer supplies local glyphs. The no-clipping contract covers geometry and reserved display advances, not platform-specific font rasterization.
   - Set `direction="ltr"` on the lettering `<text>` element so horizontal Japanese stays in source order; right anchoring uses `text-anchor="end"` and `x=box.right−12`, left anchoring uses `"start"` and `x=box.x+12`. Panel RTL is represented by panel group order, never inherited as inline direction. Emit one positioned `<tspan>` per display line, including an empty span with no `textLength` for a blank line.
4. Use one canonical serializer (fixed tag/attribute ordering and fixed LF, no pretty-printer or processing-dependent namespace names). Escape text with `&amp;`, `&lt;`, `&gt;`; serialize attributes from fixed literals, validated IDs/ints and SVG syntax only. No scripts, `foreignObject`, DTD, external references, or inline CSS. The only URL syntax allowed is internal `url(#clip-<uuid>)`. Captions, dialogue and SFX must be parseable back to exact text from `<desc>`.

### Required Interfaces and Contracts

- Output consumes only the accepted `StructuralPageInputV1` / `StructuralPageLayoutV1` pair. No provider, editor, image backend, filesystem or installed font lookup. `render_structural_svg` returns bytes only; storage is Task 5.
- Golden policy: exact JSON/SVG bytes and zero-pixel tolerance for all geometry, ordering, identity and text reservations. Also parse XML and assert IDs, bleed, clip containment, text, and tag/attribute allowlist. Review representative SVGs in a local viewer; glyph outline/antialiasing differences are outside golden scope, never widen geometry tolerances.

### Requirement Evidence

Original Request requirements 3–7 and acceptance; `docs/architecture.md` §Reserved deterministic composition invariants; index cases C–E.

### Error Handling and Logging

Reject mismatched/corrupt layout or invalid text before serialization. Pure renderer emits no logs; transport DEBUG `structural_svg_rendered` with `entity_id` and `version` only, fixed error code on unexpected contract failure.

### Tests

`tests/test_structural_svg.py`: use four checked-in fixture/golden sets (1, 2, 4 and irregular 5; 5 selects an unequal row/column template) as one reviewable sample chapter with shared chapter ID and consecutive page numbers. Store each as `page-0N.input.json`, `page-0N.layout.json`, `page-0N.svg` under `tests/fixtures/structural-nemu/`, for N=1–4. Include dialogue, caption, literal `ザアア`, shot notes, visible and offscreen subject, arrows and escaping payloads like `&<script>`. Check exact bytes on two renders, independently parse text/boxes/IDs, preserve CR and whitespace via XML readback, and verify no external references. Document the deliberate regeneration command as `NEMU_UPDATE_STRUCTURAL_GOLDENS=1 python -m pytest -q tests/test_structural_svg.py`; tests update only the generated layout and SVG golden files under this opt-in flag, otherwise compare.

For `あ\tい\r\n\r\nう\r`, independently assert the source slices, break offsets and display spans (`あ    い`, empty, `う`, empty on a wide panel). In layout tests cover a forced soft wrap and tabs at a wrap boundary; assert actual/available values for over-count, overwide text and excessive stack height. In SVG tests check the `<tspan>` sequence and left/right anchors independently from `<desc>` readback, so preserved metadata cannot mask omitted visible lettering.

### Acceptance Criteria

`v1-09-structural-nemu-layout` produces inspectable, same-input byte-identical SVG with panel marks and complete text on all four fixture shapes, independent of platform graphics tooling.

### Verification

`python -m pytest -q tests/test_structural_layout.py tests/test_structural_svg.py` — all offline goldens and invariants pass.

## Phase Risks and Mitigations

- Variable typography across browsers: reserve integer cell advances, keep source exact, and review SVG structure and geometry rather than screenshot pixels.
- Future complex scripts: keep source text immutable; version any future shaping or wrapping policy and keep overfull output explicit.

## Phase Completion Checklist

- Tasks 3–4 satisfy acceptance and their offline commands pass.
- Update only [v1-09-structural-nemu-layout](index.md)'s verified task checkboxes.
