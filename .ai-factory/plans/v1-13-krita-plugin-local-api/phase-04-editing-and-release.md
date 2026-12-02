# v1-13-krita-plugin-local-api — Phase 4: Artist actions and release verification

Plan: [v1-13-krita-plugin-local-api](index.md)  
Tasks: 10–12  
Depends on: Phase 3 Tasks 7–9 and Phase 2 Tasks 4–6.

## Objective

An artist can explicitly sync or augment a working file, compare and approve concept refs, and run a real Krita smoke against a separate Core process.

## Current-Code and Upstream Evidence

| Path | Symbols / evidence | Use |
|---|---|---|
| `src/nemu_graph/domain/page_composition.py`, `src/nemu_graph/composition/page_raster.py` | `PageExportDraftV1`, `PageLayerMapRowV1`, `generated_drafts` raster leaves | A placed raster source is already composed and identifies the selected draft and panel. |
| `docs/page-export.md` | Layer tree, Recorded acceptance | Generated drafts below lettering/author overlays; existing exported ORA is a real fixture path. |
| `src/nemu_graph/services/concept_media.py`, `tests/fixtures/visual_bible/v1/board.example.json` | `snapshot_artist_media`, board exchange example | Explicit PNG references; no approval through file editing. |
| [Krita 5.2.13 `Node.cpp`](https://github.com/KDE/krita/blob/v5.2.13/libs/libkis/Node.cpp#L595), [SIP](https://github.com/KDE/krita/blob/v5.2.13/plugins/extensions/pykrita/sip/krita/Node.sip), [Qt image format](https://doc.qt.io/qt-5/qimage.html#Format-enum) | LibKis byte order for RGBA/U8 is BGRA; SIP returns no write success value; check readback. |

## Files to Change

| Path | Action | Responsibility |
|---|---|---|
| `plugins/krita/nemugraph/page_actions.py`, `plugins/krita/nemugraph/concept_actions.py` | Create | Sync and additive draft, concept comparison/import/snapshot. |
| `plugins/krita/nemugraph/docker.py`, `plugins/krita/nemugraph/controller.py`, `plugins/krita/nemugraph/krita_host.py` | Modify | Wire confirmed artist actions and explicit recovery; verified pixel import. |
| `tests/test_krita_page_actions.py`, `tests/test_krita_concept_actions.py`, `tests/test_krita_api_end_to_end.py` | Create | Behavioural and real-Core/fake-host contract coverage. |
| `plugins/krita/package_plugin.py`, `docs/krita-install.md`, `docs/krita-smoke.md` | Create | Reproducible plugin zip, install/compatibility, executable manual checklist. |
| `docs/krita-contract.md`, `docs/page-export.md`, `docs/project-format.md`, `README.md` | Modify | Publish the actual contract and ownership/install links via `/aif-docs`. |

## Task 10: Sync working pages and add new draft versions

### Intent
Preserve manual layers and prior generated drafts through editor saves, stale conflicts and rerenders.

### Implementation Steps
1. `plan_sync` inventories the selected managed document by native UUID and verifies file path, dimensions, ownership, parents, project/page and selected current head. Show unsaved (`Document.modified()` or path not established), renamed (same native UUID/type/parent, label changed), removed, moved, duplicate or stale states separately. Sync requires explicit Save and Sync confirmation; when dirty it may save only after that confirmation, otherwise leave all edits in memory. For existing registered files check the local identity and refuse a detected external replacement until reopened and reviewed. Never trigger save as a side effect of refresh/status/reconnect.
2. When bindings are valid, build and freeze the **complete** pending `PageSyncRequest` (IDs, exact scope/pins, previous save, proposed binding projection and canonical relative path) in the bounded annotation before Save/Save As; use the same local-save flow for first registration and later sync. Explicitly mark modified and send only after native save succeeds and context/path match. Do not send on failure or cancellation. After success, keep the immutable intent in the saved annotation; newer unsaved edits never recreate or replace it. On reconnect/reopen, query the stored ID: completed means display recorded receipt; reserved/running means show status and offer only supported explicit same-ID recovery; absent means offer explicit resubmission of the saved request if it is still valid, with no new save. Stale head means keep the disk file, compare latest scope/mapping, and require review plus a new confirmed save/command. Resolve or explicitly set aside a pending intent before creating a later one. Never hide a second save or attest newer in-memory edits.
3. Rename updates only local display labels. A removed generated tag can be detached after explicit artist review, with no layer operation; a removed/protected artist layer requires native undo/restore or reopen of the verified artist version and blocks sync until restored. Wrong type/parent and duplicate native IDs block both refresh and sync until review; no automatic remapping. Reconcile added manual layers only via explicit active-layer confirmation (creative panel, owner, scope); editing a generated layer never makes it replaceable.
4. `Refresh generated draft` lists compatible published variants. Artist selects one; run the single-page Core export with that draft, then fetch the verified ORA/layer map. Confirm the export manifest draft ID for the exact structural panel and find exactly one `kind=layer`, `role=generated_drafts`, same panel, and generated owner. Extract only that row's verified raster and x/y offsets. Recheck document epoch, dimensions, current head, binding and unsaved flag after download; a dirty/stale/ambiguous document gets a preview and an instruction to save/review before mutation. Never import the whole replacement ORA over `.kra`.
5. Add a **new**, hidden-by-default paint node under the verified generated draft group using `createNode("...", "paintlayer")` and `addChildNode`. If the original export had no draft group, explicitly create one above the verified Paper anchor and below higher role groups; if a previously mapped group is now missing, require review. Copy the verified, already positioned PNG into the new node; require RGBA/U8 sRGB-compatible fresh node, convert source to straight-alpha sRGB and pack BGRA row bytes with correct stride, then read back bounded `pixelData` at the exact offsets. Transparent color comparison may normalize RGB at alpha zero. On failure remove only the node/group created by this action, with no artist layer or previous versions touched. Use bounded operations on the UI thread after async download/validation. Do not replace visibility or pixels of any existing layer; artist can toggle the new draft. Store unique tag/native ID plus draft/export provenance and keep new layer locally dirty until explicit Sync. A repeated refresh of an already attached exact draft is a focus/no-op.

### Required Interfaces and Contracts
- UI differentiates `Regenerate` (dispatch), `Refresh generated draft` (explicit local append of a published variant), `Sync page` (explicit native save and Core metadata publication), and `Export` (immutable Core outputs; downloading a copy needs explicit destination and overwrite confirmation). None publishes artist pixels except the separate concept snapshot route.
- Each async handoff checks context again before touching a document. Existing foreground views may be switched while Core runs with no late side effect.

### Requirement Evidence
Original Request 4–7 and acceptance; `docs/page-export.md` Layer tree / Manual overlays; `docs/project-format.md` Editor map; index R4/R5/R6/R7/R10.

### Error Handling and Logging
Show fixed pending, save failed, stale or mapping repair states; no silent rebase or replacement. DEBUG safe selected draft/context IDs, INFO sync and append, WARN fixed conflict/error. Do not log file paths, annotation/write bodies or pixel bytes.

### Tests
`tests/test_krita_page_actions.py`: fake host over real fixture map, manually changed artist pixels and layer order unchanged, added draft hidden at intended location, duplicated attach is no-op, initial empty draft group, failed readback rollback, dirty/missing/renamed/removed/moved cases, stale before and after save, process death between successful local save and reserve, lost reply after Core commit, and reopen with newer edits or head; verify replay uses exact saved bytes and never auto-saves.

### Acceptance Criteria
`v1-13-krita-plugin-local-api` requests and attaches one panel's new draft without altering any earlier generation or manual art and safely handles unsaved, renamed, removed or conflicting documents.

### Verification
`python -m pytest tests/test_krita_page_actions.py tests/test_local_api_sync.py tests/test_local_api_jobs.py`; Task 12 repeats with a painted sentinel in Krita.

## Task 11: Compare concept candidates and exchange editable references

### Intent
Keep editable concept work in Krita and require explicit snapshot and decision actions.

### Implementation Steps
1. In `concept_actions.py` render side-by-side bounded thumbnails with exact labels, refs/versions and sheet kinds. Distinguish author constraints from advisory text. Supply active and historical rounds; enable Approve/Reject only for an exact active interrupt and a confirmed displayed candidate, and require confirmation again after reload on conflict. Do likewise for native panel/page/scene review without approving a render as a side effect.
2. `Open concept sheet` opens the exact verified reference as a new editable raster board (`openDocument` for verified PNG, `addView`), saves only on explicit artist Save As to a fresh `.kra` under `krita/concepts/`, and keeps board tags/asset versions in a separate versioned document annotation. `Re-import approved reference` selects an exact current approved Visual Bible asset and adds a new labeled reference paint layer (hidden by default) via the verified pixel adapter. Same ref is a no-op; incompatible dimensions/profile or dirty/conflicting board can open a new board and cannot alter the existing one. No editable vector-text requirement.
3. `Submit as candidate reference` prompts for the exact local board, PNG snapshot and prepared concept profile. Export via `Document.exportImage` using `InfoObject` with explicit PNG alpha/sRGB settings to a private temp path, validate type, digest, size and scope, upload the explicit snapshot, then use Task 6 to add it to a *fresh* concept run as requested. Confirm that the source `.kra`, approved ref and current active review are unchanged. New approval remains a subsequent explicit native decision. If upload succeeds but registration is lost, lookup/reuse exact snapshot and command IDs; do not resend on scope drift.

### Required Interfaces and Contracts
- Board annotation includes board/project UUID, exact concept entry/candidate references and per-sheet host/tag IDs and ownership; it is separate from working page registration. Only explicit PNG export sends pixels to Core.
- Use `ConceptBoardExchangeV1` for comparison and the approved Visual Bible read for approved reference reimport; a working-board annotation cannot authorize a decision.

### Requirement Evidence
Original Request 3–5, 7; `docs/krita-contract.md` Future concept-board exchange; index R8/R9.

### Error Handling and Logging
Fixed expired-review, incompatible sheet, unauthenticated or staged-only state. DEBUG safe IDs and request stages, INFO confirmed snapshot/decision outcome, WARN conflicts; never log labels, notes, paths or image bytes.

### Tests
`tests/test_krita_concept_actions.py`: compare two native fixture variants with active/historical exact versions, correct interrupt, stale decision reload, reimport after manual paint, duplicate sheet version, wrong size/digest, cancelled export, disconnected staging and explicit retry. Real smoke opens and paints a board, then confirms approved reimport leaves the painted layer intact.

### Acceptance Criteria
`v1-13-krita-plugin-local-api` opens editable concept sheets and reimports approved versions without overwriting art; human review and snapshot submission are separate explicit actions.

### Verification
`python -m pytest tests/test_krita_concept_actions.py tests/test_local_api_decisions.py tests/test_concept_acceptance.py`.

## Task 12: Package and verify on the selected Krita build

### Intent
Ship a traceable, installable plugin and prove the two-process path, real host APIs and artist invariants.

### Implementation Steps
1. Produce a deterministic zip from `plugins/krita/package_plugin.py` containing only the `.desktop` sibling and `nemugraph/` module, with no Core wheel or bundled environment. Document manual install into Krita's Resources → `pykrita/`, enable in Settings → Configure Krita → Python Plugin Manager, restart, and open Settings → Dockers → NemuGraph. Include uninstall, separate Core installation (`.[page-export,comfyui]` as applicable), token entry/rotation, sample operator bindings/presets, safe workspace layout, read-only mode, blocked mapping and recovery steps.
2. Publish a target matrix in `docs/krita-install.md`: **Linux x86-64 KDE Krita 5.2.13 AppImage** is required acceptance, Qt 5/PyQt5, Python 3.9+ source compatibility; record the exact in-process `Krita.instance().version()`, `sys.version`, Qt and PyQt versions and packaging build from the actual smoke before calling it supported. Windows x64/macOS (same 5.2.13 family with a discoverable bundled Python/PyQt5) are unverified and not supported for this delivery; document equivalent Resources install paths and future smoke gate. Krita 6.0.5 Linux is prior ORA-only evidence, with Qt 6 host compatibility out of scope. No pip installation into any Krita runtime.
3. Build `tests/test_krita_api_end_to_end.py`: run the actual router, Pydantic contract, persistence and export against the actual `chapter-story-plan-sfx.md` fixture setup and a fake render backend via the plugin client interface; create an explicit verified creative/structural binding fixture with nonidentical IDs. Test real client contract in-process with sockets disabled and a fake LibKis facade, assert golden mappings and exact request count. Add a documented smoke-only runner entry in the test module (not production CLI) that starts the real Core HTTP adapter with the same fixture and delayed fake backend, under explicit local invocation; it may open loopback only for this manual exercise. Also document opt-in real ComfyUI smoke using the existing test and command-mode preset where installed.
4. Extend Task 8's `docs/krita-smoke.md` probe into a reviewer-run checklist: record exact app build/runtime and platform; package/install/enable; negotiate with bad then good token. Via the manual fixture server verify on real loopback that an authenticated download returns the declared media type, length and digest, connection close/timeout leaves a classified client error, and a second connection gets status while execute is still outstanding. Check ordinary HTTP rejection for unsupported framing and ensure startup token output is separate from captured request logs. Open the real seven-group page-3 ORA (check hidden guides, retained groups/positions, native paintability); create `.kra`, paint sentinel, save/sync, reload the new head, close/reopen, rename and select by UUID, verifying `activeNode()` or the explicit Layers fallback. Exercise multiple valid layers on one panel, dirty state, missing generated and protected tags, same name but wrong UUID, and switching windows during download. Request one delayed panel rerender from the post-sync head, verify UI responsiveness/progress/one backend call, intentionally disconnect and reconnect, attach the selected variant with a new native UUID, reveal it manually, and compare artist pixels and prior layers. Induce stale head and lost save acknowledgement, check lone receipt and `.kra` recoverability. Open/edit concept sheet, verify approved-ref reimport/negative stale decision, and export ORA/PNG/PDF. Fail sign-off if KRA annotation/UUID round-trip or pixel layout fails; fix the adapter or revisit the target explicitly.
5. Route documentation through `/aif-docs`; generated OpenAPI contract explains negotiated commands, preserves previous baseline semantics and corrects the member shorthand: actual `.json` paths are resolved by manifest `kind`, never inferred by name. Clearly state supported matrix, raster lettering limitation, and concrete acceptance record. Run repository lint/type/test gates and record results in docs acceptance.

### Required Interfaces and Contracts
- `python plugins/krita/package_plugin.py --output <zip>` is a Core/dev packaging tool only. Output is installer-ready; no auto-install into user Resources folder.
- Acceptance requires a real, separately running Core HTTP process and actual Krita document operations. Fake backend is allowed for repeatable GUI acceptance; the real render path uses `RenderCommandService` and must also have native backend adapter coverage. Record whether optional live ComfyUI smoke ran.

### Requirement Evidence
Original Request 3–9 and end-to-end acceptance; `docs/krita-contract.md`, `docs/page-export.md` Recorded acceptance; index R1–R10.

### Error Handling and Logging
Packaging errors identify only invalid archive structure; manual notes use fixed error codes and safe IDs, without copying tokens, artwork or project-local filenames. Capture release smoke limitations explicitly.

### Tests
`tests/test_krita_api_end_to_end.py`: one fixture rendering call, verified ORA, exact IDs, save/sync receipt, author preservation, reconnect, stale review and boundary isolation. Add package-content and Python 3.9 syntax checks to the same suite.

### Acceptance Criteria
`v1-13-krita-plugin-local-api` passes a recorded real Linux Krita install/open/save/select/rerender/refresh/conflict/disconnect smoke and the offline suite; other matrix rows make no unsupported compatibility claims.

### Verification
- `python -m pytest` (default sockets disabled); `python -m ruff check .`; `python -m ruff format --check .`; `python -m mypy src/nemu_graph`.
- `python plugins/krita/package_plugin.py --output /tmp/opencode/nemugraph-krita.zip`; inspect the archive and complete `docs/krita-smoke.md` on the target build.

## Phase Risks and Mitigations

- **Core and Krita cannot commit atomically:** distinguish saved file, pending registration, and committed metadata; retry only exact saved intent.
- **Plugin runtime differs from distro Krita:** claim only the pinned package after the recorded real smoke; no private APIs.

## Phase Completion Checklist

- Tasks 10–12 pass; record matrix and normal verification/docs checkpoint; update progress only in `index.md`.
