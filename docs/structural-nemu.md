[Back to README](../README.md) · [Project Format](project-format.md)

# Structural Nemu (v1-09)

Structural Nemu turns one completed, receipt-backed panel direction into a
deterministic manga page layout and a self-contained SVG storyboard. It is an
offline derived export: it never rewrites the creative revision, editor map,
panel direction, prompts, or `.kra` files, and it needs no provider, GPU,
ComfyUI, renderer, Krita, or concept approval after fixture planning.

## Command

```sh
nemu structural-nemu \
  --project-root ./project \
  --direction-id <64-lowercase-hex> \
  [--preset manga|compact] \
  [--log-level DEBUG|INFO|WARNING|ERROR]
```

The default preset is `manga` and the default CLI log level is `WARNING`.
Success writes one canonical JSON document to stdout:

```json
{"manifest_id":"<sha256>","manifest_path":"pages/exported/structural-nemu/manifests/<sha256>.json","page_count":3}
```

`--direction-id` is the SHA-256 of a published panel-direction manifest. The
command reads the exact manifest, its pinned page and seed bytes, the referenced
StoryPlan, and the pinned creative revision. A missing or unready direction
keeps its native error; inconsistent provenance is a fixed `storage_error`.
Approvals are not layout inputs and cannot block the command.

Exit status follows the normal Core convention: `2` for usage, `invalid_data`,
`not_found`, and `direction_not_ready`; `1` for `storage_error` and other
operational failures; `0` on success. A layout failure prints one compact
stderr diagnostic with `error_code`, fixed `message`, and ordered `failed_pages`
(findings plus `omitted_count` per page), leaves stdout empty, and writes no new
manifest.

## Relationship to optional rendering

Structural Nemu is the default, fully offline storyboard path; it needs no
renderer, model, GPU, or network. `nemu render panel` can later consume a
published structural page strictly as a placement reference while requesting an
independent raster size. Disabling or failing the optional ComfyUI backend never
blocks structural export, and a missing backend fails closed with
`render_unavailable` pointing back to this command. See
[ComfyUI Render Drafts](comfyui-rendering.md).

## Geometry contract

All geometry is integer, top-left, half-open `[x, x+width) × [y, y+height)`.
`+x` is right and `+y` is down. RTL changes enumeration only; screen coordinates
are never flipped. Panel and text UUIDs come from direction (panel UUIDs are
preserved exactly) and derived structural IDs:

- page: `uuid5(chapter_id, "nemu:structural-page:v1:<page_number>")`
- text: `uuid5(page_id, "nemu:structural-text:v1:<event_id>")`

| Preset | Trim | Bleed | Margin | Gutter |
|---|---|---|---|---|
| `manga` | 1200 × 1800 | 24 | 96 | 32 |
| `compact` | 960 × 1440 | 16 | 72 | 24 |

`bleed = (-b, -b, W+2b, H+2b)`; `safe = (m, m, W-2m, H-2m)`. Panels stay inside
the safe rectangle; all ink stays inside trim except the blank bleed background.
Normalized edges are exact unreduced integer ratios in trim coordinates:
`{x0_num, x1_num, x_den, y0_num, y1_num, y_den}`. Child boxes use panel-local
ratios after subtracting the panel origin.

Templates are enumerated from a fixed catalog for 1–8 panels. Each candidate is
scored by `Σ(4*emphasis*area_units + 2*shot_fit + text_demand*width_units)` with
ASCII template-ID tie-breaking. The first valid ranked candidate wins. If none
fits, one distinct `p<N>-safe` template is tried; a passing fallback emits a
bounded advisory. There is no general optimizer, repagination, arbitrary page
size, or silent panel/line deletion.

Lettering reserves `24` px font cells, `32` px line pitch, `12` px padding, a
`40` px shot-note band, `8` px gaps, panel minima `216 × 192`, art minimum
`96 × 96`, and a `12` px panel inset. Horizontal Japanese text preserves source
order inside its box; Japanese page/panel order is RTL.

## Outputs and reuse

Everything lives under the Core-owned `pages/exported/structural-nemu/` tree:

| Path | Content |
|---|---|
| `by-input/<input_sha256>.json` | Cache pointer to one page layout and SVG. |
| `layouts/<layout_sha256>.json` | Canonical layout envelope with input/SVG fingerprints and the typed layout. |
| `svg/<svg_sha256>.svg` | Self-contained structural page preview. |
| `manifests/<manifest_sha256>.json` | Immutable chapter export; its digest is the manifest ID. |

The page input fingerprint covers the full projected page input plus schema,
engine, and SVG versions. Source page/seed digests and direction identity live in
the chapter manifest instead, so an unrelated page redirect or non-projected
concept evidence can reuse an unchanged page. A chapter manifest is published
last; a failed or interrupted run may leave reusable page objects but never a
partial chapter. Identical inputs produce byte-identical layout, SVG, and
manifest bytes. A conflicting write or tampered object is a fixed storage error,
never silently repaired.

To open the sample from a manifest, read `pages` in the manifest and resolve each
`svg_sha256` and `layout_sha256` under the paths above. The layout records the
exact panel/art/note/text rectangles, normalized edges, template ID, RTL reading
UUIDs, and display lines. Later layered export and `.kra` mapping should pin the
manifest ID together with the panel UUIDs and treat a bbox as belonging to that
manifest revision, not as invariant across redirects.

## Validation and diagnostics

`validate_layout` checks exact RTL coverage, containment, minimums, pairwise
non-overlap and gutters, normalized/pixel agreement, text identity/order and
verbatim coverage, XML-safe scalars, and the fixed template catalog. Blocking
codes include `invalid_panel_count`, `invalid_text_character`, `reading_order`,
`panel_overlap`, `gutter_too_small`, `panel_clipped`, `panel_too_small`,
`text_coverage`, `text_unfit`, `region_clipped`, `region_overlap`,
`art_too_small`, and `page_overfull`. `fallback_template_used` is the only
advisory. Findings are ordered, deduplicated, and capped at 32 per page with a
separate omitted count; they never echo authored text.

## Tests and goldens

```sh
python -m pytest -q tests/test_structural_input.py tests/test_structural_templates.py
python -m pytest -q tests/test_structural_layout.py tests/test_structural_svg.py
python -m pytest -q tests/test_structural_export_store.py tests/test_structural_nemu_cli.py
```

Reviewable 1-, 2-, 4-, and irregular 5-panel fixtures live in
`tests/fixtures/structural-nemu/`. Regenerate their layout/SVG goldens only when
a deliberate engine/SVG version change is intended:

```sh
NEMU_UPDATE_STRUCTURAL_GOLDENS=1 python -m pytest -q tests/test_structural_svg.py
```

Golden scope is exact JSON/SVG bytes, element IDs, order, geometry, and reserved
text advances. Platform font rasterization is outside golden scope and never
justifies widening geometry tolerances.
