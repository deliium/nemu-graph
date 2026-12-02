# Phase 3: Page-scoped publication and editor acceptance

Plan: [v1-11-layered-page-composition-export](index.md)
Tasks: 5–6
Depends on: Phases 1–2, Tasks 1–4.

## Objective

Expose offline export through `nemu`, publish an immutable package, and verify that the same fixture opens in Krita, matches its PNG/PDF previews, and can be re-exported one page at a time.

## Current-Code Evidence

| Path | Symbols | Why it matters |
|---|---|---|
| `src/nemu_graph/repositories/workspace.py` | `owned_path`, `encode_json`, `publish_exclusive` | Shared canonical path, byte encoding, and immutable publication primitives. |
| `src/nemu_graph/repositories/structural_exports.py` | `StructuralExportRepository._publish`, `.publish_manifest` | Existing pattern: verify members, publish manifest last, compare collision bytes. |
| `src/nemu_graph/cli.py`; `src/nemu_graph/transport/workflow_runtime.py` | `_build_parser`, `_structural_nemu`, `main`, `export_structural_nemu` | Thin CLI and sanctioned transport facade; use separate I/O adapters. |
| `tests/support.py`, `tests/test_structural_nemu_cli.py`, `tests/test_render_cli.py` | `publish_structural_direction_fixture`, `FakeRenderJobBackend`, `main(argv)` test pattern | Real publications and CLI checks without network. |
| `docs/krita-contract.md` — Editor mapping sidecar and First-client handshake | Future explicit import and ownership contract | Required migration boundary; no API or editor automation lands in Core. |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/repositories/page_exports.py` | Create | Confined page-member and request-manifest publication/verified reads. |
| `src/nemu_graph/domain/page_composition.py` | Modify | Typed manifest, result and fixed diagnostic values. |
| `src/nemu_graph/transport/page_export_runtime.py` | Modify | Drive selected pages through inputs, encoding and publication. |
| `src/nemu_graph/transport/workflow_runtime.py`; `src/nemu_graph/cli.py` | Modify | Re-export public entry point/DTO from the approved facade; add parser and safe dispatch. |
| `src/nemu_graph/errors.py` | Modify | Add a typed export failure carrying only bounded public findings. |
| `tests/test_page_export_store.py`, `tests/test_page_export_cli.py` | Create | Verify idempotence, corrupt inputs, page isolation, and real CLI artifacts. |
| `README.md`; `docs/page-export.md`; `docs/krita-contract.md`; `docs/architecture.md` | Modify/create during docs checkpoint | Command, format, compatibility and future migration contract. |

## Task 5: Publish immutable per-page packages

### Intent
Make exports visible only when all requested page members are verified and allow safe retries without replacing sibling pages, prior exports or artist files.

### Implementation Steps
1. Define `PageExportManifestV1` and `PageExportMemberV1` in `domain/page_composition.py`. The manifest stores schema/recipe/toolchain versions, exact project, chapter, base/visual revision and structural manifest IDs, and selected page records in manifest order. Each page record carries page ID/number, layout digest, RTL sequence, font digest/index if used, per-panel approved pins and selected draft/manifest/media IDs, artist snapshot UUID/digest/owner and ordered selection (no source paths), plus member kinds, SHA-256, byte count and fixed media types. JSON members are canonical UTF-8 and use the repository codec's sorted keys and trailing LF; compute `export_id` as SHA-256 of canonical manifest bytes. Bind map and text JSON to the same page, revision and layout; map also binds the exact ORA digest.
2. Implement `PageExportRepository.publish_member`, `.publish_manifest` and `.read_verified` with `owned_path` and `publish_exclusive`. Use `pages/layered/page-composition/<page-uuid>/<sha>.ora`, `pages/exported/page-composition/<page-uuid>/<sha>.{png,pdf}` and `<sha>.layers.json` / `<sha>.text.json` under the latter page directory. Store commits at `pages/exported/page-composition/manifests/<export-id>.json`. Resolve paths solely from typed page ID, member kind and digest; never accept arbitrary output paths. Manifest lookups verify the key/canonical bytes, page/member coverage, size/hash and typed JSON identity before exposure. Treat corrupt existing members as `storage_error`; never repair by replacing bytes.
3. Drive export in `page_export_runtime.export_pages`: parse the request once and validate page IDs against the manifest, then resolve optional inputs, compose, encode, and publish immutable members for one selected page at a time. Release that page's media bytes and images before the next page; keep only shared font bytes and output metadata between pages. A single-page request does not look up sibling drafts or open sibling overlay inputs even if listed in the same request. Publish the manifest only after verification of all requested members. Failure may leave unreferenced complete members, but returns no success or partial manifest; no garbage collection or sibling cleanup. Equal concurrent writes converge by verifying the losing collision's bytes. No mutable pointer, mtime/version-based regeneration, extra scheduler, workflow database writes, or creative revision transaction. Re-export with changed inputs yields new members and a new manifest while retaining old exact addresses.
4. Declare the migration boundary: v1-11 is a derived export. v1-02 `PageArtifact.input_renders` requires catalog render versions, and editor bindings require creative IDs and generated-only ORA associations; direction IDs and live render draft UUIDs are not substitutes. Document the later explicit verified mapping/adoption needed before serving an ORA through the revision-manifest API. Use the export UUIDs for future logical tags and keep artist overlays as snapshots, absent from generated-only bindings. Do not attempt creative ID mapping or mutate `editor-map.json` in this milestone.

### Required Interfaces and Contracts
- `export_pages(root, *, structural_manifest_id, inputs_path, page_number=None) -> PageExportResultV1`; selected page produces a one-row manifest, otherwise export all pages with one PNG, PDF, ORA and two JSON members per page.
- A single-page request never creates, replaces, deletes, or refreshes any sibling's output, optional assets, or existing aggregate manifest. The new one-page manifest does not supersede a multi-page manifest.

### Requirement Evidence
Index cases C–G; `docs/structural-nemu.md` — Outputs and reuse; `docs/project-format.md` — Publication and reads; v1-02 editor mapping and future Krita API contract.

### Error Handling and Logging
Bounded `PageExportError` carries only stable code/fixed message, ordered findings and omitted count. Output corruption and publishing errors are `storage_error`. DEBUG `page_export_member_reused` and INFO `page_export_published` allow only existing field names (`command`, `entity_id`, `artifact_id`, `disposition`); terminal failure logging is owned by the CLI in Task 6. Never log member/reference paths, raw exceptions or content.

### Tests
In `tests/test_page_export_store.py` assert publish-last, identical retries, concurrent same-byte publication, tampered or missing members, symlinked output scope, and a failure injected before manifest write. In a multi-page run, change one overlay and invalidate a different page's overlay file and draft selector while keeping the request structurally valid. Re-export only the changed page; assert fail-on-use spies for sibling optional reads, sibling byte hashes, names and mtimes, old manifests, `.kra` sentinel bytes, and creative/workflow state unchanged. The same invalid optional inputs must fail an all-page run. A corrupt sibling *composition output* cannot block a single selected page export; upstream published chapter validation still applies.

### Acceptance Criteria
`v1-11-layered-page-composition-export` retries deterministically and publishes a complete, addressable package without touching any other page's existing outputs or editor state.

### Verification
`python -m pytest -q tests/test_page_export_store.py tests/test_structural_export_store.py tests/test_project_fixture.py` — immutable publication and isolation checks pass.

## Task 6: Expose the command and verify editor import

### Intent
Prove the normal entry point produces equivalent previews and a usable Krita import, and document the later `.kra` workflow.

### Implementation Steps
1. Add `nemu page-export --project-root PATH --structural-manifest-id SHA256 --inputs scripts/PATH.json [--page N] [--log-level DEBUG|INFO|WARNING|ERROR]`. Re-export `export_pages` and CLI-facing DTOs via `transport.workflow_runtime`; load optional codecs only at execution. Configure stderr logging from the parsed level before invoking transport (default `WARNING`). The CLI owns the single terminal `page_export_failed` event and prints one separate JSON diagnostic with bounded findings; transport logs progress and success only. Return canonical JSON `{export_id,manifest_path,page_count}` on stdout. Exit `2` for usage/validation, missing selectors and missing export codecs, `1` for storage/operational failures, `0` on success. Preserve current commands.
2. In `tests/test_page_export_cli.py`, call normal CLI using `publish_structural_direction_fixture(..., "chapter-story-plan-sfx.md")`, compact preset, and the fixed test font. Wire the fake-backend published draft and distinct alpha overlay onto page 3, which contains SFX and right-anchored dialogue; assert all seven role groups there. Assert the caption and its source slices on page 2, and that text-free page 1 exports with no font. In the same fixture compare unchanged members between all-page and selected-page exports and exercise malformed-layer diagnostics and sibling isolation. Use a codec-blocking subprocess for base install/import/help and fixed missing-extra behavior; pure/input/CLI availability checks must run in `.[dev]`. Skip only codec-dependent tests when the extra is absent, and require them to run without codec skips in `.[dev,page-export]`.
3. Run the acceptance fixture at a fresh `--basetemp` below `/tmp/opencode`; have the named test write a temporary receipt identifying the workspace and page 3's member paths resolved from the manifest. Open that exact ORA in an interactive Krita 5.2+ session. Record the exact version and platform, successful open, top-to-bottom group names and expected panel/text name suffixes, hidden guides, overlay toggled independently and restored, and no shifted/cropped art. Compare the visible document to the PNG. For the asymmetric PDF fixture, use `pdfimages -png <preview.pdf> <temp-prefix>` for exact extracted RGB equality and `pdftoppm -r 72 -png -singlefile <preview.pdf> <temp-prefix>` to check displayed orientation and extent. Inspect lettering as paint layers. The local scratch headless export timed out; use interactive inspection or report the editor gate as outstanding. No production invocation spawns Krita or Poppler.
4. During `/aif-docs`, document input schema, layout and fit/owner rules, deterministic recipe/toolchain scope, output paths, diagnostics, and verification commands. Specify later Krita plugin migration: explicit artist import after ORA/map digest checks, resolve exact structural-to-creative IDs before any v1-02 registration, verify imported tree against the map, issue host-side opaque tags only for verified counterparts (never guess from layer names after user rename), and save a new artist-selected `.kra` inside Krita. Store an artist-issued working revision and separate working tags through a future authorized transition; generated refresh may offer replacement for only explicitly selected generated tags and must preserve artist groups and descendants, manual lettering and author overlays. Keep ORA and its mapping as immutable historical references. Decline unmatched/ambiguous IDs and require explicit choice on conflict. No backend `.kra` read/write and no native editable lettering claim until independently verified.

### Required Interfaces and Contracts
- Core uses verified local publications and read-only upstream stores. No provider, ComfyUI, Qt/Krita SDK, printer stack or network dependency.
- A successful ORA open with the expected tree is required evidence, not inferred from the XML parser. If no compatible editor can be exercised, keep this criterion outstanding and report the exact blocker.

### Requirement Evidence
All index cases; original acceptance; `docs/krita-contract.md` — Client target, Editor mapping and First-client handshake.

### Error Handling and Logging
Transport emits DEBUG `page_export_input_verified`/`page_export_composed` and INFO `page_export_published`. The CLI emits WARN `page_export_failed` for exit `2` or ERROR for exit `1`, subject to the chosen threshold, plus its separate diagnostic. Assert observed DEBUG/INFO/default behavior and one failure event at DEBUG with one diagnostic and empty stdout. No raw document, file path, overlay label, prompt, glyph string or exception text in logs.

### Tests
Run a normal CLI end-to-end case with the real fixture and fake published draft, install/help checks without the optional export codecs, and regressions for all visible outputs and status codes. Run the manual Krita and Poppler checks on that test fixture and record the exact result at verification.

### Acceptance Criteria
`v1-11-layered-page-composition-export` opens the fixture ORA in a recorded Krita build with the expected groups, layer order and separation. PNG/PDF agree; repeated exports are byte-identical on the same build; malformed layers are reported and a single-page re-export leaves sibling outputs unchanged.

### Verification
- `python -m pip install -e '.[dev,page-export]'`
- `python -m pytest -q tests/test_page_export_cli.py::test_krita_acceptance_package --basetemp=/tmp/opencode/<fresh-page-export-dir>` — target fixture exports successfully; locate members using its export manifest and run the manual Krita and Poppler checks above.
- `python -m pytest -q -rs` — full offline suite passes in `.[dev,page-export]`, with no export-codec skips; also verify base install smoke and documented codec skips in a clean `.[dev]` environment. No opt-in live ComfyUI prerequisite.
- `python -m ruff check src tests`; `python -m ruff format --check src tests`; `python -m mypy`; `git diff --check` — static checks pass.

## Phase Risks and Mitigations

- Expected ORA groups can be lost on import even when format tests pass. Require a real Krita open and recorded inspection.
- An editor move or rename can invalidate a name-only lookup. Pin the exact ORA and map before import, then use host-issued working tags; fail closed on ambiguity.
- Repeatability failures can be hidden by cache hits. Prove equal bytes from independent exports as well as identical-input retries.

## Phase Completion Checklist

- Tasks 5–6, all offline/static gates, the real editor/PDF checks and the mandatory docs checkpoint pass.
- Update Tasks 5–6 only in [v1-11-layered-page-composition-export](index.md) after verification.
