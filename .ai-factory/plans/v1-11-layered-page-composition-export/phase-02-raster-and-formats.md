# Phase 2: Deterministic composition and document encoders

Plan: [v1-11-layered-page-composition-export](index.md)
Tasks: 3–4
Depends on: Phase 1, Tasks 1–2.

## Objective

Build one ordered layer tree and its canonical visible composite, then encode a matching PNG, PDF and standards-conforming ORA entirely in memory.

## Current-Code Evidence

| Path | Symbols | Why it matters |
|---|---|---|
| `src/nemu_graph/composition/structural_svg.py` | `render_structural_svg` | Existing structural renderer stays unchanged; use its geometry conventions, not its serialized SVG as a raster input. |
| `src/nemu_graph/domain/structural_nemu.py` | `RectPx`, `StructuralGeometryV1`, `TextReservationV1` | Supplies boxes and text in trim coordinates without a second layout engine. |
| `src/nemu_graph/repositories/render_artifacts.py` | `png_dimensions`, `sanitize_png` | Existing source verification does not decode pixels; offline decode is still required. |
| `pyproject.toml`; `tests/test_boundaries.py` | `[project.optional-dependencies]`, `ALLOWED` | Pillow is currently optional via `comfyui`; maintain independent offline install and pure package boundaries. |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/composition/page_raster.py` | Create | Build bounded RGBA layers and one opaque visible composite. |
| `src/nemu_graph/composition/page_lettering.py` | Create | Decode pinned font bytes, validate glyphs and draw reserved lines. |
| `src/nemu_graph/export/page_previews.py` | Create | Encode deterministic lossless PNG and single-page PDF. |
| `src/nemu_graph/export/openraster.py` | Create | Encode baseline ORA and build ordered group/layer map entries. |
| `src/nemu_graph/domain/page_composition.py` | Modify | Declare versioned map, package member and encoder fingerprint types. |
| `pyproject.toml`; `tests/test_boundaries.py` | Modify | Independent `page-export` extra and narrow `transport → export` allowance. |
| `tests/test_page_raster.py`, `tests/test_page_export_formats.py` | Create | Geometry, malformed layers, lossless parity, format and reproducibility checks. |
| `tests/fixtures/page-export/` | Create | Test-only redistributable font subset covering the shipped dialogue/SFX sample, with source version, license and reproducible subset instructions. |

## Task 3: Render logical layers and flatten once

### Intent
Produce distinct editable raster parts and one authoritative RGB preview while preserving identity, geometry and author ownership.

### Implementation Steps
1. Add `page-export = ["pillow>=10,<12", "fonttools>=4.55,<5"]` independently of `comfyui`; import codecs lazily on the export path only. Pure composition APIs accept typed inputs, `bytes`/`BytesIO` and images, not filesystem paths. Keep package `__init__.py` docstring-only.
2. `compose_page(...) -> ComposedPageV1` produces trim-sized output and an ordered tree of clipped RGBA layer images with integer origins. Use top-to-bottom order: **Author Overlays**, **SFX**, **Balloons and Captions**, **Panel Borders**, **Structural Guides**, **Generated Drafts**, **Paper**. Omit empty optional groups, never emit an empty ORA stack. Panel entries within each group follow `layout.reading_order`, lettering follows each panel's text tuple, and artist entries follow explicit input order. All groups use normal source-over, full opacity and isolated rendering. Hidden structural guides have their own group and are excluded from previews. Paper is opaque white. Both other layer owners and groups use `generated` except the author group and its snapshot layers, which use `artist` in the export map.
3. Draw a two-pixel black inset border for each panel; draw safe rectangle and panel-art/shot-note rectangles on one transparent, hidden, page-size guide layer with one-pixel outlines. Convert half-open rects to inclusive primitive extents only at draw calls. Draw white filled outlined rounded boxes for dialogue and outlined rectangular boxes for captions, one layer per text event; SFX is an independent dark glyph layer without a balloon. Use only the pinned reservation box; no balloon tails, inferred lettering, text replacement, geometry adjustment or mirroring. Keep panel registration via leaf IDs and origins.
4. Decode only static PNG from the bytes bounded and verified in Task 2. Confirm expected dimensions before pixel decode and reject >4,194,304 pixels. Reject truncation and unreadable pixels; RGB/RGBA and valid PNG palette/alpha inputs normalize to RGBA via supported Pillow conversion. Overlay sources must have alpha or PNG transparency and exact expected dimensions, and are composited at trim origin or panel origin without resize. Generated drafts use a deterministic contain fit into `panel.art`, preserve aspect ratio with `min(frame_w/src_w, frame_h/src_h)` and integer floor (minimum 1), center with floor offsets and resize with LANCZOS. Never crop or draw outside the frame; clear source metadata.
5. `page_lettering.py` opens exact font bytes and face index via `BytesIO`, selects Pillow BASIC for deterministic horizontal Japanese/Latin placement, and checks drawable characters against the selected `fontTools` cmap. Respect source display lines and fixed 12 px padding and 32 px line pitch. Choose one integer font size per reservation, trying 24 down to 12. Measure ink bounds including overhang, vertically center ink in each cell, and align its left or right edge to the padded box edge using `TextReservationV1.anchor`. A right anchor changes placement only; preserve the original character sequence. Blank or space-only lines advance pitch without ink. Fail if nothing fits; preserve original string and source slices independently of display without tofu, fallback fonts, bidi/vertical layout, or truncation.
6. Derive the opaque RGB composite by applying visible groups/layers bottom-to-top from the same stored RGBA pixels and origins; composite isolated groups from transparent before applying to the page. Flatten over Paper; use this RGB result for all encoders. Process one page at a time. Capture encoder recipe version plus Pillow, FreeType, fontTools and zlib versions in provenance; determinism is required for repeated inputs on the same supported encoder build and pinned font. Bump recipe version for intentional output changes.

### Required Interfaces and Contracts
- `ComposedPageV1` is a transient output with geometry, group/leaf IDs, visibility, origins and pixels; it has no path selectors or approval objects in rendering data. Reuse `PageExportFindingV1` from Task 1 for all layers: up to 32 deterministic findings plus omitted count, with fixed codes and page/panel/text/overlay IDs or role as applicable.
- Layer bounds are validated before serialization; reject duplicate logical IDs, unsupported format, missing glyphs, text overflow or inconsistent dimensions rather than silently dropping a malformed selected layer.

### Requirement Evidence
Index cases A–E; original request on deterministic layers, RTL and artist separation; `docs/structural-nemu.md` — geometry contract.

### Error Handling and Logging
Report `font_required`, `font_invalid`, `glyph_missing`, `text_unfit`, `invalid_layer_png`, `invalid_layer_dimensions`, and `layer_limit` as bounded safe findings (`invalid_data` for caller-supplied files, `storage_error` for invalid sealed draft bytes or internal layer invariants). Composition raises typed safe errors and never logs. Transport logs DEBUG `page_export_composed` with page `entity_id` and `disposition`, or one sanitized failure event.

### Tests
Use shipped structural layout goldens and the subset font in `tests/test_page_raster.py`; assert IDs and RTL order, border extents, deterministic contain fit and offset rounding, clipping, hidden guides, untouched source text, caption/dialogue/SFX separation and independently toggleable author overlays. Assert both left- and right-anchored ink bounds, blank lines, and unmirrored asymmetric text. Exercise missing font, missing glyph, overflow, PNG shape/alpha/animation, bounds, corrupt pixel streams and stable findings. Include alpha-over pixel checks across adjacent roles.

### Acceptance Criteria
`v1-11-layered-page-composition-export` produces separate raster layers and one trim-sized preview with the same RTL structure, no dropped source text, and a distinct author overlay.

### Verification
`python -m pytest -q tests/test_page_raster.py tests/test_boundaries.py tests/test_packaging.py` — raster and package isolation checks pass.

## Task 4: Encode OpenRaster and matching previews

### Intent
Deliver interoperable layer assets and previews whose visible pixels come from one canonical composite.

### Implementation Steps
1. In `export/page_previews.py`, encode RGB PNG once with fixed Pillow options (`optimize=False`, compression level 6, no metadata) and return those exact bytes for both preview PNG and ORA merged image.
2. Write a small deterministic one-page PDF 1.4 encoder for opaque RGB only: fixed object order (catalog, pages, page, contents, image), byte-offset xref and trailer; `MediaBox` equals trim dimensions in points (72 DPI), and one noninterpolated `/DeviceRGB`, 8-bit image placed at full size via `q`, matrix, `Do`, `Q`. The image stream is zlib level 6 over the same RGB sample bytes, no JPEG or PDF library timestamps, metadata, IDs or font assets. Explicit byte lengths and fixed line endings. Preserve top-left display orientation under PDF image-coordinate rules; use an asymmetric test.
3. In `export/openraster.py`, emit a ZIP with `mimetype` first, `ZIP_STORED`, exactly `image/openraster`; then UTF-8 `stack.xml`; all referenced `data/<layer-uuid>.png` leaves in depth-first XML order; `Thumbnails/thumbnail.png` (8-bit non-interlaced, no upscaling, maximum 256×256, same composite), and `mergedimage.png`. Use fixed ZIP entry timestamps, permissions and platform flags; store already compressed PNGs, use fixed compression if compressing XML. No archive comments, source metadata, unreferenced entries or custom editor attributes.
4. Emit `<image version="0.0.4" w="…" h="…" xres="72" yres="72">` with one attribute-free root `<stack>`. Non-root groups have explicit `name`, `isolation="isolate"`, normal `composite-op="svg:src-over"`, `opacity="1.0"` and visibility. Leaves have unique display names such as `Panel border [<layer-uuid>]`, unique `src`, integer `x`/`y`, normal mode, opacity and visibility; topmost entry is first. Group names remain readable. Use an XML serializer, no hand-built attribute escaping. RGB previews and RGBA layer files carry no arbitrary metadata.
5. Emit a separate `PageLayerMapV1` JSON member with exact base/visual revision, page, structural manifest/layout, ORA digest, RTL panel IDs and depth-first ordered rows `{id,parent_id,kind,role,owner,panel_id,text_id,overlay_id,name,src}` (nullable where inapplicable). Map each row to one stack/layer and check leaf `src` and names; names are lookup/display hints, sidecar UUIDs are the stable identity. Keep text JSON separate. Add only `export` to the transport allowlist in `tests/test_boundaries.py`; serializers import no adapters or filesystem functions.

### Required Interfaces and Contracts
- `encode_page_previews(composed)` returns PNG and PDF bytes; `encode_openraster(composed, merged_png)` returns bytes and ordered map rows. Byte publication is Task 5.
- The PDF is per page; no chapter book PDF, printer bleed, native text or font embedding in v1-11. Text layers are ordinary PNG raster layers with source JSON alongside.

### Requirement Evidence
Index cases D–G; OpenRaster baseline file and stack specs linked in index; original request on matching previews and `stack.xml`.

### Error Handling and Logging
Reject internal duplicate IDs/names/sources, inconsistent or unsupported layer trees and encoder failures as fixed `storage_error` prior to visible publication. No encoder logging; transport logs only bounded safe status. Never serialize exceptions or source file paths.

### Tests
In `tests/test_page_export_formats.py`, independently read the ZIP header/ordering/timestamps, parse XML, check group/leaf offsets, IDs and referenced PNGs, thumbnail size and merged PNG bytes. Recompose exported leaves independently and compare RGB with preview. Verify PDF xref offsets and inflate the PDF image stream for exact RGB equality and test orientation with a real PDF renderer in Task 6. Repeat all outputs from clean inputs; compare digests and bytes and reject malformed output trees.

### Acceptance Criteria
`v1-11-layered-page-composition-export` produces baseline ORA, byte-identical PNG/merged image and a lossless PDF image from the same composite. Every stack/layer maps one-to-one to a sidecar row.

### Verification
`python -m pytest -q tests/test_page_export_formats.py tests/test_page_raster.py tests/test_boundaries.py` — ZIP, XML, PNG and PDF checks pass without a network or editor.

## Phase Risks and Mitigations

- Font and codec builds may change raster bytes; pin font bytes and version output recipes, and document the determinism scope.
- A render tree can look correct flattened while dropping layers on import; validate ZIP/XML independently and retain the Krita import gate in Phase 3.

## Phase Completion Checklist

- Tasks 3–4 satisfy their acceptance criteria and verification commands.
- Update Tasks 3–4 only in [v1-11-layered-page-composition-export](index.md) after verification.
