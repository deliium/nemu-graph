[← Structural Nemu](structural-nemu.md) · [Back to README](../README.md) · [ComfyUI Render Drafts →](comfyui-rendering.md)

# Layered Page Export (v1-11)

`nemu page-export` turns published structural pages into per-page OpenRaster
`.ora` documents plus matching PNG and PDF previews. It is offline and derived:
it never writes a creative revision, editor map, prompt, render draft, or
artist `.kra` file.

## Command

```sh
nemu page-export \
  --project-root ./project \
  --structural-manifest-id <sha256> \
  --inputs scripts/page-export.json \
  [--page N] \
  [--log-level DEBUG|INFO|WARNING|ERROR]
```

- `--structural-manifest-id` addresses a chapter published by
  `nemu structural-nemu`.
- `--inputs` is one workspace-relative JSON document under `scripts/` (at most
  256 KiB).
- `--page` selects one one-based page; omitted means every page.
- Stdout is canonical JSON: `{export_id, manifest_path, page_count}`.

Exit codes: `0` success, `2` invalid/not-found request, missing selector, or
missing optional export codecs, `1` storage or operational failure.

## Input document

```json
{
  "schema_version": 1,
  "font": {
    "path": "scripts/page-export-font.ttf",
    "sha256": "<sha256>",
    "index": 0
  },
  "pages": [
    {
      "page_id": "<page-uuid>",
      "drafts": [{"panel_id": "<panel-uuid>", "draft_id": "<draft-uuid>"}],
      "overlays": [
        {
          "overlay_id": "<overlay-uuid>",
          "panel_id": null,
          "path": "scripts/overlay.png",
          "sha256": "<sha256>"
        }
      ]
    }
  ]
}
```

| Field | Rule |
|---|---|
| `font` | Optional. Required only for pages that contain dialogue, caption, or SFX. `index` defaults to `0`; `.ttf`, `.otf`, and `.ttc` are accepted. |
| `pages` | Omitted pages have no selected draft or overlay. Unknown page IDs are rejected globally. |
| `drafts` | Explicit published draft IDs. At most eight per page; order is normalized to the page reading order. No implicit latest-draft selection. |
| `overlays` | User-selected PNG snapshots, topmost first. At most eight per page. `panel_id: null` means page-wide; otherwise the PNG must match the panel rectangle exactly. |
| Paths | Canonical relative paths under `scripts/`; symlinks, traversal, wrong suffixes, and digest mismatches are rejected. |

Overlay PNGs must carry alpha (RGBA/LA/PA or palette transparency). Drafts are
read as static PNGs from the immutable render journal and contained into each
panel's art frame without cropping.

## Layer tree

One `.ora` is published per page. Top-to-bottom groups:

| Group | Owner | Contents |
|---|---|---|
| Author Overlays | `artist` | Selected overlay PNG snapshots, separate from generated content. |
| SFX | `generated` | One dark glyph layer per SFX reservation, no balloon. |
| Balloons and Captions | `generated` | One drawn balloon/caption plus lettering layer per text event. |
| Panel Borders | `generated` | Two-pixel inset border per panel at its exact origin. |
| Structural Guides | `generated`, hidden | Safe area, art frame, and shot-note outlines; excluded from previews. |
| Generated Drafts | `generated` | Contained published draft image per panel. |
| Paper | `generated` | Opaque white page. |

Empty optional groups are omitted. Panels follow the stored RTL reading order;
never sort by `x` or mirror pixels. Dialogue and SFX remain verbatim JSON in the
published `.text.json` member even though their ORA layers are rasterized.

## Determinism and outputs

A page publishes five immutable page members plus one export manifest under
content-addressed paths:

| Member | Path |
|---|---|
| `.ora` | `pages/layered/page-composition/<page-uuid>/<sha>.ora` |
| PNG | `pages/exported/page-composition/<page-uuid>/<sha>.png` |
| PDF | `pages/exported/page-composition/<page-uuid>/<sha>.pdf` |
| Layer map | `pages/exported/page-composition/<page-uuid>/<sha>.layers.json` |
| Source text | `pages/exported/page-composition/<page-uuid>/<sha>.text.json` |
| Manifest | `pages/exported/page-composition/manifests/<export-id>.json` |

The manifest is published last after every member is verified. Repeated exports
on the same encoder build and pinned font reuse identical bytes. The ORA
`mergedimage.png` is byte-identical to the preview PNG; the PDF embeds the same
RGB samples with zlib instead of JPEG. The `.layers.json` map binds every ORA
group/layer ID to page, panel, text, overlay, role, owner, and revision identity.

The `.ora` follows the baseline OpenRaster layout: `mimetype` first in a stored
ZIP entry, UTF-8 `stack.xml`, `data/<layer-uuid>.png` leaves, a bounded
thumbnail, and `mergedimage.png`. Source dialogue is not promised as native
editable text in Krita.

## Diagnostics

Failures return one bounded JSON diagnostic on stderr and no stdout. Findings
use fixed codes such as `font_required`, `font_invalid`, `glyph_missing`,
`text_unfit`, `invalid_layer_png`, `invalid_layer_dimensions`,
`draft_not_published`, `draft_mismatch`, `overlay_mismatch`, and `layer_limit`.
Logs contain only allowlisted fields; source text, paths, prompts, and raw
exceptions are never logged. Transport emits the fixed events
`page_export_input_verified`, `page_export_assets_verified`,
`page_export_composed`, `page_export_member_reused`, and
`page_export_published`; the CLI owns `page_export_failed`.

A selected-page export resolves only that page's optional inputs and publishes
only that page's members. It does not read or rewrite sibling outputs, prior
manifests, or artist files. Corrupt existing members fail verified reads; they
are never silently repaired.

## Review previews and author overlays (v1-12)

An incremental review candidate is a sealed preview, not a new public export.
`workflow review-preview` reads the candidate manifest and its verified members
without rebuilding, publishing, or mutating the accepted pointer. `reject` leaves
the accepted selection and all prior exports unchanged; `approve` atomically
moves only the accepted incremental pointer.

Manual drafts remain authoritative as an ordered author overlay:

- a page overlay maps to the verified working page save and its page-level
  author slot;
- a panel overlay maps to its protected artist layer tag;
- `artist_paint` verifies the exact bounded PNG digest and seals the original
  bytes in Core-owned immutable storage;
- later AI candidates inherit the same overlay bytes and digests, and may only
  change generated layers beneath them;
- an overlay that cannot be placed without an invalid transform fails with a
  fixed code and asks for a compatible explicit artist snapshot or remap.

The Core never opens, writes, replaces, or rotates `.kra` files, artist groups,
or working bindings during preview or acceptance. A changed artist save or
creative head makes an old preview stale even when its candidate bytes still
verify.

## Future Krita migration

The export is not a v1-02 creative artifact and does not update
`editor-map.json`. A later Krita plugin may explicitly import a verified ORA and
map, resolve structural-to-creative IDs, verify the imported tree, and then save
an artist-selected `.kra` inside Krita. Generated refresh may replace only
explicitly selected generated tags while preserving artist groups, manual
lettering, and author overlays. Ambiguous IDs require an explicit choice. Core
never reads or writes `.kra` files.

## Recorded acceptance (2026-12-02)

- Export: the compact three-page `chapter-story-plan-sfx.md` fixture, page 3 with
  a verified draft and a panel overlay, produced all seven groups.
- Static: ZIP order/timestamps, `stack.xml`, sidecar map, PNG equality, PDF xref
  and inflated RGB samples passed offline.
- Editor: Krita 6.0.5 on Linux opened the fixture `.ora` through `xvfb-run -a
  krita --export --export-filename <png> <ora>` and flattened it pixel-for-pixel
  equal to the published preview PNG.
- Layer inspection: Krita saved the imported document as `.kra` and its
  `maindoc.xml` records all seven groups in order — Author Overlays, SFX,
  Balloons and Captions, Panel Borders, Structural Guides, Generated Drafts,
  Paper — with the artist overlay group visible, the guides group `visible="0"`,
  readable layer names carrying sidecar UUIDs, and exact layer origins.
- PDF: `pdfimages -png` recovered RGB samples byte-identical to the preview;
  `pdftoppm -r 72` produced the same orientation and dark-pixel extent
  (centroid within two pixels). Layer toggling was not exercised through GUI
  clicks; imported visibility flags and the sidecar map are the recorded basis.
  Native editable text is not claimed.

## Verification

```sh
python -m pip install -e '.[dev,page-export]'
python -m pytest -q tests/test_page_composition_inputs.py tests/test_page_raster.py \
  tests/test_page_export_formats.py tests/test_page_export_store.py tests/test_page_export_cli.py
python -m pytest -q \
  tests/test_page_export_cli.py::test_krita_acceptance_package \
  --basetemp=/tmp/opencode/<fresh-page-export-dir>
```

The acceptance test writes `page-export-acceptance.json` in its workspace with
the exact ORA and preview paths. Open that ORA in Krita 6.0.5 (or 5.2+ legacy) and compare the
flattened result with the preview. Interactive GUI layer toggling is still a
manual check; the exported visibility flags and sidecar map are the recorded
basis until that step is performed.

## See Also

- [Structural Nemu](structural-nemu.md) — published page geometry, text reservations, manifests
- [ComfyUI Render Drafts](comfyui-rendering.md) — optional draft journal and published media
- [Krita Contract](krita-contract.md) — future API and editor ownership boundary
