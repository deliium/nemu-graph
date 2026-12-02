# v1-13-krita-plugin-local-api — Phase 1: Local HTTP and verified reads

Plan: [v1-13-krita-plugin-local-api](index.md)  
Tasks: 1–3  
Depends on: v1-02, v1-03, v1-07, v1-09, v1-11; no earlier phase.

## Objective

An explicitly opened workspace serves authenticated, typed, immutable reads; its layout/export IDs cannot be confused with creative IDs.

## Current-Code Evidence

| Path | Symbols | Use |
|---|---|---|
| `docs/krita-contract.md` | API v1, Security controls, Layered page export import | Preserve the read-only baseline and exact download rules. |
| `src/nemu_graph/repositories/sqlite.py`, `repositories/filesystem.py` | `SQLiteProjectStore.open_existing`, `load_project_revision`, `FilesystemArtifactStore.read` | Existing verified, read-only sources. |
| `src/nemu_graph/repositories/page_exports.py`, `repositories/structural_exports.py` | `PageExportRepository.read_verified/read_page_map/read_member`, `StructuralExportRepository.read_manifest/read_page_layout` | Verify independently addressed exports and geometry. |
| `src/nemu_graph/transport/workflow_runtime.py` | `read_concept_package`, `read_concept_media` | Resolve exact review and sheet refs; no path dispatch. |

## Files to Change

| Path | Action | Responsibility |
|---|---|---|
| `src/nemu_graph/transport/local_api.py`, `local_api_models.py`, `local_api_reads.py` (same directory) | Create | HTTP/session assembly, strict DTOs and read projections. |
| `src/nemu_graph/repositories/editor_bindings.py` | Create | Load and verify operator-pinned structural/creative bindings. |
| `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/cli.py` | Modify | Thin `nemu serve` CLI via the existing facade. |
| `src/nemu_graph/repositories/filesystem.py`, `src/nemu_graph/repositories/page_exports.py` | Modify | Shared bounded artifact reads for the HTTP projections. |
| `src/nemu_graph/repositories/workflow_sqlite.py`, `src/nemu_graph/repositories/revision_reviews.py`, `src/nemu_graph/workflows/checkpoints.py`, `src/nemu_graph/transport/workflow_runtime.py` | Modify | Existing-storage-only review listing and read-only checkpoint projection. |
| `docs/openapi/krita-local-v1.json`, `tests/test_local_api_contract.py`, `tests/test_local_api_reads.py` | Create | Reproducible schema and offline contracts. |

## Task 1: Define the authenticated API and server entry point

### Intent
Start a private Core process with one explicit project and a documented, negotiated contract.

### Implementation Steps
1. Add `nemu serve --project-root ROOT [--port 8765] [--commands --reviewer-id UUID] [--bindings-file RELATIVE_JSON]`; allow port `0` for local assignment. Bind literal IPv4 `127.0.0.1`, no host flag. Check the project read-only before listening. In command mode require one operator-provisioned local identity; derive actor from that session and reject reviewer overrides.
2. Use stdlib HTTP server in `local_api.py`, with bounded connection/request concurrency, read deadlines, and separate single command-execution admission so status has capacity while a command runs. Factor HTTP request validation/response dispatch into a socket-free callable. Reject incorrect or repeated Host headers, any Origin, missing/duplicate/invalid Authorization, duplicate or invalid lengths, transfer encoding, oversize inputs, and unknown query keys; close malformed connections. No redirects, CORS, or unauthenticated routes. Sanitize default server access/error handling.
3. Generate a new 256-bit bearer per launch, constant-time compare, display separately via explicit startup terminal output (not logger or command-line arguments); no token file or recovery route. Require exact `127.0.0.1:<actual_port>` Host. Connect UI by manually supplying port, token and workspace root; never return the local root over HTTP.
4. Use strict Pydantic request schemas, response models, and a single route table for routing and reproducible OpenAPI 3.1 (`nemu serve --print-openapi` as a mutually exclusive offline mode; `docs/openapi/krita-local-v1.json` checked in). Derive model schemas and reference them from registered operations. Use fixed JSON errors and authenticated `GET /v1/openapi.json`. Negotiate on `/v1/capabilities` using legacy fields plus `extensions: {"editor_reads": 1, "editor_commands": 1}` with `editor_commands` omitted for read-only mode. Ignore additive response fields; incompatible major or extension version disables dependent actions before any write/download.
5. Configure `nemu_graph.logging.configure_logging` in the CLI before serving. Map the static route template to existing allowlisted `operation`, response status to `status`, and elapsed time to `duration_ms`. The HTTP adapter owns one request-completion event; CLI startup errors remain separate. Keep the token announcement off the JSON Lines stream and test the captured output of the CLI entry point.

### Required Interfaces and Contracts
- Base `/v1`; error body `{"error":{"code":"..."}}`; preserve `400 invalid_data`, `401 unauthorized`, `404 not_found`, `500 storage_error`; add `403 forbidden`, `409 revision_conflict|workflow_conflict|workflow_busy|mapping_conflict`, `413 invalid_data`, `415 invalid_data`, and `503 service_unavailable`. No raw validation or downstream exception messages. Only the negotiated command routes mutate.
- JSON body cap 256 KiB, snapshot PNG cap 16 MiB, single artifact cap 128 MiB; bound URI (4 KiB), list pages (max 100 per call) and admitted requests (8 total, 1 execution). Reject unsupported capability or method before touching workspace state. Set `Cache-Control: no-store` on HTTP responses.

### Requirement Evidence
Original Request items 1–2; `docs/krita-contract.md` API v1 and Security controls; index R1/R2.

### Error Handling and Logging
DEBUG route template and duration, INFO start/stop (no token, path or URL), WARN fixed reject code/status, ERROR fixed storage failure. Never log headers, query, exception text, or bodies; only allowlisted IDs. Session credential is local operator output, not an application log event.

### Tests
`tests/test_local_api_contract.py`: socket-free dispatch table tests for valid auth, Host and Origin rules, encoding/length limits, malformed IDs, read-only/negotiated sessions, OpenAPI exact regeneration, error envelope, and captured log redaction.

### Acceptance Criteria
`v1-13-krita-plugin-local-api` preserves the original v1 response keys and allows commands only through a separately enabled negotiated extension.

### Verification
`python -m pytest tests/test_local_api_contract.py tests/test_boundaries.py`; schema generation matches the checked-in JSON and import boundaries pass.

## Task 2: Verify structural-to-creative bindings and expose editor reads

### Intent
Expose exact revision and layout snapshots with enough metadata for human selection and guarded writes.

### Implementation Steps
1. Define `EditorBindingsV1` as a Core-operator-authored workspace-contained JSON document (`schema_version`, `project_id`, `creative_revision_id`, chapter rows each with `chapter_id`, `structural_manifest_id`, `page_rows[{creative_page_id,structural_page_id,initial_export_id?,panel_rows[{creative_panel_id,structural_panel_id}]}]`). Verify all refs against the canonical storyboard and structural manifest, including exact chapter, project, base revision, layout hashes, ownership and unique/exhaustive page and panel pairing for every bound page. If supplied, verify `initial_export_id` against the exact structural page and revision/layout pins through `PageExportRepository`. Reject duplicate, missing or cross-page IDs; never pair ordinals, names, or positions. Omitted pages are readable but unbound; no rerender/sync/managed import for them. Hash canonical bindings and freeze for the server session. Changing bindings requires operator validation and restart.
2. Add authenticated editor GET collection and detail routes; use `/v1/projects/{project_id}` as `P`. `GET /v1/projects` lists only this workspace and current `head_revision_id`; `GET P/revisions/{revision_id}/pages`, `.../pages/{page_id}`, `.../pages/{page_id}/panels`, `.../pages/{page_id}/panels/{panel_id}` serve creative IDs in stored reading order, chapter ID, brief/layout metadata, verified structural refs when bound, and existing working revision/relative mapping if present. Project and historical data are loaded once per request, with an independently captured head labeled as current; no silent head fallback.
3. `GET P/revisions/{revision_id}/visual-bible` lists exact entry refs, approval metadata and sheet descriptors from pinned verified catalog data; `GET .../visual-bible/media/{blob_id}` serves only approved referenced PNGs scoped to that revision. `GET P/concept-runs/{run_id}/rounds/{round}` projects `ConceptBoardExchangeV1` and `GET .../media/{asset_id}/{version}` serves exact snapshot bytes. UI lists reviews through `GET P/concept-runs?chapter_id=...` and `GET P/review-runs?chapter_id=...`: query narrow, read-only registered workflow/review projections; exclude runs outside the selected chapter. `GET P/review-runs/{run_id}` exposes active round, target, preconditions/decision ref and verified preview member descriptors. Never label the current fixture JSON preview member as PNG; omit unsupported image descriptors, expose status/decision, and show error/placeholder for unavailable preview.
4. Resolve the structural baseline in one shared context resolver in `local_api_reads.py`. Exact pinned revision is valid; the current head is also valid if it descends from that baseline exclusively through artist revisions with identical canonical storyboard bytes, equivalent full assets (normalize only `revision_id`), no human decisions, and unchanged validated structural/layout pins. Verify every hop via the existing project reader, with a bounded walk that fails closed at the limit. Return `requested_revision_id`, `structural_base_revision_id`, `current_head_revision_id` and compatibility separately. A historical baseline can still be browsed and opened explicitly as historical; mutations require a compatible current head. Non-editor drift, missing lineage and changed bindings cannot be mistaken for an unconfigured page. Tasks 4–5 call this same resolver; native decision preconditions always require the exact current head.
5. Split immutable candidate/package lookup from active gate lookup. Do not reuse the CLI `read_concept_package`'s implicit `open_workflow_service().status` enrichment or incremental `review_status`'s writable checkpoint opener. Add an existing-storage-only repository context using `mode=ro`, short busy timeout and query-only SQLite connection. Use official `SqliteSaver` reads via a narrow read-only subclass in `workflows/checkpoints.py` that overrides `setup` to skip DDL/WAL initialization on this connection; do not deserialize checkpoint tables directly. SQLite may manage transient WAL/SHM sidecars for an already initialized database; the read path never creates the checkpoint database, applies schema, writes checkpoint rows, or acquires the workflow invocation gate. Reuse existing state projections to bind exact interrupt, candidate, round and expected head. Validate against persisted run/decision records; recheck through native mutation paths. If required checkpoint state is busy or unavailable, preserve list/history and return `decision_gate: unavailable` with no interrupt ID; distinguish from `closed` and surface corruption with a fixed error. Do not guess an active gate from a candidate package alone.
6. Responses include explicit artifact locators, `{media_type, sha256, size_bytes}`, plus semantic IDs and versions. Page/panel lists paginate by stable ordinal scoped to the exact selected revision, reviews via stable run-ID cursor (share only session workspace); `next_cursor` is null at end. Details never expose prompts, provider payloads, raw paths to immutable bytes, or checkpoints.

### Required Interfaces and Contracts
- `PageContext` = project/chapter/head/creative page ID + optional structural manifest/page IDs, layout SHA and bindings digest; `PanelContext` adds owned creative/structural panel refs. Page detail includes `initial_export_id` when configured. `WorkingRef` uses existing `WorkingDocument` projection; relative `krita/` paths are metadata only. No HTTP endpoint reads file bytes selected by a caller-supplied path.
- Read-only and v1 migration paths remain historical; commands require v2 and verified ownership. Review IDs and interrupt IDs stay distinct. A stale concept package is reviewable history only.

### Requirement Evidence
Original Request items 1, 5 and 7; `docs/project-format.md` Creative document / Editor map; `docs/krita-contract.md` Concept-board exchange / v1-11; index R2/R3/R9.

### Error Handling and Logging
Missing or cross-project data is 404, invalid operator mapping fails startup, corrupt verified data fails closed. DEBUG entity resolution and WARN fixed mapping/storage code; no artifact paths, sheet descriptions, or document text in logs.

### Tests
`tests/test_local_api_reads.py` uses `tests/fixtures/example-project-v2/`, existing structural export fixture workflow and explicit bindings with different creative and structural IDs, including reversed list order, unbound/historical views, cross-project/cross-page/duplicate mapping and incompatible baseline. Read the current page after a real editor-only descendant and a genuine creative change; assert distinct response contexts. Reuse concept/review fixtures and assert exact active/closed/unavailable gate and sheet version, including busy/missing checkpoints, active gates after a fresh Core process, no missing runtime database initialized by GET, and no logical row changes.

### Acceptance Criteria
`v1-13-krita-plugin-local-api` lists the selected project, pages, panels, approved Visual Bible, and exact review candidates without guessing IDs.

### Verification
`python -m pytest tests/test_local_api_reads.py tests/test_project_persistence.py tests/test_concept_acceptance.py tests/test_structural_nemu_cli.py`; published and mismatched fixture cases have distinct outcomes.

## Task 3: Serve verified artifact bytes by scoped identity

### Intent
Make initial ORA, concept PNG, render output and export downloads safe and independently verifiable.

### Implementation Steps
1. Preserve `GET P/revisions/{revision_id}/layered-artifacts` and `.../layered-artifacts/{artifact_id}`: list legacy revision-manifest layered entries in manifest order. For v2 project layered assets in `assets.pages` order using the nested `PageArtifact.artifact.artifact_id` (`ArtifactRef`), never the catalog record `PageArtifact.id`. Classify media types from the verified artifact's allowed ORA/SVG kind/path rules; allow only one verified reference per API ID. If source data contains duplicate IDs, accept identical references once at first occurrence; fail closed on conflicting references. Preserve the legacy JSON field names and route behavior; new descriptors can add fields.
2. `GET P/exports/{export_id}` returns verified page export manifest projection; `GET .../pages/{structural_page_id}/members/{kind}` allows only `ora|layers|text|png|pdf` present on the exact page. Use `read_verified` then `read_member`; reject incomplete, swapped, or corrupted results. Keep separate addresses for creative and derived artifacts.
3. All binary/document member responses preverify length/digest and use fixed `Content-Type`, `Content-Length`, and digest metadata. Where preexisting repository readers load whole files, add an optional byte cap at the verifier/repository boundary and read at most cap + 1 from the checked regular file; apply before any full-manifest member verification. Reuse `owned_path`; reject symlinks/nonregular entries and use no-follow final opens on the release target. Implement approved concept media via existing readers, and reserve exact draft/member locators for Phase 2. Client only follows registered route templates and never follows links to another origin.

### Required Interfaces and Contracts
- `ArtifactDescriptor` includes typed route identity, media type, positive byte count and lowercase SHA-256. ORA and layer map are paired by export/page and `ora_sha256`; no generic download-by-path or raw workspace endpoint.

### Requirement Evidence
Original Request items 1–2 and 5; `docs/krita-contract.md` layered bytes and ORA import; index R1/R3.

### Error Handling and Logging
Unknown or inaccessible IDs return 404; malformed IDs 400; failed verification returns 500 before response body delivery. DEBUG template/status and exact safe IDs; WARN corrupt artifact code with no path or bytes.

### Tests
`tests/test_local_api_reads.py`: existing page-3 ORA/layers/text plus swapped IDs/hash/media, legacy read-through IDs and ordered v2 nested IDs intentionally different from catalog IDs, duplicate-identical vs conflicting references, out-of-manifest refs, symlink fixture and byte bounds. Assert API does not modify source workspace on read.

### Acceptance Criteria
`v1-13-krita-plugin-local-api` delivers only verified bytes identified by an exact, authorized manifest entry.

### Verification
`python -m pytest tests/test_local_api_reads.py tests/test_page_export_store.py tests/test_page_export_cli.py`; fixture output remains byte-identical.

## Phase Risks and Mitigations

- **Read-only contract drift:** Keep previous routes stable and capture extensions in OpenAPI and compatibility tests.
- **Identity bridges can lie if inferred:** Require explicit operator pairing and reject unbound managed operations.

## Phase Completion Checklist

- Tasks 1–3 pass their acceptance and verification; update their progress only in `index.md`.
