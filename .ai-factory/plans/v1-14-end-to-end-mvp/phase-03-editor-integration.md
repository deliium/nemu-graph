# Phase 3: Editor integration — v1-14-end-to-end-mvp

Plan: [v1-14-end-to-end-mvp](index.md)  
Tasks: 7–9  
Depends on: Phase 2 / Tasks 4, 6; concept workflow in Task 3

## Objective

A separately running Core serves a verified, editable chapter and Visual Bible to the shipping Krita docker. All changes are explicit; a crash or stale request cannot overwrite artist work or approve a different candidate.

## Current-Code Evidence

| Path | Symbols / observed drift |
|---|---|
| `src/nemu_graph/repositories/editor_bindings.py` | `_index`, `_verify_page`, `_verify_export` require explicit complete pairings and structural ancestry. Direction does not populate creative pages. |
| `src/nemu_graph/transport/local_api.py`, `local_api_models.py` (same directory) | `LocalApiApp`, `LocalApiServer`, `openapi_document`, `CommandV1`, `JobPhaseV1`; route/spec coverage differs and request data is shared across handler threads. |
| `src/nemu_graph/transport/local_api_commands.py`, `src/nemu_graph/repositories/editor_sync.py` | Native approval and metadata-only sync exist; audit live-head checks, actor identity, dispatch replay and final receipt windows. |
| `plugins/krita/nemugraph/docker.py`, `controller.py`, `page_workflow.py`, `concept_workflow.py` (same directory) | Existing helpers; incomplete production selection/import/export/snapshot and asynchronous recovery wiring. |

## Files to Change

| Path | Action |
|---|---|
| `src/nemu_graph/cli.py`, `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/transport/mvp_editor.py`, `src/nemu_graph/repositories/editor_bindings.py` | Add `editor prepare`, verified projection and exclusive bindings publication; wire server lifecycle through existing transport boundary. |
| `src/nemu_graph/transport/local_api.py`, `local_api_models.py`, `local_api_reads.py`, `local_api_commands.py`; `src/nemu_graph/repositories/local_api_requests.py`; `docs/openapi/krita-local-v1.json` | Request-local state, lifecycle, schema parity, native replay reconciliation, exact DTOs and durable snapshot input. |
| `plugins/krita/nemugraph/{docker,controller,client,krita_host,page_workflow,concept_workflow,concept_actions,working_map}.py` | Complete host actions using existing controller, annotation and import helpers. |
| `tests/test_mvp_editor.py`, `tests/test_local_api_contract.py`, `tests/test_local_api_jobs.py`, `tests/test_local_api_decisions.py`, `tests/test_krita_api_end_to_end.py` | Projection, two-mode HTTP contract, replay, and shipped docker action coverage. |

## Task 7: Publish exact editor bindings

### Intent
Bridge a newly planned chapter into the existing v1-13 binding contract without matching by display name or overwriting a supplied creative storyboard.

### Implementation Steps
1. Add `nemu editor prepare --project-root PATH --expected-head UUID --structural-manifest-id SHA256 --export-id SHA256 --bindings-out RELATIVE_JSON [--presets RELATIVE_JSON]`. Require the verified initial export to cover all manifest pages. `--presets` is a strict object with optional `render_preset`, `export_preset`, `concept_preset` using exact `EditorBindingsV1` nested types, no ID overrides. Inputs and output are owned paths; never replace an existing differingly authored bindings file.
2. Reuse an already identical projection or initialize the empty seed chapter only, preserving project metadata, Visual Bible assets, other chapters and the full editor-map sidecar. Verify the structural base is an ancestor of the expected head, and the visual revision is the expected head or an approval-equivalent pin: compare exact consumed Visual Bible entries and unchanged creative chapter, never silently rebase stale designs. In a pure projection (new `src/nemu_graph/services/editor_projection.py`), use structural page/panel UUIDs and RTL order, structural integer canvas/rectangles with z-index from order, and the verified StoryPlan for scene and beat order and source provenance. Use `uuid5(chapter_id, "nemu:projection:v1:" + story_plan_id + ":" + kind + ":" + source_id)` for scene/beat IDs. Map each panel to its first depicted beat from the pinned direction segment; preserve all other beat references in existing direction artifacts. Populate dialogue/SFX from structural text reservations with their text IDs and verbatim payloads; use existing typed camera values where representable, otherwise `unspecified`. Use direction action focus as panel intent and source scene label or fixed `Scene N` / `Beat N` fallback; do not invent author evidence.
3. Publish one deterministic v2 child using expected-head CAS and standard sidecars; deterministic child ID `uuid5(expected_head, "nemu:editor:v1:" + structural_manifest_id)` allows recovery after publication but before writing bindings. Verify equal immutable child bytes on replay; never reset a moved head or discard pre-existing authored pages. An existing project with different creative IDs uses its explicit operator-authored mapping contract, not automatic projection. Build exhaustive `EditorBindingsV1` pairs (identity for the new chapter) and exact initial export pointers; validate through `EditorBindingIndex` before exclusive publication. Return `{creative_revision_id,bindings_path,structural_manifest_id,export_id}`.
4. For the edited-sheet workflow from Task 3, document how the operator copies the validated binding document to a new workspace-relative file, retaining its existing creative revision and exact page/panel mappings but replacing `concept_preset.story_plan_id` and `concept_input_path` with the freshly pinned inputs. Serve with `--bindings-file` pointing to the new file after an explicit restart. Verify retained bindings through normal ancestry validation; do not call `editor prepare` again, create a creative revision for the rebind, or change `.kra` mappings. Before staging a new registration, compare the preset against the submitted current head using the existing concept scope validator; tell the operator to replan/rebind when it no longer matches.

### Required Interfaces and Contracts
- `EditorBindingsV1`: schema version, `project_id`, `creative_revision_id`, `chapters:[{chapter_id,structural_manifest_id,pages:[{creative_page_id,structural_page_id,initial_export_id,panels:[{creative_panel_id,structural_panel_id}]}]}]`, optional operator presets. Reads resolve creative paths using creative IDs; export members and core composition use structural IDs. Before the first structural build, a command-enabled server without page bindings can browse/open/approve an already registered concept round; registering uploaded edited sheets requires a validated `concept_preset` and is a separate action.
- Retry of same bindings bytes succeeds; credentials never appear in bindings. Serve keeps a verified bindings snapshot for the session; explicitly stop/restart after changing operator bindings. Sync can advance the head while preserving frozen structural bindings along verified ancestry.

### Requirement Evidence
v1-02, v1-08/09/11 and v1-13; `docs/krita-install.md` Operator bindings. Exercise identity pairing from a new chapter and existing explicit nonidentity pairings.

### Error Handling and Logging
Fail on inconsistent lineage, nonempty different chapter, absent page, changed head, symlink or pre-existing different bindings. DEBUG `editor_projection_checked`; INFO `editor_bindings_ready` only IDs/counts.

### Tests
New test verifies multi-page exact mapping with real stores, stale head/pins fail, legacy explicit mapping unchanged, and fault between child publication and bindings is recoverable with zero duplicate revisions.

### Acceptance Criteria
`v1-14-end-to-end-mvp`: newly initialized and planned pages are listable and importable through the existing binding contract; old projects require no rewrite.

### Verification
`python -m pytest -q tests/test_mvp_editor.py tests/test_local_api_reads.py tests/test_project_persistence.py`

## Task 8: Freeze the loopback API and recovery semantics

### Intent
Make the OpenAPI describe what a client actually sees and make retried commands recover the same native intent.

### Implementation Steps
1. Keep `nemu serve --project-root PATH [--port N] [--commands --reviewer-id UUID] [--bindings-file RELATIVE_JSON] [--print-openapi] [--log-level LEVEL]`. `8765` default, `0` ephemeral binding, INFO default. Read-only default; require explicit actor with `--commands`. Freeze validated settings and bindings before listening, then print/flush existing `NEMUGRAPH_API_PORT` and `NEMUGRAPH_API_TOKEN` stdout lines once. Port collisions/bad bindings return fixed errors with no token. Use foreground Ctrl+C (130) and SIGTERM (0 orderly); stop admitting commands, close listener after bounded in-flight handling, persist/reconcile unfinished intents on restart. No server-side stop endpoint, new daemon, or automatic job dispatch. Use request-local body/header values and retain the single native execution slot.
2. Add authenticated `GET /v1/health` → `200 {"status":"ready","api_major":1}` when accepting requests; while draining return `503 {"error":{"code":"service_unavailable"}}` if reachable. Health checks local readiness only; no model/renderer call, token in response, or database mutation. Use existing bearer/Host/no-Origin guards for all routes (`127.0.0.1`, exact port, bounded bodies, no CORS, no credentials on disk). Runtime OpenAPI reflects command negotiation; `--print-openapi` is deterministic and describes the full surface including extension metadata without opening the project or binding the port.
3. Generate schema from the route inventory and actual Pydantic DTOs with explicit path/query/header constraints, required and nullable properties, statuses, and binary media. Assert canonical parity with `docs/openapi/krita-local-v1.json`. Retain existing paths/types below; fix docs that say future or imply the command envelope. For v1.0 fields typed generically in Python, document and validate the already consumed `VersionRef` and v1-12 typed edit shapes.
4. Reconcile by durable command ID, canonical body and bound actor first. On retry return terminal receipt, or reconcile exact native render/review/concept/sync publication before checking new-work live head. Same ID with altered scope/body/actor conflicts. If native dispatch could have happened but cannot be proved, expose `needs_recovery` and do not redispatch. New requests enforce expected head under native transaction/gate; fix creative→structural draft selection for `page_export`. Read-only status of concept/review gates must not instantiate writable services or synthesize an active gate for historical rounds.
5. In `LocalApiCommands._concept_snapshot`, replace the temporary write/unlink with a deterministic canonical artist-media input assembled from verified snapshot receipts. Keep the v1-07 compatible locator `visual_bible/inputs/<command_id>-media.json`; exclusively publish through the repository, record its digest against the command, and reuse only identical bytes. Never overwrite/remove pre-existing different bytes. Validate project, actor, selected sheet identity, digest and preset before registering the native run with its exact run ID and media digest. Reopen by those same pins after lost upload/execute replies; a matching native run is proof, a changed sheet or media input conflicts. Do not introduce a new path field; preserve the existing relative `media_input` response value. Staged-only (`status:"staged"`) still means no new review gate.

### Required Interfaces and Contracts

`P=/v1/projects/{project_id}`, `R=P/revisions/{revision_id}`, `G=R/pages/{page_id}`, `Q=G/panels/{panel_id}`, `C=P/editor-commands`. UUIDs are exact identifiers; SHA256 fields are lowercase 64 hex. GET routes:

| Paths | Response contract |
|---|---|
| `/v1/health`, `/v1/capabilities`, `/v1/openapi.json`, `/v1/projects`, `P` | Health above; existing capabilities (major 1, `editor_reads:1`, optional `editor_commands:1`), OpenAPI and project DTOs. |
| `R/pages?offset=&limit=`, `G`, `G/panels`, `Q`, `Q/variants` | Existing page list/detail, panel list/detail and variant DTOs, exact creative bindings and revision/variant IDs. |
| `R/visual-bible`, `R/visual-bible/media/{blob_id}`, `R/layered-artifacts`, `R/layered-artifacts/{artifact_id}` | Existing catalog/list/verified media. |
| `P/exports/{export_id}`, `P/exports/{export_id}/pages/{page_id}/members/{kind}` | `ExportManifestV1`; structural page ID; `ora`, `layers`, `text`, `png`, `pdf`. |
| `P/concept-runs?chapter_id=`, `P/concept-runs/{run_id}/rounds/{round}`, `P/concept-runs/{run_id}/rounds/{round}/media/{asset_id}/{version}` | Existing list and `ConceptRoundV1` with flat ID/version fields and nullable gate; round `0..2`, positive version. |
| `P/review-runs?chapter_id=`, `P/review-runs/{run_id}`, `P/render-drafts/{draft_id}/members/{media_id}` | Existing review status and verified draft bytes; no implicit review-preview download endpoint. |
| `C/jobs/{command_id}`, `C/jobs?limit=&cursor=` | Command extension only; `JobPhaseV1` or paged `JobListV1`. |

Under `--commands`, `POST C/jobs` reserves (`202`), `POST C/jobs/{command_id}/execute` executes synchronously (`200` receipt, implicit reservation allowed); both use bare `CommandV1`. `PUT C/concept-snapshots/{snapshot_id}` stages raw `image/png` (`201`, `SnapshotReceiptV1`) with mandatory `X-Content-SHA256`. Validate the full bounded static PNG, bind project/actor ownership, and ensure registration checks exact sheet identity; staging alone never registers or approves. Binary downloads include `X-Content-SHA256`, size and exact media type/recipe-independent address; client verifies before import.

| `kind` (all also require `command_id`) | Request fields (`?` optional, `null` allowed where listed) |
|---|---|
| `panel_render` | `expected_head,chapter_id,page_id,panel_id,preset_id?,seed?,parent_draft_id?` |
| `page_export` | `expected_head,chapter_id,page_id,drafts?:[{panel_id,draft_id}]`; accepts creative panel IDs and translates through frozen bindings. |
| `page_sync` | `expected_head,page_id,previous_artist_save_id` (required, UUID/null), `artist_save_id,path,layers?:LayerBinding[]`; canonical relative `krita/*.kra`. |
| `concept_decision` | `run_id,interrupt_id,review_id,expected_head,candidate_id,candidate_version,action,expected_entry?:{id,version}\|null,note?`; actor from session; revise requires note. |
| `review_decision` | `run_id,interrupt_id,round,expected_creative_head,candidate_id,candidate_digest,action,expected_incremental_revision_id?,edit?`; actor from session, edit only for `revise`. |
| `concept_snapshot` | `expected_head,chapter_id,run_id,round,snapshot_id,sheets?:[{alternative_key,sheet_kind,asset_id,asset_version,snapshot_id?}]`; initial registration requires round 0 and configured exact preset. |

`JobPhaseV1` is `{command_id,kind,phase,stage,progress,retryable,result,error_code,poll_after_ms}`: phase `reserved|running|needs_recovery|succeeded|failed|conflict`, stage/progress/result/error nullable, retryable boolean, default polling 750 ms. Document result DTO per kind from native receipt, and list `{jobs,next_cursor}`. HTTP errors use `{error:{code}}`: 400 invalid, 401 wrong bearer, 403 forbidden, 404 missing or unnegotiated, 409 stale/busy/conflict, 413 body cap, 500 storage, 503 draining. Keep the 4096-character request-target limit, 16 MiB request-body ceiling, 128 MiB binary read ceiling and narrower per-route validators; reject transfer encoding. An executed command may return HTTP 200 with failure/conflict phase; check both layers.

### Requirement Evidence
v1-13 route/command plan; actual `LocalApiApp` route table and DTOs refine earlier `docs/krita-contract.md` read-only proposal. Test read-only vs command mode, replay after approved head advanced, tampered ID/body/actor, and concurrent separate payloads.

### Error Handling and Logging
Fixed, bounded messages and native codes only. INFO listen/stop and reconciliation outcome; DEBUG route name, elapsed time, state, safe IDs only; WARN conflict/ambiguous. Exclude token, body, full URL, paths and raw exceptions.

### Tests
Use socket-free adapter tests for schema/DTO/state parity plus the isolated loopback-only CI step in Phase 4. Hard-exit after native approval before API receipt and verify original job replays without second approval. Lose the upload acknowledgement and retry the same snapshot ID; lose registration acknowledgement before and after native start; assert the same bytes, run and gate. Test read-only status leaves missing saver and ledgers absent.

### Acceptance Criteria
`v1-14-end-to-end-mvp`: both advertised surfaces match runtime; commands remain explicitly authorized and recover their own native effects.

### Verification
`python -m pytest -q tests/test_local_api_contract.py tests/test_local_api_jobs.py tests/test_local_api_decisions.py tests/test_local_api_sync.py`

## Task 9: Finish the Krita docker actions

### Intent
Ship editable page and concept documents, visible exact review choices, and explicit recoverable sync.

### Implementation Steps
1. Wire production host and live project/revision/page/panel/preset selectors. Use scope and document identity epochs on all callbacks. Fetch exact ORA/map/bindings and verify hashes before open. Save As to a new operator-chosen `.kra`; on reopen restore/validate native UUID tags and working annotation. Download chosen verified ORA/PNG/PDF to an explicit destination; do not overwrite an existing artist file.
2. Ask the operator to select the local workspace root in Krita and bind that selection to the negotiated project UUID by reading the local workspace descriptor. Keep the path on the host; without a matching root, disable sync and Save As into the workspace. Resolve the selected document path under that root, reject symlink/traversal and require a canonical relative `krita/*.kra` locator. On confirmed Save and Sync, fetch the fresh head/page receipt and compare their exact scope against the bound working identity. Freeze command ID, scope, prior save ID, path and layer map in the pending annotation within that explicit save; send only after successful save. Reserve → wait for callback → execute/poll. On reopen, reconcile a pending intent before allowing another save. A confirmed success supplies the new artist save ID and creative revision from the receipt; use both for the next explicit sync even if on-disk annotation still describes the prior pending command. Never silently save to update metadata, retry with a new ID or rebase over an unrelated head. Core stays metadata-only. Regeneration reserves one selected panel; refresh verifies and appends one hidden positioned layer, idempotent by draft identity. Roll back only new nodes on failure.
3. Show exact concept run/round, candidate previews, constraints versus advice, and approved references using the flat wire DTO adapter (`concept_actions.py`). Open verified sheets in Krita via exclusive Save As, with the concept annotation key; export an edited sheet to a temporary PNG only on explicit submit, verify/upload/register using existing snapshot commands, then present the new gate separately. Approve only a selected, visibly verified candidate/version at the current pending gate with explicit confirmation; never default to the first candidate. Reload after receipt; approved reference import is additive and preserves prior layers/paint. Expose existing review status/actions only for an explicitly selected active gate; no silent auto-accept.

### Required Interfaces and Contracts
- No Core imports in plugin. Host paths stay local; use only IDs, verified bytes and canonical metadata over authenticated HTTP. Reread affected document/view state before mutation; tags that are missing, duplicated, renamed or stale block writes. Never infer mapping by layer name alone.
- Qt requests remain asynchronous; connect/reconnect restore pending jobs and suppress stale callbacks. On dirty or changed scope do not apply a late response to a different document. Approved concept snapshots and page sync are separate operations.

### Requirement Evidence
v1-07 and v1-13 in combination; `docs/krita-install.md`, `docs/krita-smoke.md` and `page_workflow.py`. Exercise delayed reserve/execute, reopened pending sync, wrong selection, new hidden variant, rejected concept and approved/imported concept.

### Error Handling and Logging
Fixed user-facing code and recovery advice for conflict, failed save, invalid map, digest mismatch, expired token and interrupted command. DEBUG scopes/IDs and statuses only; never log artist paths, content or bearer.

### Tests
Run shipping docker logic against fake host and delayed Qt network adapter. Assert paints and prior variant bytes/visibility survive import, refresh and sync. Reopen after the first sync acknowledgement was lost, then save/sync again using the reconciled head and prior artist save ID; assert one metadata revision per confirmed save. Cover wrong selected root, changed window, path confinement, duplicate drafts and no save on cancel. Run edited-sheet submission and approval using the post-projection rebind with unchanged `.kra` mappings. Use host smoke separately for LibKis/actual `.kra` persistence.

### Acceptance Criteria
`v1-14-end-to-end-mvp`: the user can open, save/reopen, edit, regenerate, confirm sync and approve an exact concept from the shipping docker; no hidden or automatic destructive actions.

### Verification
`python -m pytest -q tests/test_mvp_editor.py tests/test_krita_page_actions.py tests/test_krita_concept_actions.py tests/test_krita_working_map.py tests/test_krita_api_end_to_end.py`

## Phase Risks and Mitigations
- Delayed Qt replies may target the wrong document; keep epoch and native tag checks at the mutation boundary.
- A bare receipt may arrive after the creative head advances; reconcile by original durable intent before live admission checks.

## Phase Completion Checklist
- Tasks 7–9 satisfy acceptance and verification commands pass.
- Update progress only in [v1-14-end-to-end-mvp](index.md).
