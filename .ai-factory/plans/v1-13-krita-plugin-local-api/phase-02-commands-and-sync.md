# v1-13-krita-plugin-local-api — Phase 2: Durable commands and artist save receipts

Plan: [v1-13-krita-plugin-local-api](index.md)  
Tasks: 4–6  
Depends on: Phase 1 Tasks 1–3; v1-02, v1-03, v1-07, v1-09, v1-10 (transitive), v1-11, v1-12.

## Objective

A negotiated client can dispatch and observe scoped work, publish a guarded artist save receipt, and decide exact native reviews.

## Current-Code Evidence

| Path | Symbols | Use |
|---|---|---|
| `src/nemu_graph/transport/render_runtime.py`, `repositories/render_jobs.py` | `RenderCommandService`, `RenderStartOptions`, `prepare_panel_render`, `SQLiteRenderJobStore.reserve/publish` | Real one-panel render path, native durable dispatch and head CAS. |
| `src/nemu_graph/transport/page_export_runtime.py` | `load_page_composition_inputs`, `export_pages` | Existing one-page export and author overlay verification. |
| `src/nemu_graph/transport/workflow_runtime.py`, `workflows/workflow_runtime.py` | `start_concept_workflow`, `review_status`, `review_decide`, `LangGraphWorkflowRunService.concept_decide` | Existing concept and incremental decisions; HTTP remains at transport. |
| `src/nemu_graph/repositories/sqlite.py`, `domain/editor_map.py` | `project_revision_transaction`, `_commit_project`, `validate_editor_transition`, `WorkingDocument` | Canonical artist map, CAS and replay; no `.kra` bytes. |

## Files to Change

| Path | Action | Responsibility |
|---|---|---|
| `src/nemu_graph/transport/local_api.py`, `src/nemu_graph/transport/local_api_models.py`, `src/nemu_graph/transport/local_api_commands.py` | Modify/create | Route admission, typed per-operation adapters, progress projection. |
| `src/nemu_graph/repositories/local_api_requests.py`, `src/nemu_graph/services/editor_sync.py` | Create | SQLite command receipts; pure editor-map transition preparation. |
| `src/nemu_graph/transport/render_runtime.py`, `src/nemu_graph/services/render_jobs.py`, `src/nemu_graph/repositories/render_jobs.py`, `src/nemu_graph/services/ports.py` | Modify | Optional atomically checked head for HTTP dispatch, scoped variant listing. |
| `src/nemu_graph/transport/page_export_runtime.py`, `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/repositories/editor_bindings.py`, `src/nemu_graph/repositories/workflow_sqlite.py` | Modify | Add typed seams, native review invocation gate, and operator profiles; reuse current CLI entry behavior. |
| `tests/test_local_api_jobs.py`, `tests/test_local_api_sync.py`, `tests/test_local_api_decisions.py`, `docs/openapi/krita-local-v1.json` | Create/update | Durability, safety, native contracts and generated schema. |

## Task 4: Reserve and execute scoped jobs with durable progress

### Intent
Keep Qt responsive and show truthful status during long Core calls, with no new scheduler.

### Implementation Steps
1. Under `/v1/projects/{project_id}/editor-commands` (`C`), implement `POST C/jobs` (reserve, 202), `POST C/jobs/{command_id}/execute` (explicit bounded request invokes work, returns resulting status), `GET C/jobs/{command_id}` and `GET C/jobs?limit=&cursor=` (status and reconnect). The same typed discriminated request goes to reserve and execute; require `command_id` UUID and `expected_head`. Use `kind=panel_render|page_export|page_sync|concept_decision|review_decision|concept_snapshot`. Store canonical request **digest**, operation, session actor, project, stable target/native IDs, phase/result ID and fixed error code; no raw request body or secrets. Endpoint paths contain no filename.
2. In `LocalApiRequestRepository` add a lazily initialized versioned table in `.nemu/state.sqlite3`. Reserve idempotently by project/command UUID and compare the canonical normalized typed request (including actor and operation) before any work; gate by actor for commands/status. Reserve pins the resolved settings/profile digests separately from the request digest before effects. If the pin changed before fresh work, reject on explicit execution; if a native effect already exists, reconcile it by its original identity before checking live profile configuration. Compare head at new execution, and again at the native commit/reserve seam. Terminal replay returns the recorded outcome without executing or resolving current pins; same UUID with other bytes conflicts. Acquire a project-scoped OS advisory lock on a repository-owned file for the explicitly launched server and one execution slot per process. On shutdown close admission and drain the active handler; after process loss the next server can take the OS lock and inspect native receipts. No timer-driven or automatic background dispatch. Existing CLI writers still contend through native CAS/guards.
3. Status is a short read from the local receipt/native read projection, never a call into a busy LangGraph write gate. Return `reserved|running|needs_recovery|succeeded|failed|conflict`, `stage`, `progress` (null unless measured), `retryable`, `result` (typed refs), `error_code` and `poll_after_ms` (default 750, up to 5000). Use real stages such as queued locally, waiting for backend, publishing, applying decision; no synthetic percentages. Disconnect leaves the already entered invocation and its receipt intact. On restart an orphaned execution can be reconciled only on an explicit same-ID execute: consult native receipts, use existing safe continuation, and never submit an ambiguous external effect again. If there is no trustworthy replay or continuation, show `needs_recovery` with local operator instructions; losing the body before execution requires fresh confirmation to recreate its exact intent.
4. `PanelRenderRequest` pins the creative/structural panel context, bindings digest, current head, operator render preset ID, seed and optional parent draft. Derive native draft ID from `command_id`, exact `PanelRenderTargetV1` from the verified binding, and allowed model/recipe/dimensions from operator profile, never a request filepath/provider URL. For a fresh reservation pass the displayed expected creative head through to `SQLiteRenderJobStore.reserve` and compare inside its write transaction. Reconcile existing IDs via native `start/resume/status` and the render journal; preserve existing CAS and uncertain-submit semantics. Do not dispatch `review-render`: its current fixture completion proves neither live rendering nor sealed media.
5. `PageExportRequest` pins exact page context and optional compatible published draft ID per panel. Resolve a server-owned preset for font and base overlay selection from operator bindings configuration. Add a typed `PageExportRequestV1` seam below CLI file parsing (reuse `domain/page_composition.py`), retain manifest verification, and export one page. Expose ORA/PNG/PDF/layers/text via Phase 1 reads. Client can export one selected panel's draft on its page to obtain the already positioned raster layer used by Phase 4. Publish immutable results even if historical; require exact head again before returning an attachable current context. Pure export replay recomputes only deterministic content.
6. `GET P/revisions/{revision_id}/pages/{page_id}/panels/{panel_id}/variants` lists exact published, verified native drafts scoped to binding, layout/direction and variant IDs, with compatibility for the current context explicitly labeled. `GET P/render-drafts/{draft_id}/members/{media_id}` resolves sealed members only within the configured project/bindings. Protect sibling panels and creative revisions from render/export changes.

### Required Interfaces and Contracts
- Operator profiles extend the Task 2 bindings document: render preset `{id,recipe_id,model,model_version,width,height}` and one export preset pointing to the existing bounded composition request (font + author inputs); validate profile refs at startup using workspace readers. Project setup remains explicit; no rendered/exported artifacts on GET.
- Use Task 2's shared editor-only descendant resolver on reserve, fresh execution and attachable-result reads; no command-only fallback. Update native render CAS with that **current** head before dispatch; any move after native reservation keeps its stale behavior.

| Operation after process loss | Recovery on explicit same-ID execution |
|---|---|
| Panel render | Find the derived draft ID. If absent and current preconditions/preset pins still match, reserve it; otherwise reconcile existing prepared/uncertain state through native `resume`. Return published or terminal native outcome without a second submit. |
| Page export | Reuse a verified export receipt if recorded; otherwise repeat only deterministic materialization with the exact pinned request, verified inputs and toolchain, or reject changed pins. A result can remain historical and cannot attach to a mismatched head. |
| Page sync | Verify the deterministic revision against its original parent and proposed mapping before any live-head check. If absent, compare the current head and previous artist save normally. |
| Concept/review decision | Look up exact native decision identity as specified in Task 6. Return its recorded outcome or resume only that journaled intent; absent record goes through fresh gate/head validation. |
| Concept snapshot/run | Verify the staged blob receipt and exact fresh run registration identity before re-entering start. Existing registrations use pinned media; never rebuild a registered run from changed profiles or source art. |

### Requirement Evidence
Original Request 1, 4, 6–7; `docs/comfyui-rendering.md` Regeneration / Retry; `docs/workflow-runtime.md` v1-12 Command surface; index R4/R5/R10.

### Error Handling and Logging
409 stale head/collision/active slot; failed renders surface safe native codes, no unguarded retry. DEBUG stage changes and safe IDs, INFO reserve/publish/recover, WARN replay conflict or uncertain result. Do not persist exception text or log inputs, prompts or paths.

### Tests
`tests/test_local_api_jobs.py`: fake backend, real SQLite and fixture structural page/export, status during a gated invocation, disconnect, process restart before/after native reserve/publish, same-ID replay and different digest, changed profile before first execute vs after a native receipt, stale head before/after dispatch, editor-only descendant, one backend submit for one target, no sibling/`.kra` change. Exercise process locking without network sockets; HTTP loopback is covered by Phase 4 manual smoke.

### Acceptance Criteria
`v1-13-krita-plugin-local-api` rerenders one panel through real Core orchestration, shows durable stage status, and can export/select exact variants without duplicate submission.

### Verification
`python -m pytest tests/test_local_api_jobs.py tests/test_render_jobs.py tests/test_render_cli.py tests/test_page_export_cli.py`; one submit, recoverable unknown delivery, preserved sibling outputs.

## Task 5: Commit artist mapping receipts with creative-head CAS

### Intent
Let an explicit Krita save attest working metadata without giving Core access to artist bytes.

### Implementation Steps
1. `PageSyncRequest` contains exact bound page context, `expected_head`, expected previous artist save UUID (null only for first registration), new artist save UUID, canonical workspace-relative `.kra` metadata and complete proposed per-panel tag list. Use a deterministic creative revision UUID derived from the command UUID for safe replay. Require existing regular nonsymlink file under `krita/`; the repository checks this as metadata inside publication, never reads or hashes `.kra`. Treat the local filesystem as artist/operator-controlled; reject non-portable spellings and symlink components.
2. Use `services/editor_sync.py` to copy the verified parent storyboard, v2 asset manifest with only `revision_id` updated, and editor map changed only for this page. Preserve any prior `OraLink` unchanged: a v1-11 derived export is not a catalog `PageArtifact`. Retain provenance of the imported derived export/layer map in the plugin document mapping; do not republish it as a creative artifact or copy page-wide roles into panel bindings. Validate parent/group ownership and tag/creative panel correspondence. Allow new bindings and save attestation; protect all existing artist bindings. Missing or moved protected tags must be repaired in Krita before retry, never silently dropped or rebound to other art.
3. Compare the current working save ID with the supplied previous ID, then publish via `SQLiteProjectStore.project_revision_transaction` with `origin="artist"` and expected head. The native revision equality check takes precedence for identical replay; recover after lost response by rereading the known revision ID and exact published mapping, even if newer heads now exist. Return `{committed_revision_id, artist_revision_id, current_head_revision_id}` with separate meaning. Concurrent same-base commands yield at most one new head.
4. An artist save and server commit are not one transaction. On stale head, keep the saved `.kra` and pending mapping; show current head and require an explicit review of page, bindings, and save preconditions before allocating a new command. Never auto-rebase or roll back the artist file. Existing generated publication continues to copy the entire working map unchanged.

### Required Interfaces and Contracts
- Stable `LayerBinding.tag_id` is opaque; plugin-owned provenance and node UUIDs are never used as native Core identity inference. Initial import assigns panel leaf bindings only, with `parent_tag_id=null` when the immediate Krita parent is a page-wide unbound group.
- Existing v1 data can be read; sync requires explicit v2 migration using existing project tooling before it can write.

### Requirement Evidence
Original Request 5–7; `docs/project-format.md` Editor map / Publication; index R3/R6/R7.

### Error Handling and Logging
Return 409 for mismatching head, save, or mapping, 400 for malformed requests, 404 for non-owned IDs. INFO committed/replayed with safe opaque IDs, WARN fixed conflict code; no `.kra` path in logs.

### Tests
`tests/test_local_api_sync.py` with real revision store: registration, repeated save, same command replay after head advance, two concurrent stale-base writers, invalid/symlink/missing file, preserved legacy ORA and protected bindings, and sentinel `.kra` bytes unchanged. Spy on adapters so no content read is possible.

### Acceptance Criteria
`v1-13-krita-plugin-local-api` registers a saved `.kra` and stable panel bindings through the existing artist-owned transition; stale/conflicting saves never overwrite art.

### Verification
`python -m pytest tests/test_local_api_sync.py tests/test_project_persistence.py tests/test_editor_map.py`; inspect the new `editor-map.json` revision and exact preserved story/assets semantics.

## Task 6: Connect concept snapshots and human decisions

### Intent
Register edited concept PNGs explicitly and apply exact human choices via native services.

### Implementation Steps
1. `ConceptDecisionRequest` wraps the exact run/round, interrupt ID and `ConceptReviewCommandV1` fields except reviewer (from session); `ReviewDecisionRequest` carries native `RevisionDecisionV1` fields except actor (from session), including safe typed edit for path-free revise. Derive native decision ID from command ID. Before accepting an existing native record verify project scope, run, round, interrupt, actor, and canonical native command identity (concept: exact stored command; incremental: `review_digest`, `DecisionRecordV1.run_id`, `.round`, `.interrupt_id`, `.actor_id`). `RevisionReviewService.decide` currently checks prior outcome before full identity on one branch, so the API adapter must verify this identity before invoking any replay path. A new decision requires current native interrupt, head, expected entry or candidate digest/parent/save as applicable. Initial docker exposes approve/reject; any API revise uses native validation (concept revise needs note; no direct path-bearing `artist_paint`). Serialize native incremental graph invocations across CLI and HTTP in `start_review`, `review_decide`, `review_continue` and `review_render` via a dedicated workspace-owned `.nemu/review-invocation.sqlite3` gate using the existing short `BEGIN IMMEDIATE` gate pattern in `workflow_sqlite.py`; retain native project CAS, leave read-only Task 2 projections outside the invocation gate.
2. Add `PUT C/concept-snapshots/{snapshot_id}` for explicit `image/png` upload with exact length, digest and no filename. Store a project/actor-bound immutable receipt and verified staged blob via existing concept blob store; verify entire supported PNG with bounded decode before staging. Same ID/digest reuses; mismatch is 409. This stages a reference only.
3. `ConceptSnapshotRequest` pins a fresh concept run ID and an operator-configured authored concept input/profile, exact chapter/story-plan/head and explicit ordered artist round/alternative/sheet-to-snapshot refs. Translate to `ArtistMediaManifestV1` and call `snapshot_artist_media` with a resolver limited to those uploaded blob IDs, through a typed seam at `start_concept_workflow` that shares existing CLI registration and `bind_concept_input` validation. Store no inbound paths. Existing run registrations keep their original snapshots; an edited board never mutates an active candidate and never confers approval.

### Required Interfaces and Contracts
- `ConceptBoardExchangeV1` transport model matches `docs/krita-contract.md` and `tests/fixtures/visual_bible/v1/board.example.json`; readiness includes separate interrupt ID, expected head/entry, exact asset/version and stable tags. Historical render/review bytes cannot drive new approval.
- Upload uses command-mode authorization and the 16 MiB / 4096-pixel native concept bounds. Profiles are loaded at startup from the operator bindings configuration; invalid/missing presets disable only their dependent actions.

### Requirement Evidence
Original Request 1, 3, 5 and 7; `docs/krita-contract.md` concept-board exchange; `docs/workflow-runtime.md` human gates / v1-12; index R8/R9.

### Error Handling and Logging
Unknown media and non-owned decisions 404, invalid PNG or edits 400, stale review or conflicting IDs 409. INFO safe decision/snapshot IDs and outcome; WARN fixed error with no token, labels, notes, paths, or media bytes.

### Tests
`tests/test_local_api_decisions.py`: real v1-07/v1-12 fixture services and canonical retry, crash after native decision commit before API receipt, differing native identity including same ID with a different run/interrupt/actor, stale entry/head/interrupt, actor override rejection, reject/approve, optional revise validation, bounds/hash failures, one fresh manual snapshot pinned before approval, existing round unaffected. Verify unavailable read projection never authorizes a decision and forged/unsupported preview descriptors cannot look like PNG.

### Acceptance Criteria
`v1-13-krita-plugin-local-api` lists, opens and explicitly reimports concept references and applies exact concept/panel/page/scene decisions without host access to graph internals.

### Verification
`python -m pytest tests/test_local_api_decisions.py tests/test_concept_acceptance.py tests/test_incremental_review_resume.py`; native approval state changes only for a valid confirmed decision.

## Phase Risks and Mitigations

- **Long-running network call and process loss:** Use native journals and explicit recovery; reserve capacity for independent status reads.
- **Stale publication and ownership confusion:** Distinguish structural pins, current creative head, and artist save; reuse native CAS and protected-layer rules.

## Phase Completion Checklist

- Tasks 4–6 pass their acceptance and verification; regenerate the schema and update progress only in `index.md`.
