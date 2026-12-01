# Phase 3: Selective publication and offline acceptance

Plan: [v1-09-structural-nemu-layout](index.md)  
Tasks: 5–6  
Depends on: Phase 1 / Tasks 1–2 and Phase 2 / Tasks 3–4

## Objective

Expose a normal offline CLI entry point that reuses unchanged page exports, publishes one verified chapter manifest, and demonstrates the full flow against real published fixture inputs.

## Current-Code Evidence

| Path | Symbols / sections | Why it matters |
|---|---|---|
| `src/nemu_graph/repositories/workspace.py` | `Workspace`, `owned_path`, `publish_exclusive` | Existing workspace and exclusive temp-file/hard-link publication primitives. |
| `src/nemu_graph/repositories/sqlite.py` | `SQLiteProjectStore._publish_or_reuse` | Collision policy: reuse identical bytes only. |
| `src/nemu_graph/transport/workflow_runtime.py` | `read_direction`, `_load_revision` | Read adapters and current CLI transport boundary. |
| `src/nemu_graph/workflows/workflow_nodes.py` | `_layout`, `_compose`, `_export` | Legacy stub receipts are separate from the new explicit operation. |
| `src/nemu_graph/cli.py` | `_build_parser`, `main`, `_workflow_failure` | Thin CLI and fixed error/exit conventions. |
| `tests/support.py`, `tests/test_panel_direction_cli.py` | `publish_direction_context_fixture`, `_publish` | Existing offline fixture provider and real SQLite publication chain. |
| `pyproject.toml`, `README.md` | pytest socket denial; development checks | Verification already works offline and uses Ruff and mypy. |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/domain/structural_nemu.py` | Modify | Manifest, page reference/cache record, strict canonical encoding. |
| `src/nemu_graph/errors.py` | Modify | Typed Structural Nemu geometry failure with existing `invalid_data` code. |
| `src/nemu_graph/services/ports.py` | Modify | Layout export storage protocol using domain types only. |
| `src/nemu_graph/repositories/structural_exports.py` | Create | Owned, immutable digest paths, duplicate/corruption checks, manifest-last publication. |
| `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/cli.py` | Modify | Offline assembly and CLI with safe diagnostic mapping. |
| `tests/test_boundaries.py` | Modify | Add `transport → composition`; keep Core/editor/backend prohibitions. |
| `tests/test_structural_export_store.py`, `tests/test_structural_nemu_cli.py` | Create | Real acceptance path using Task 1's fixture helper, cache and restart/concurrency checks. |
| `README.md`, `docs/structural-nemu.md`, `docs/architecture.md`, `docs/project-format.md` | Modify / create | `/aif-docs` checkpoint: CLI, geometry/manifest, ownership and selective reuse. |

## Task 5: Publish content-addressed layouts and manifests

### Intent

Treat a manifest as the only completed chapter export, while allowing identical page work to be reused across chapter exports.

### Implementation Steps

1. Add `StructuralExportStore` to `services/ports.py` with `lookup_page(input_sha256) -> CachedStructuralPageV1 | None`, `publish_page(layout, *, input_sha256, svg_bytes) -> StructuralPageBlobRefV1`, `publish_manifest(manifest) -> Sha256`, and `read_manifest(manifest_id) -> StructuralManifestV1`. Complete pure DTOs/codecs in `domain/structural_nemu.py`. Canonical JSON as in Task 1; SHA-256 covers exact emitted bytes. Decode by supported exact version and refuse unknown fields, invalid UUID/SHA, non-integer geometry, invalid order or noncanonical JSON.
2. In `repositories/structural_exports.py`, reserve only these immutable keys beneath `pages/exported/structural-nemu/`: `by-input/<input_sha256>.json` (small record containing `input_sha256`, `layout_sha256`, `svg_sha256` and `schema_version`), `layouts/<layout_sha256>.json`, `svg/<svg_sha256>.svg`, and `manifests/<manifest_sha256>.json`. The path is derived from validated lowercase hex, never request-controlled filenames or persisted paths. Store a canonical layout envelope `{schema_version, engine_version, svg_version, input_sha256, svg_sha256, layout}`; `layout` is Task 3's pure `StructuralPageLayoutV1`, the same model covered by Task 4's JSON golden. Hash SVG bytes first, then hash the envelope for `layout_sha256`. Do not insert either output digest into the SVG. Reuse `Workspace`/`owned_path` for directories and files, and `publish_exclusive` plus byte comparison for final writes. Reject non-regular file leaves before reading; only an absent read path is a cache miss. No arbitrary output path, external filesystem write, new DB, mutable latest pointer, overwrites, or deletion.
3. A cache miss is only an absent by-input file. A hit must decode canonically, resolve both blobs within the owned tree, verify exact SHA-256 bytes and check embedded input fingerprint/version. Transport also uses `validate_layout` with current page input and checks layout IDs/preset; no template ranking or SVG rendering on a verified hit. A corrupt, dangling or conflicting key or symlink is a fixed storage error; never repair it by replacing files. Publish a miss in this order: SVG, canonical layout JSON, then by-input pointer. Racing writers producing identical bytes succeed idempotently; any collision with different bytes fails. Directory and file errors are sanitized. Use the repository's documented hard-link filesystem and process-interruption guarantees.
4. Chapter manifest contains `schema_version:1`, `engine_version:1`, `svg_version:1`, `project_id`, `chapter_id`, `base_revision_id`, `direction_id`, `story_plan_id`, `preset`, `reading_direction:"rtl"`, `geometry`, `input_sha256`, and ordered `pages`. `geometry` is `{trim, bleed, safe, gutter_px}`, carrying the exact preset frames from Task 2. A page ref has `page_number`, `page_id`, `source_page_sha256`, `source_seed_sha256`, `input_sha256`, `layout_sha256` and `svg_sha256`. Compute the chapter input fingerprint from the same manifest object before adding `input_sha256` and with `layout_sha256` / `svg_sha256` omitted from each page ref. Manifest ID is SHA-256 of complete canonical manifest bytes, not a field within those bytes. Neither sequence includes runtime status, the wall clock, a root path, or cache statistics.
5. Both manifest publication and `read_manifest` verify consecutive nonempty pages, unique page IDs, the supported preset and derived geometry, and a recomputed chapter fingerprint. Resolve each page's immutable layout envelope and SVG directly by the reference digests, check bytes and versions, and compare the envelope's input/SVG digests and the layout's project/chapter/page ID, page number, preset and frames to the enclosing manifest/ref. Cache lookup uses that same member verifier but starts from the by-input record; neither manifest path depends on that index. `read_manifest` additionally verifies its own canonical bytes against the requested manifest ID and does not scan directories or reopen source databases.
6. Assemble `export_structural_nemu` in `transport/workflow_runtime.py`: load verified chapter inputs; compute fingerprints, lookup/validate hits, and layout/render misses into memory. Raise `StructuralLayoutInvalidError` (subclass of `InvalidDataError`, fixed message `structural layout is invalid`) with ordered safe failed-page findings if any page fails; do this before creating output directories. Then publish/reuse page objects and publish the chapter manifest last. In a process/storage interruption, completed entries may remain reusable, but no new manifest is visible until all members verify. An exact rerun yields the same manifest even after interrupted publication; previous export manifests and pinned revisions remain readable.

### Required Interfaces and Contracts

- `publish_page` accepts the typed layout (including project/chapter/page identity, frames and advisories), the input fingerprint, and SVG bytes and returns the page's input/layout/SVG digest tuple; transport joins source page/seed digests to build the chapter ref. `CachedStructuralPageV1` contains the validated typed layout and blob digests; consumers derive paths from the keys. Complete-but-unreferenced immutable page objects are cache entries, never a published chapter result.
- `export_structural_nemu(project_root: Path, *, direction_id: str, preset: StructuralPreset) -> StructuralExportResult` returns the manifest ID, canonical project-relative manifest path, and manifest; the entry point uses only existing project and effects reads plus new export writes.
- Keep `errors.py` a shared leaf: the new exception stores the bounded, JSON-safe failed-page projection prepared by transport (only the diagnostic fields defined in Task 3). It does not import domain or transport models.

### Requirement Evidence

Original Request requirements 5–6, 8; `docs/architecture.md` §Workspace ownership and §Publication protocol, `docs/project-format.md` published-data conventions, `.ai-factory/RULES.md`; index cases E–G.

### Error Handling and Logging

Layout failures are fixed `InvalidDataError`-family failures with safe typed findings. Owned output errors, corrupt bytes and collision mismatches map to fixed `StorageError`. Log DEBUG `structural_page_cache` with page UUID and hit/miss disposition, INFO `structural_manifest_published` with artifact ID and project ID. Store never logs raw exception strings or paths.

### Tests

`tests/test_structural_export_store.py`: use a real temporary `Workspace` and test virgin miss, exact duplicate, occupied/symlink path rejection, tampered JSON/SVG/ref, racing identical requests, injected failure between member and manifest writes, retry convergence, no incomplete manifest, and preservation of earlier manifests. Verify cross-root byte equality (same content and fixed IDs), and layout-failure preflight creates no new output objects via the transport integration test.

Remove the by-input record after publication and assert manifest readback still verifies; corrupt the record and assert manifest readback still verifies but cache lookup fails. Swap two existing SVG references or layout envelopes (real, correctly hashed files) and require rejection on binding checks. Test preset/frame and chapter-fingerprint mismatches separately from file digest failures.

### Acceptance Criteria

`v1-09-structural-nemu-layout` exports reusable page-level IDs, boxes and fingerprints; equal inputs produce equal manifest/SVG bytes; one-page changes reuse unchanged page blobs and do not mutate old exports.

### Verification

`python -m pytest -q tests/test_structural_export_store.py tests/test_boundaries.py` — owned, immutable storage and import boundaries pass.

## Task 6: Wire offline CLI and prove sample acceptance

### Intent

Deliver a CLI path that readers can exercise after fixture direction is published, independent of graphics backends and workflow scheduling.

### Implementation Steps

1. Extend `_build_parser` / `main` in `cli.py` with `nemu structural-nemu --project-root ROOT --direction-id SHA256 [--preset manga|compact] [--log-level DEBUG|INFO|WARNING|ERROR]`; default preset `manga`, log level `WARNING`. Use transport DTO re-exports. Exit 0 and emit one canonical JSON document with only `manifest_id`, `manifest_path` and `page_count`; do not include reuse counts or timestamps. Catch `StructuralLayoutInvalidError` before other `NemuError`s; write one compact stderr diagnostic JSON record with `error_code: "invalid_data"`, fixed message and ordered `failed_pages` (page number, findings and omitted count per page). This record is separate from the single allowlisted `structural_nemu_failed` log (`command="structural-nemu"`, `error_code` only). For other `NemuError`s use the conventional fixed `nemu: <code>: <message>` line and the same structural log event; do not call `_workflow_failure`, which hardcodes workflow labels and follow-ups. All errors leave stdout empty: return 2 for argparse, `invalid_data`, `not_found` or `direction_not_ready`; return 1 for `storage_error` and other operational `NemuError`s. Do not add settings dependencies or alter old workflow routes/checkpoints/receipts. Do not call `open_workflow_service`, graph, LLM, render backend, image libraries, Qt or Krita in this path.
2. Use Task 1's shared fixture helper to publish both checked-in source variants through the real SQLite effects and revision verifiers: `chapter-story-plan-sfx.md` for Japanese dialogue, narration and SFX, and `chapter-story-plan.md` for the multi-page redirect sample. Assert two or more pages in the latter. Generate the parent and redirect before installing fail-on-use spies. Then remove copied authoring files, set spies for workflow service, provider and renderer factories and run the CLI with inherited provider/renderer configuration cleaned and sockets disabled. Cover both no-approval and mixed-approval projects.
3. In `tests/test_structural_nemu_cli.py`, run the following sample acceptance matrix on real exports: exact same command twice (same stdout and output bytes, no layout/SVG generation for verified hits); different preset (different fingerprints with same source UUIDs); a one-page direction redirect affecting only one projected field (one new layout/render, unchanged sibling refs/geometry/bytes); diagnostic/overfull page (no new manifest or output object); receipt or seed tamper (fixed error before writes). Parse SVG page order and panel/text order against the verified direction/ledger. Verify stored revision/artist editor-map bytes and all workflow routes/receipts remain unaffected by the new CLI. Include a clean `python -m nemu_graph` help smoke check.
4. Run the mandatory `/aif-docs` checkpoint for `v1-09-structural-nemu-layout`: document the command and how to locate/open the sample's SVGs from manifest SHA references, exact RTL/geometry/normalization, preset units, layout and manifest schemas, cache/fallback diagnostics, and stable UUID/bbox usage for future layered export and `.kra` mapping. Update README link and architecture/project-format sections to recognize the activated pure layout/composition modules and new owned export paths. Record that these products are separate from editable `.kra` and legacy workflow outputs.

### Required Interfaces and Contracts

- CLI option parsing, stdout/stderr separation and fixed exit status are the public offline entry point. Implementation and verification use this normal path rather than calling only a pure test helper. The sample is the checked-in source + deterministic fixture/goldens + a tested multi-page export, with small fixtures suitable for review.
- Follow-up implementation reads and updates [v1-09-structural-nemu-layout](index.md) on existing `main`; verify this exact bundle before local commits.

### Requirement Evidence

Original Request requirements 4–8 and acceptance; v1-02/v1-05/v1-08 release bundles, `.ai-factory/RULES.md`, `pyproject.toml` socket denial; index cases A–G.

### Error Handling and Logging

- Expected CLI failures use safe code and fixed message; report recognized layout diagnostic fields without logging authored text, paths, payloads or stack traces. Success/fallback/cache events remain on stderr at their configured levels and never alter export bytes or stdout.

### Tests

Run `tests/test_structural_nemu_cli.py` through `cli.main` with real workspace, repositories and emitted files; use socket-disabled pytest for the complete fixture chain. Assert empty stdout and the exact status/error channel for unknown, unready, corrupt and overfull inputs; parse the structural diagnostic and log independently. On redirect require page 2's SVG digest to change (the shot note changes) and its siblings' page refs to remain equal. Run the full suite and the documented Ruff/mypy gates. Manually open the generated sample SVGs in a local viewer once to inspect right-first page flow and visible Japanese lettering; compare exact structure rather than font rasterization.

### Acceptance Criteria

The `v1-09-structural-nemu-layout` sample has multiple SVG pages, right-to-left panel flow with no overlap or missing text, stable repeat bytes, and successful export without GPU, Krita, ComfyUI, or provider after planning.

### Verification

```sh
python -m nemu_graph structural-nemu --help
python -m pytest -q tests/test_structural_nemu_cli.py
python -m pytest -q
python -m ruff check .
python -m ruff format --check .
python -m mypy src/nemu_graph
```

Expected: the subcommand is documented, the real fixture/sample acceptance matrix passes with sockets disabled, and full regression and static checks pass.

## Phase Risks and Mitigations

- Per-file publication alone cannot represent complete chapters: verify references and write the immutable manifest last.
- Unchanged distribution versus changed narrative provenance: reuse via projected page fingerprints, but pin and verify each new chapter's full source identity.

## Phase Completion Checklist

- Tasks 5–6 satisfy acceptance; acceptance SVGs, docs checkpoint and offline gates are complete.
- Update only [v1-09-structural-nemu-layout](index.md)'s verified task checkboxes.
