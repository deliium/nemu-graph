# Phase 3: Repair the shipped editor path and validate native editing

Plan: [index.md](index.md)  
Tasks: 5–6  
Depends on: Tasks 1 and 4

## Objective

Align the V1 wire spec with the published API and prove artist-edit preservation through the installed plugin on the real supported Krita build.

## Current-Code Evidence

| Path | Anchors |
|---|---|
| `src/nemu_graph/transport/local_api.py`, `local_api_reads.py` | `_layered_artifact` serves bytes via `_binary`; `openapi_document` incorrectly advertises JSON; reads whitelist ORA/SVG. |
| `plugins/krita/nemugraph/__init__.py`, `docker.py`, `controller.py` | Factory uses default constructor; `_save_working` is shadowed, `_open_page` rejects the default adapter, async reserve callback populates the jobs map, and concept actions read a separate field. |
| `plugins/krita/nemugraph/page_workflow.py`, `krita_host.py`, `working_map.py` | `import_page` accepts panel bindings; native host owns documents/annotations; `sync_page` currently annotates pending state then calls reserve/execute without a durable save boundary. |
| `docs/krita-smoke.md`, `plugins/krita/tests/host_probe.py`, `tests/test_page_export_cli.py` | Historical Xvfb scope, native host probe and real seven-group page-3 ORA fixture. |

## Files to Change

| Path | Action |
|---|---|
| `src/nemu_graph/transport/local_api.py`, `docs/openapi/krita-local-v1.json`, `tests/test_local_api_contract.py` | Correct and prove runtime/spec media parity. |
| `plugins/krita/nemugraph/docker.py`, `controller.py`, `page_workflow.py`, `krita_host.py` | Fix observed default construction, bindings, callback order and explicit save/recovery. |
| `tests/test_krita_plugin_contract.py`, `tests/test_krita_api_end_to_end.py`, `tests/test_krita_page_actions.py`, `tests/test_krita_workspace_binding.py` | Exercise default Docker wiring, delayed callbacks and integrity/recovery in existing test seams. |
| `tests/krita_release_server.py` | New local-only operator helper, reusing `LocalApiApp`, `LocalApiServer` and `support.FakeRenderJobBackend` for the optional native-host fixture-render run. No product entry point. |
| `docs/krita-smoke.md`, `docs/krita-install.md`, `docs/v1-release-evidence.md` | Record scope and real-host evidence; sync claims through Task 9's docs checkpoint. |

## Task 5: Repair shipped Docker and API contracts

### Intent and requirement evidence

The V2 preflight identified shipping-path defects and the audit's route-inventory/equality check could not detect a shared OpenAPI defect. Preserve V1 wire behavior, explicit artist actions and separate host ownership.

### Implementation steps and contracts

1. Change `openapi_document`'s `layeredArtifact` GET success to list `image/openraster` and `image/svg+xml` with binary schemas and the existing `X-Content-SHA256` response header; use the existing `binary_response` conventions. Leave the collection JSON and all routes, auth, envelopes and content bytes unchanged. Regenerate sorted `docs/openapi/krita-local-v1.json` using `openapi_document` and the serialization used by `test_openapi_is_reproducible_and_checked_in`. Add a route-level binary fixture for each media type and assert body, type, length where served and digest against the generated contract.
2. In `NemuGraphDocker`, name the Save As widget separately from its `_save_working` slot, including action state and signal wiring. Let registered `_open_page` use `_adapter()` without requiring an injected host. Pass verified `/panels` identities (`structural_panel_id` → creative `panel_id`) for the current project/page into `PageWorkflow.import_page`. Reject missing/ambiguous mappings for panel-bound layers before native open. Guard downloads by connection epoch and captured page/export selection. Make `_open_working` usable with no prior in-memory document: explicitly select an existing workspace-owned `.kra`, or bind the active already-open document after checking its path and decoded annotation against the connected project and page. Reject foreign paths/maps and leave the current artist document untouched.
3. In `NemuController` provide a shared reservation-to-execution path for page sync, rerender, export, snapshot registration and concept decision. Execute only in the successful matching reserve callback for the same project/connection epoch. Deduplicate an in-flight command ID, preserve body and ID, poll reserved/running jobs through the existing controller path, and use status/receipt for completed or reconnect/lost-response cases rather than issuing a new command ID. A known reservation failure or stale epoch must not trigger execute. Tests must deliver delayed callbacks and disconnect before completion; inline transports alone hide this bug.
4. Make the negotiated controller concept round authoritative for candidate actions. Clear it when selection/context changes and guard delayed replies so an older round cannot enable or submit approval for the current selection. Retain explicit confirmation and exact candidate, interrupt and revision bindings.
5. Keep `plan_sync`'s existing dirty-file block: instruct the artist to save explicitly before retrying, and verify invalid/stale bindings and removed protected nodes before any mutation. On explicit Sync for a clean bound `.kra`, persist the pending command ID before reserve while keeping the last committed `artist_save_id` unchanged. The pending ID is the new save ID; `plan_sync` derives its request from the saved map and verified native layer structure. Publish that pending map to Docker state before a callback can return. If native save fails, send nothing and report the failure without overwriting the artist document.
6. On fresh host attach/reconnect, replace `load_job`'s optimistic `reserved` placeholder with distinct lookup outcomes. Missing: offer an explicit retry of the original ID/body only after saved-map, unmodified-document, layer and head checks. Reserved: execute only the same reconstructed request after revalidation. Running: poll; if interrupted and operator explicitly retries, send only the same validated body/ID so the existing receipt digest guards recovery. A network error is not a missing job. Succeeded: check the receipt identity/result and update the in-memory map; persist cleared pending state and committed IDs on the next explicit save, never as a side effect of status polling or by saving unrelated edits. Failed/conflict: show the terminal result and require deliberate resolution before clearing the pending intent; do not blindly regenerate. Existing annotations that cannot reconstruct the original identity, or changed documents that cannot be revalidated, stay status-only. Core never reads `.kra` bytes.

### Errors and logging

Use existing fixed host/command codes and state visibility for bad bindings, `not_reserved`, stale revisions, save failures and disconnect. Debug logs use only allowlisted event/stage/code/ID fields; exclude tokens, user paths, source, pixel contents and raw exceptions.

### Tests, verification and acceptance

- Run `python -m pytest -q tests/test_local_api_contract.py tests/test_krita_plugin_contract.py tests/test_krita_api_end_to_end.py tests/test_krita_page_actions.py tests/test_krita_workspace_binding.py`. Verify registered constructor wiring, exact panel IDs, delayed/stale callbacks, save failure with zero requests, fresh-controller reopen, and missing/reserved/running/succeeded/conflict recovery. Assert both the map in memory and the annotation after explicit save/reopen, no duplicate mutation, and unchanged artist/draft sentinels. These are offline regressions only.
- Spec and runtime agree on the two binary representations and digest; read-only serving remains the default. The shipped path can construct/import, attach and explicitly decide with delayed callbacks. No wire version, migration or new command type.

## Task 6: Prepare real Krita 6.0.5 acceptance

### Intent and requirement evidence

Close audit P1-2 with fresh native evidence on the current target. Historical `5.2.13 (git 6d3651a)` Xvfb results are scoped to that older run. The target is Krita 6.0.5 (Qt 6/PyQt6) as of 2026-12-04. Actual manual or native UUID selection must be shown on the target.

### Implementation steps and contracts

1. Prepare the workspace by running the Task 4 journey test with `--basetemp` pointed at a new disposable operator directory; retain its `tmp_path/project` and `scripts/bindings.json`. Have the test pass `--presets scripts/presets.json` to `editor prepare`, with validated `render_preset` (`baseline-v1`, fixture model, explicit dimensions/seed) and `export_preset` referencing `scripts/page-export.json`; without them `_panel_render` and `_page_export` reject requests. Prepare a separate concept fixture with a `concept_preset` using the existing concept helpers from `tests/test_mvp_cli.py` and `tests/test_krita_concept_actions.py`. Add `tests/krita_release_server.py` only for the fixture-render leg: accept disposable root/bindings/reviewer ID, open `LocalApiApp`/`LocalApiServer` with `support.FakeRenderJobBackend`, provide ephemeral connection info separately from logs, and summarize submit counts without media or tokens. Use installed `nemu serve` for the normal host auth/capability and editor setup checks.
2. Task 10 runs this procedure on the final code/docs candidate from Task 9. Record OS/build/version, package hash and full source SHA. Run `python plugins/krita/package_plugin.py --output /tmp/opencode/nemugraph-krita-v1.zip` from its archived source. Install only that extracted plugin in a disposable Krita 6.0.5 Linux x86-64 profile; enable it via Plugin Manager, restart, and open the shipped docker. Run `plugins/krita/tests/host_probe.py` through Scripter and record embedded Python, Qt/PyQt, annotation/UUID/save/reopen and native BGRA readback results.
3. In the disposable workspace, use installed `nemu serve --project-root … --commands --reviewer-id … --bindings-file …`. Verify a bad/valid token and read-only capabilities separately; do not capture the token. Through the docker open the representative verified page-3 ORA, verify seven groups and exact tag/UUID and panel mapping, then Save As a new `.kra` under `krita/`. Reopen it, rename a node and select/confirm by UUID; document actual interactive behavior or exercise the explicit Layers-docker fallback.
4. Paint a known sentinel, record the layer UUID and region digest, verify Sync blocks while dirty, then explicitly save and sync. Close the host, launch a fresh Krita process, reconnect and reopen the saved `.kra` through `_open_working`; verify the artist head, mapping, sentinel and previous layers. On disposable copies verify stale/deleted-layer guards and late-response recovery, then explicitly save and reopen to confirm the cleared pending annotation. Record fixture-backed Core behavior separately from real LibKis results. The 2026-12-04 run used `kritarunner` with PyQt6 and the exact page-3 ORA; record HTTP rerender/concept/export and interactive GUI as separate rows.
5. Regenerate one panel and attach one new hidden generated-draft node through the docker. The fixture renderer is acceptable **for this native host step only** and must be recorded in its row; Task 7 separately prepares a real ComfyUI check. Repeat attach/refresh (no duplicate), reopen `.kra`, compare artist pixel and prior draft digests/UUIDs, and verify ORA/PNG/PDF output. In a fixture concept round exercise editable sheet, explicit PNG snapshot/registration, one deliberate approval or rejection, and reimport as a new layer without changing the painted source; never equate snapshot with approval.

### Errors and logging

Record per-action PASS/FAIL/NOT TESTED with fixture, versions and sanitized digest evidence. Missing target/display/operator permission means NOT TESTED; a run with any failed required native action cannot become PASS via a fake run or an older build.

### Tests, verification and acceptance

- Verify the operator helper in a disposable workspace with isolated loopback; verify same-ID replay still reports a single fake submit. The procedural acceptance is a usable target-host checklist and fixture setup, ready after Task 5.
- For Task 10, require the native checklist, package SHA-256, renderer label and before/after sentinel digests to demonstrate real save, reopen, sync, rerender and additive attachment on the exact candidate.

## Phase Risks and Mitigations

Real Qt callbacks and native persistence are unavailable in fake-host tests. Keep delayed-callback regressions, historical host notes and current interactive operator evidence as separate rows.

## Phase Completion Checklist

API parity and shipped Docker fixes are verified offline, and the current supported-host walkthrough is executable. Record native results in Task 10.
