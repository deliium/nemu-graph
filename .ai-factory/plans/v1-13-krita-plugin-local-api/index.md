<!-- aif:plan-mode:ultra -->
# Ultra Implementation Plan: v1-13-krita-plugin-local-api

> **Krita 6.0.5 target update (2026-12-04):** The V1 acceptance target is now
> KDE Krita 6.0.5 (Qt 6/PyQt6) at the operator's request. The original 5.2.13
> contract and measurements below remain historical. The plugin keeps a PyQt5
> fallback and the current 6.0.5 evidence lives in `docs/krita-smoke.md` and
> `docs/v1-release-evidence.md`.

Mode: ultra  
Artifact ID: `v1-13-krita-plugin-local-api`  
Milestone ID: `v1-13`  
Branch: `main`  
Created: 2026-12-02

## Original Request
v1-13-krita-plugin-local-api


MANDATORY PLAN ID AND GIT POLICY:
- Exact canonical plan slug/stem: v1-13-krita-plugin-local-api
- Required plan output: .ai-factory/plans/v1-13-krita-plugin-local-api/index.md
- Use this exact slug as the plan artifact name. It must begin with v1-13-; do not prepend feature-, fix-, a branch name, sequential digits, or any other prefix.
- Read and honor `.ai-factory/config.yaml`: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`. If those values do not match, report the blocker rather than creating a differently named artifact.
- Stay on the existing `main` branch for planning, code changes, verification and commits. Never create or switch to a feature branch or worktree; do not propose a PR/merge workflow. Do not use `--parallel`. Do not implicitly push.
- Preserve the exact slug in the plan heading, artifact ID, phase references, acceptance criteria and follow-up instructions.
- This invocation creates a PLAN only: no application code changes yet.

Create an implementation-ready ULTRA plan to integrate NemuGraph with Krita as the primary manual visual editor. Preserve ID v1-13. Depends on v1-02, v1-03, v1-07, v1-09, v1-11, v1-12. Inspect actual Krita Python plugin/LibKis APIs compatible with the selected Krita version; do not assume unavailable layer or text API capabilities.

Architecture:
- NemuGraph Core is a separate Python process exposing a minimal versioned localhost HTTP API.
- Krita extension/docker runs in Krita's Python/PyQt runtime and is an API client, never a LangGraph host.
- Use `.ora` for initial layered import and `.kra` for artist-owned working files; `storyboard.json` + mapping manifests remain canonical for narrative/layout/IDs.

Plan:
1. Local API for project/page/panel and concept/Visual Bible listing, job dispatch, progress/status, render variants, concept approval, review decisions, export, and revision conflict handling; specify OpenAPI/typed DTOs and version negotiation.
2. Bind API to 127.0.0.1 by default; authenticate with local per-install token or secure equivalent, constrain file access to project workspace, validate paths and ensure no arbitrary file-read endpoints.
3. Implement installable Krita Python plugin with `.desktop` metadata and a Docker panel for project/page and concept selection, panel metadata, concept candidate comparison/approval, refresh, regenerate, approve, reject, and open/export.
4. Model long-running actions asynchronously without blocking Qt's UI thread. Provide progress and recoverable errors.
5. Open manually editable concept sheets and re-import explicitly approved concept references without overwriting user artwork. Import ORA layered pages; create/open corresponding `.kra` working files and persist mappings by stable panel/layer IDs. Use actual Krita APIs or an explicitly verified fallback for panel selection.
6. Provide explicit `Sync page` and `Refresh generated draft` flows. Preserve artist edits and create a new draft layer/version instead of rewriting existing content.
7. Detect unsaved documents, stale base revisions, removed/renamed layers and sync conflicts; require review when mapping is ambiguous.
8. Provide packaging/install instructions and a compatibility matrix for target Krita/OS/Python runtime; no pip installation into Krita's bundled interpreter.
9. Build contract tests with an API fake and a manual Krita smoke-test checklist for real GUI/layer operations.

Do not create a custom drawing canvas, automatic brush-event monitoring, complex collaborative synchronization or direct external access to LangGraph internals. Acceptance: plugin installs, opens an ORA page in Krita, manages a `.kra` document, requests one panel rerender from Core, shows progress, preserves manual edits and handles conflict/disconnect safely.

## Settings

- Testing: yes; fixture-backed Core, real repositories/verifiers, API and LibKis fakes with sockets disabled, plus explicit manual loopback/Krita smoke.
- Logging: verbose with safe fields and fixed error codes.
- Docs: yes; mandatory `/aif-docs` implementation checkpoint.
- Verification: normal, including the complete definition of done.
- Git: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`, `git.skip_push_after_commit: true`. Stop on mandatory config or branch drift; use only authorized local commits on `main`.

## Roadmap Linkage

Milestone: "none"  
Rationale: `.ai-factory/ROADMAP.md` still calls the read-only API v1-07 and the plugin v1-08. That numbering conflicts with the request's exact v1-13 ID and the predecessor bundles; there is no exact roadmap item to mark complete.

## Requirements Reconciliation

Authority: Original Request fixes v1-13 identity, scope and acceptance. `.ai-factory/RULES.md` governs boundaries; its narrow `transport.workflow_runtime` CLI facade rule takes precedence over the broader allowance in `.ai-factory/ARCHITECTURE.md`. `docs/krita-contract.md` establishes a read-only HTTP v1 baseline; the request requires new writes, supplied by a separately negotiated, opt-in command extension. Published storyboards, editor maps and producer manifests remain canonical; UI selection, host annotation and provider artifacts cannot silently change them.

| Case | Inputs, persisted result and side effects | Source | Verification |
|---|---|---|---|
| R1 — Session and reads | Exact loopback Host/token, single opened project, no Origin, matching major/feature; authorized immutable bytes only, no filesystem initializer on read. | Original Request 1–2; `docs/krita-contract.md` API v1 / Security controls | Tasks 1, 3, 7, 12: socket-free contract and real token handshake. |
| R2 — Pinned vs unsupported | Exact creative revision, independent capability version, optional operator binding; historical/unbound view stays readable, incompatible client or missing command authority cannot mutate. | Original Request 1–2, 7; `docs/krita-contract.md` handshake | Tasks 1–2, 7: wrong scope/version, unbound page, legacy route and pagination. |
| R3 — Initial page import | Exact v1-11 ORA/map hash, validated structural↔creative pairing, host UUIDs; new `.kra` is artist-owned, no invented creative `OraLink`. | `docs/krita-contract.md` Layered page export import; `docs/project-format.md` Editor map | Tasks 2–3, 5, 8–9: real seven-group ORA, tampered map, protected tags. |
| R4 — Dispatch and reconnect | Typed exact selector + stable command UUID; durable stage/receipt and pinned operator profile; same intent replays, different digest conflicts, unknown native dispatch is reconciled without resending. | Original Request 1, 4; `docs/comfyui-rendering.md` Retry; v1-03 effect rules | Tasks 4, 7, 10, 12: one submission, crash recovery, concurrent status over real loopback. |
| R5 — Export and refresh | Exact compatible published draft and composed layer; append one hidden layer with a new UUID/tag; previous drafts and authored pixels remain. Core exports immutable outputs. | Original Request 5–7; `docs/page-export.md` Layer tree / Review previews | Tasks 3–4, 8, 10, 12: selected variant plus prior and author pixel checks. |
| R6 — Save and sync | Confirmed local save plus explicit expected head/save ID; Core metadata-only artist publication. The saved annotation retains exact pending intent so a crash before reserve or lost acknowledgement leaves an independent, recoverable `.kra`. | Original Request 5–7; `docs/project-format.md` Editor map / Publication | Tasks 5, 9–10, 12: save failure, one-winner CAS, native reopen, exact same command recovery. |
| R7 — Dirty, renamed, removed, ambiguous | Dirty requires artist choice; known rename preserves identity; unknown or mismatched mapping blocks mutation. Generated detach is explicit; protected tags are retained. | Original Request 6–7; `docs/project-format.md` Editor map | Tasks 5, 8–10, 12: native UUID round-trip and name/removed-layer fixtures. |
| R8 — Concept editing and reimport | Exact candidate/approved refs; new boards or additive reference layers; explicit PNG snapshot registers a fresh run and cannot approve itself. | Original Request 3, 5; `docs/krita-contract.md` Concept-board exchange | Tasks 6, 11–12: reimport distinct version while retaining artist layer and prior approvals. |
| R9 — Human approval/rejection | Read-only projection distinguishes exact active, closed and unavailable gates. Mutations check separate interrupt/review IDs, expected head and candidate/entry/parent/save. Replay verifies complete native identity; stale decisions require fresh confirmation. | Original Request 1, 3, 7; `docs/workflow-runtime.md` v1-07 / v1-12 | Tasks 2, 6–7, 11–12: approve/reject, closed/unavailable state, duplicate delivery and stale/conflicting decisions. |
| R10 — Creative-head continuity | Page reads and writes share a resolver after editor-only descendants with unchanged narrative/catalog pins; show structural base separately from current head. Other drift blocks an attach or dispatch. Native review write preconditions still use the exact head. | Original Request 5–7; v1-10 head CAS; v1-12 decision guard | Tasks 2, 4–6, 10, 12: reload post-sync head then rerender, reject real creative edits and stale native publications. |

Representative verification: reproduce the page-3 export using `tests/test_page_export_cli.py::test_krita_acceptance_package` (from `tests/fixtures/chapter-story-plan-sfx.md`), combine with verified v2 creative data and explicit differing UUID bindings, and exercise concept comparison with `tests/fixtures/visual_bible/v1/`. Use `tests/fixtures/example-project-v2/` for legacy and ownership checks; its asset sentinels do not substitute for real ORA/PNG bytes.

## Architecture and Decisions

- **Core transport only:** one explicitly opened workspace per launch; loopback token, versioned schemas, and path-free artifact access. A request-driven execution slot and a durable receipt adapt existing native operations. There is no new workflow scheduler or job worker; Krita never invokes LangGraph.
- **Two identity axes:** the creative revision head and artist save UUID are distinct. Structural export IDs are related by an explicit verified binding manifest, never inferred from ordinals or labels. `storyboard.json` and existing `editor-map.json` stay canonical. A Krita annotation binds opaque working tags to native layer UUIDs; it does not grant authority to approve or replace art.
- **Artist workflow:** select exact page/revision → verify/import ORA → save new `.kra` → explicitly sync → request one panel variant → explicit additive draft refresh. Existing local art, prior generated layers, and lettering pixels are retained. Keep art in Krita; only deliberate PNG snapshot handoff sends artist pixels. No custom canvas, brush-event monitoring, or collaborative synchronization.
- **Upstream target:** KDE Krita **5.2.13 Linux x86-64 AppImage**, Qt 5/PyQt5, source compatibility with Python 3.9+. Actual upstream SIP bindings, LibKis implementation, ORA importer and KRA save/load code were inspected at tag `v5.2.13` (links in Phase 3). `Document.setActiveNode` requires the active matching view, `Node.uniqueId` is a `QUuid`, and the SIP pixel write has no return value. Treat editable text as out of scope; the ORA's lettering is raster. Exact embedded Python/Qt build, GUI behavior and UID/annotation round-trip remain implementation sign-off measurements, not claimed planning results.
- **Known predecessor gap:** v1-12 native review decisions are reusable, but its current fixture `review-render` completion is not a live render/attachment and its JSON preview must not be served as PNG. Route image regeneration through v1-10 and verified v1-11 export while keeping review decisions native. Do not promise production v1-12 image materialization through this plugin.

## External Dependencies

| ID | Exact predecessor plan | Consumed contract |
|---|---|---|
| `v1-02` | [Domain Models and Project Persistence](../v1-02-domain-models-project-persistence/index.md) | Verified revision/assets, creative IDs, working map transition and CAS. |
| `v1-03` | [LangGraph Workflow Runtime](../v1-03-langgraph-workflow-runtime/index.md) | Core-only durable workflow IDs, gates, status and receipts. |
| `v1-07` | [Concept Art and Visual Development](../v1-07-concept-art-visual-development/index.md) | Concept package, approved Visual Bible, media snapshot and decisions. |
| `v1-09` | [Structural Nemu Layout](../v1-09-structural-nemu-layout/index.md) | Geometry and authored reading order, exact panel layout. |
| `v1-11` | [Layered Page Composition and Export](../v1-11-layered-page-composition-export/index.md) | Derived ORA and layer/text maps, export verification and owner separation. |
| `v1-12` | [Review and Incremental Revision](../v1-12-review-incremental-revision/index.md) | Native review workflow, pinned decisions and acceptance. |
| `v1-10` (transitive) | [ComfyUI Render Backend](../v1-10-comfyui-render-backend/index.md) | Real scoped render, publication and ambiguous-delivery reconciliation. |

Predecessor indexes mark these tasks complete. The named service seams were inspected in this checkout; the phases cover the missing adapters, identity bridge and concurrency guards. Task 8 probes the pinned Linux host before dependent host code; Task 12 repeats it in the full plugin and separate Core process. Do not proceed with unsupported host assumptions or mark the plan complete if UUID/annotation, import, pixel write/readback or native selection/fallback fail on that build.

## Phase Index

1. [v1-13-krita-plugin-local-api — Phase 1: Local HTTP and verified reads](phase-01-http-and-bindings.md) — Tasks 1–3
2. [v1-13-krita-plugin-local-api — Phase 2: Durable commands and artist save receipts](phase-02-commands-and-sync.md) — Tasks 4–6
3. [v1-13-krita-plugin-local-api — Phase 3: Krita client, ORA import and working identity](phase-03-krita-client-and-import.md) — Tasks 7–9
4. [v1-13-krita-plugin-local-api — Phase 4: Artist actions and release verification](phase-04-editing-and-release.md) — Tasks 10–12

## Cross-Phase Dependencies

- Task 4 requires Tasks 1–3 for admission, pinned scope and verified exports.
- Tasks 5–6 use the authenticated job, scope and replay contracts from Tasks 2–4.
- Task 7 consumes Tasks 1–6 for capability gates and controller routes; Tasks 8–9 use Tasks 2–3 for exact ORA/binding refs and Task 5 for save contracts.
- Task 9 consumes Task 8's real host probe as well as its verified import. Task 10 requires Tasks 4–5 and 7–9 for rerender, save receipts, node identity and host mutation; Task 11 requires Tasks 6–7 and 9–10 for decisions, reference identity and verified host pixel adapter.
- Task 12 requires Tasks 10–11 and all of their prerequisites for end-to-end and release verification.

## Tasks

### Phase 1: Local HTTP and verified reads

- [x] Task 1: Define the authenticated API and server entry point ([details](phase-01-http-and-bindings.md#task-1-define-the-authenticated-api-and-server-entry-point))
- [x] Task 2: Verify structural-to-creative bindings and expose editor reads ([details](phase-01-http-and-bindings.md#task-2-verify-structural-to-creative-bindings-and-expose-editor-reads)) (depends on 1)
- [x] Task 3: Serve verified artifact bytes by scoped identity ([details](phase-01-http-and-bindings.md#task-3-serve-verified-artifact-bytes-by-scoped-identity)) (depends on 1, 2)

### Phase 2: Durable commands and artist save receipts

- [x] Task 4: Reserve and execute scoped jobs with durable progress ([details](phase-02-commands-and-sync.md#task-4-reserve-and-execute-scoped-jobs-with-durable-progress)) (depends on 1, 2, 3)
- [x] Task 5: Commit artist mapping receipts with creative-head CAS ([details](phase-02-commands-and-sync.md#task-5-commit-artist-mapping-receipts-with-creative-head-cas)) (depends on 2, 4)
- [x] Task 6: Connect concept snapshots and human decisions ([details](phase-02-commands-and-sync.md#task-6-connect-concept-snapshots-and-human-decisions)) (depends on 2, 3, 4)

### Phase 3: Krita client, ORA import and working identity

- [x] Task 7: Install the docker and implement the asynchronous client ([details](phase-03-krita-client-and-import.md#task-7-install-the-docker-and-implement-the-asynchronous-client)) (depends on 1, 2, 3, 4, 5, 6)
- [x] Task 8: Verify and open a layered ORA page ([details](phase-03-krita-client-and-import.md#task-8-verify-and-open-a-layered-ora-page)) (depends on 2, 3, 7)
- [x] Task 9: Persist working identity and select panels safely ([details](phase-03-krita-client-and-import.md#task-9-persist-working-identity-and-select-panels-safely)) (depends on 5, 8)

### Phase 4: Artist actions and release verification

- [x] Task 10: Sync working pages and add new draft versions ([details](phase-04-editing-and-release.md#task-10-sync-working-pages-and-add-new-draft-versions)) (depends on 4, 5, 7, 8, 9)
- [x] Task 11: Compare concept candidates and exchange editable references ([details](phase-04-editing-and-release.md#task-11-compare-concept-candidates-and-exchange-editable-references)) (depends on 6, 7, 9, 10)
- [x] Task 12: Package and verify on the selected Krita build ([details](phase-04-editing-and-release.md#task-12-package-and-verify-on-the-selected-krita-build)) (depends on 10, 11)

## Commit Plan

- **Commit 1** (after Tasks 1–3): `feat(api): serve authenticated local editor reads`
- **Commit 2** (after Tasks 4–6): `feat(api): expose durable editor commands and save receipts`
- **Commit 3** (after Tasks 7–9): `feat(krita): install docker and map imported working pages`
- **Commit 4** (after Tasks 10–12): `feat(krita): add safe artist workflows and verify plugin packaging`

Commit checkpoints describe authorized local commits on the existing `main`.

## Definition of Done

- `v1-13-krita-plugin-local-api` documents and tests pinned DTOs/OpenAPI, independent capability negotiation, loopback/session access, workspace scope, and stable conflict responses.
- `v1-13-krita-plugin-local-api` installs via `.desktop` and docker on the recorded Krita 5.2.13 Linux host build; the docker lists project/page/panel/concept metadata and approved references.
- `v1-13-krita-plugin-local-api` opens the verified layered ORA, saves/reopens an artist `.kra`, persists stable working tags and chooses the correct native panel node after rename, or verifies the explicit manual fallback.
- `v1-13-krita-plugin-local-api` requests one scoped panel rerender from a separate Core process, polls real stage progress, and adds the selected generated variant as a new layer while preserving earlier and artist layers. Disconnect, stale revision, dirty file and ambiguous mappings are demonstrated to leave edits recoverable.
- `v1-13-krita-plugin-local-api` provides explicit concept candidate comparison/decision and approved-ref reimport, typed review decisions, and immutable page export. Offline fake-API/Core contract tests, the documented real GUI smoke, packaging, lint, type checks and docs checkpoint pass.

## Follow-up

When implementation is requested, use `/aif-implement @.ai-factory/plans/v1-13-krita-plugin-local-api/index.md` on the existing `main`. Read each linked `v1-13-krita-plugin-local-api` phase in order, update task progress only here, and verify against this definition of done.
