# v1-02-domain-models-project-persistence — Phase 3: Revision publication and offline acceptance

Plan: [v1-02-domain-models-project-persistence](index.md)  
Tasks: 7–9  
Depends on: [v1-02-domain-models-project-persistence Phase 1](phase-01-creative-schema.md), Tasks 1–3; [v1-02-domain-models-project-persistence Phase 2](phase-02-sidecar-contracts.md), Tasks 4–6.

## Objective

Publish and reopen validated v2 project revisions atomically through the existing stores, prove compatibility with a real v1 input and a new two-page example, and document the handoff to later milestones.

## Current-Code Evidence

| Path | Symbols / sections | Why it matters |
|---|---|---|
| `src/nemu_graph/repositories/sqlite.py` | `load_revision`, `_read_snapshot`, `_commit`, `_publish_or_reuse` | SQLite is already the visibility authority; it stores IDs and parent pointers, independent of payload schema. |
| `src/nemu_graph/repositories/workspace.py` | `publish_exclusive`, `owned_path`, `encode_json` | Same-directory file publication and safe path checks already exist. |
| `src/nemu_graph/services/{ports,projects}.py` | `ProjectStore`, `RevisionTransaction`, `inspect_project` | Capture head once; status needs only IDs and counts, not the payload in graph state. |
| `tests/test_revisions.py`, `tests/test_project_workflow.py` | replay, concurrent writers, incomplete publication, graph tests | Regression patterns and evidence that a replay can succeed with a later `expected_head`. |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/domain/revision_bundle.py` | create | `Revision`, `ReviewDecision`, `ProjectRevision`, version pairing and revision validation. |
| `src/nemu_graph/services/{ports,projects}.py` | modify | New typed writer/normalized reader and compatible status over both versions. |
| `src/nemu_graph/repositories/sqlite.py` | modify | Verify/read/publish v2 with existing visibility gate and fix final-path validation. |
| `src/nemu_graph/repositories/workspace.py` | extend | Shared regular-file checks for committed reads and existing destination reuse. |
| `tests/{test_revision_bundle,test_project_persistence,test_project_workflow}.py` | create/extend | Metadata validation, migration and crash/stale checks through the normal storage path. |
| `tests/fixtures/example-project-v2/`, `README.md`, `docs/{architecture,krita-contract,project-format}.md` | create/extend | Two-page fixture, independent schema versions, source, editor and rollout instructions. |

## Task 7: Define revision bundles and compatibility reads

### Intent

Give callers a metadata-only, normalized read API while preserving historical validation and the existing v1 load shape.

### Implementation Steps

1. Create `domain/revision_bundle.py` with `Revision` (`schema_version: Literal[2]`, exact integer; `project_id`, `revision_id`, nullable `parent_revision_id`, `storyboard_sha256`, `assets_sha256`, `editor_map_sha256`, `origin: artist/generated`, ordered `reviews`). `ReviewDecision` has `id`, `reviewer_id`, `target` (tagged `page/panel` with UUID), `decision: approve/request_changes`, optional `note`; enclosing revision is the reviewed snapshot. Reject duplicate decision IDs and repeated reviewer/target pairs, wrong target kinds, unresolved targets, self-parent and any review carried by a generated revision. Keep `DesignApproval` independent.
2. Define `ProjectRevision` as a read result (`manifest: RevisionManifest | Revision`, `project: Project`, `assets: AssetManifest`, `editor_map: EditorMap`). Add `load_project_revision(revision_id) -> ProjectRevision`, and expand `load_revision(revision_id) -> tuple[RevisionManifest, Storyboard] | tuple[Revision, Project]` in `services/ports.py` and `SQLiteProjectStore`. `load_revision` returns the unchanged pair for v1; for v2 return the new pair only after validating the full snapshot. `inspect_project` sums `len(chapter.pages)` for `Project`, retaining the v1 count path, one captured head and unchanged `ProjectStatus`/graph payload. No new CLI or network entrypoint.
3. Refactor SQLite reads into one published-row lookup and version-dispatched snapshot reader. V1 path validates with unchanged manifest/storyboard types and the existing canonical v1 byte comparison; validate stored SHA and IDs before pure v1→v2 migration for `load_project_revision`. Return empty typed v2-shaped `assets` and `editor_map` scoped to those IDs for v1; keep original v1 refs accessible through `manifest.artifacts`, without inventing render metadata.
4. For v2, require canonical bytes and matching raw digests for `storyboard.json`, `assets.json` and `editor-map.json`; require canonical `manifest.json`, exact supported schema forms, v2 pairing, and identity/parent matches with descriptor and SQLite. Validate the creative plus cross-document links on load; historic targets of carried render/page records need not be in the new creative graph, but active editor bindings/reviews must resolve in the read snapshot. Asset bytes are verified at new publication or on explicit blob/artifact read; large media and mutable source/working files are not opened for metadata reads. A corrupt declared child is not silently replaced by an empty manifest or older head.
5. Add `SQLiteProjectStore.open_existing(workspace, artifact_store)` for inspection: resolve the descriptor and existing regular SQLite file, connect using `Path.as_uri()` and `mode=ro`, then check `user_version` and descriptor ID without bootstrapping or `BEGIN IMMEDIATE`. Return an inspection-only store; either write entrypoint on it raises `storage_error`. `open` remains the initializing/write entrypoint for existing callers. Use read-only connections for `head_revision_id` and snapshot lookup on either store, and require an existing DB for normal write connections (`mode=rw`); only explicit bootstrap may create one. Reuse an internal workspace regular-file check after `owned_path` for committed files and existing destination files, before opening them; reject non-regular entries such as directories and FIFOs. Apply the same check on collision retry before reading an existing file.

### Required Interfaces and Contracts

One revision directory contains `manifest.json` and `storyboard.json` plus the two required sidecars for manifest v2; manifest v1 still has only its existing pair. New code reads both. Keep `ProjectDescriptor.schema_version=1`, sidecar schemas at 1 and SQLite `user_version=1`; no DDL changes. Old code cannot read a published v2 head; upgrade readers before first v2 publication and retain a pre-v2 backup for downgrade.

### Requirement Evidence

Original Request 2–3, 7–9; architecture “Publication protocol” and “Version compatibility”; `inspect_project` and current v1 fixture.

### Error Handling and Logging

Unknown/malformed/schema/identity/digest/link errors and unsafe/non-regular file entries are `invalid_data`; missing committed files, disappeared DBs after open, or OS/SQLite read failures are `storage_error`. `open_existing` of an absent DB and lookup of an unpublished revision ID return `not_found`. Map `sqlite3.Error` for queries without passing exception text through. DEBUG `revision_loaded` and `revision_migrated` and WARN `revision_invalid`, with safe IDs, document kind and version/code only.

### Tests

`tests/test_revision_bundle.py` for reviewer/target rules and exact versions. `tests/test_project_persistence.py` for direct and normalized historical load, absent sidecar, bad checksum, unsupported shape, broken SQLite row, and canonical verification. Test that read-only open on an uninitialized workspace creates no DB/file, a valid workspace can be inspected without a writer transaction and rejects publication via that instance, and a missing DB after opening is not recreated. Replace a sidecar with a directory or FIFO on supported platforms and assert `invalid_data` without opening it. `tests/test_project_workflow.py` retains legacy coverage and adds a v2 count with no domain/media objects in state.

### Acceptance Criteria

- `v1-02-domain-models-project-persistence`: a v1 head reads unchanged, a v2 head can be consumed by the status workflow, and a corrupt head fails visibly without rewrite or fallback.

### Verification

`python -m pytest -q tests/test_revision_bundle.py tests/test_project_persistence.py tests/test_project_workflow.py tests/test_revisions.py`.

## Task 8: Publish snapshots through the existing revision check

### Intent

Make storyboard, assets, artist bindings and reviews visible together, preserve deterministic retries, and reject stale writes before publication.

### Implementation Steps

1. Add `commit_project(revision_id: UUID, project: Project, assets: AssetManifest, editor_map: EditorMap, *, origin: RevisionOrigin, reviews: Sequence[ReviewDecision] = ()) -> Revision` through new `ProjectRevisionTransaction` port, implemented by `_SQLiteRevisionTransaction`. Expose it through `project_revision_transaction(expected_head, verifier: ArtifactVerifier)`; bind `ArtifactVerifier` (`verify`, `verify_catalog_blob`) to `FilesystemArtifactStore` in normal assembly/test usage. Keep existing `revision_transaction(...).commit(...)` for v1. Neither port takes a raw destination or writable artist handle.
2. Use Task 3's `validated_for_write` on submitted models before serialization and hash the resulting canonical bytes without regenerating metadata. Use the validated values exclusively for replay comparison, reference checks and publication. Validate matching descriptor/project/sidecar IDs. In the existing `BEGIN IMMEDIATE` critical section, look up supplied ID before checking head: committed replay succeeds only if same version, canonical payload, origin and reviews (v1: ordered artifact refs), irrespective of supplied `expected_head`, and returns stored manifest without changing head or rechecking mutable source/working files. The stored parent remains authoritative. Otherwise reject same-ID replay or stale head. Legacy writes may continue from no head or v1 head; reject creating a v1 child of a v2 head. A new v2 child may use a v1 parent; inherited v1 refs remain in history and are not fabricated into typed catalog entries.
3. For a new v2 child, compare with the parent using the locked connection. The asset catalog is cumulative: inherit all parent's source, catalog, visual-bible and artifact keys with identical values. For each new logical ID start at version 1; any additions must fill successive numbers without gaps. Historical version/asset references remain resolvable through the preserved catalog; check current creative target membership for newly introduced render/page records. Changes append versions, including retirement for visual entries. Reject a changed physical ID/path/hash binding; generated blob IDs cannot be rebound to new versions.
4. For each new `SourceRecord`, reopen the explicit path once through `load_visual_source`; require both the full returned `SourceRecord` and full normalized Character, Location or ConceptBrief to match the submitted new pair (including text, ID/version and digest). For a new record of one of these three kinds that claims its own Markdown source (that kind and entity ID), require a newly introduced matching source pair. Other records can cite inherited source provenance without reparsing. If an edited file has drifted since import, reject the submission rather than silently updating it. Verify new immutable catalog blobs and generated refs via streaming verifier; verify the current mapped ORA even if inherited. Validate editor transition against the committed parent (v1/no parent = empty mapping). For every new or changed working registration, including a changed artist token with the same path, require a safe regular `.kra` already saved by the artist; check through `owned_path` and stat, with no `.kra` reads or writes. Skip checks against unchanged working files.
5. Reuse the existing SQLite transaction/head update and exclusive publication helpers for both versions. Before publication or existing-byte reuse, resolve **each final file** with `owned_path`, including legacy leaves, and check any existing leaf is regular before opening. Publish manifest first (it binds the whole intended content and parent), then storyboard, assets and editor-map in fixed order. Reuse an orphan only when all existing bytes match and expected head still matches. Insert revision row and CAS-update head only after all files are complete. Do not clean up preexisting or orphan files on failure; row invisibility permits an identical retry. Retain the v1 byte encoder after validation. No separate lockfile, mutable root storyboard or independent “latest” sidecar.

### Required Interfaces and Contracts

- Import a legacy document by `decode_project(raw, descriptor)` and publish as a new v2 ID, or load an existing v1 revision as normalized and save a v2 child. Perform no automatic writes during either kind of read. The explicit new publication is the migration boundary.
- Keep documented v1 replay behavior aligned to actual regression coverage: `expected_head` guards initial or orphan publication only. If a database error interrupts publication, readers see the previous committed head or a fully committed new head; retry determines which. Process-level atomic visibility is required on supported local hard-link filesystems; no cross-filesystem or power-loss guarantee.

### Requirement Evidence

Original Request 3, 5–8; `docs/architecture.md` “Publication protocol”; `tests/test_revisions.py` committed replay and fail-injection tests. Extend existing SQL CAS rather than introducing parallel state.

### Error Handling and Logging

`revision_conflict` for stale head, same-ID different bytes, downgrade and orphan payload collisions; `invalid_data` for bad submissions, unsafe storage paths, illegal ownership transitions and digest mismatches; `not_found` for missing staged managed blobs; `storage_error` for filesystem/SQLite failures (including busy at `BEGIN IMMEDIATE`). Preserve SQL rollback. DEBUG classified `revision_validated`/`revision_reused`/`revision_conflict`; INFO `revision_committed`; WARN publication failure with stable code and IDs only.

### Tests

`tests/test_project_persistence.py`: concurrent writers from separate store instances, replay after head advances or a source edit, different origin/sidecar bytes on replay, fault injection after each file boundary and before SQL commit, orphan identical retry versus collision, stale-head rejection, and symlinked preexisting leaf for each filename including legacy. Reject a preexisting non-regular leaf without opening it. With an otherwise valid source hash, reject submitted normalized text that doesn't match the import; reject an unpaired source record and a file changed after import but before publication. Reject a token-only working registration when the file is now missing or a symlink. Assert files/published IDs/head unchanged after rejecting broken refs or artist ownership. Mutate model data after construction (including a nested non-finite render parameter) and verify rejection before publication.

### Acceptance Criteria

- `v1-02-domain-models-project-persistence`: exactly one winner advances a contested head; partially written snapshots remain invisible; a same-payload retry is safe; manual `.kra` content is untouched.

### Verification

`python -m pytest -q tests/test_project_persistence.py tests/test_revisions.py tests/test_workspace.py`.

## Task 9: Prove two-page and historical workspace flows

### Intent

Provide realistic offline acceptance artifacts and enough documentation for later visual-bible and Krita work.

### Implementation Steps

1. Add `tests/fixtures/example-project-v2/{project.json,storyboard.json,assets.json,editor-map.json,README.md}` plus `visual-bible/{character,location,style}.md`. These are authoring inputs, not a published revision directory. Use fixed UUIDs; one chapter, two pages, one scene and beat, one starting scene placement, Japanese dialogue and SFX, two same-row panels on page 1 with stored array left-first but explicit order right-first, and a page 2 with distinct IDs. Include camera and integer geometry, one structured-only visual record, one pinned concept design/approval, an ORA association for both pages, and a working mapping with an artist group/child on page 1. The fixture README explains loading and path/digest substitution for staged test blobs.
2. In `tests/test_project_persistence.py`, copy fixture inputs into `tmp_path`, load editable sources via `load_visual_source`, stage small deterministic byte sentinels via artifact APIs, register a `.kra` sentinel written by the test as an external artist, and bind returned IDs/paths/digests to the fixture metadata (retain stable creative and logical IDs). No checked-in binaries and no `.ora`/`.kra` format parsing or live compatibility claim. Commit, reopen with `open_existing`, compare bytes/hashes and count both pages via the ordinary workflow. Edit the character Markdown and increment its version before reimporting; append the returned pair in an artist child, reopen both revisions, and assert the original normalized text and source digest remain intact while the child's latest character resolves to the edit. Then commit a generated draft with a new ORA; verify the previous snapshot, working map and sentinel are byte-identical and the inherited source records do not require reopening the Markdown. Parameterize invalid references (beat, character, concept pin, panel, ORA) and mapping conflicts to assert rejection and no head change.
3. Exercise historical data with `tests/fixtures/example-project/`: construct a real v1 SQLite state independently via direct v1 DDL and fixture-derived canonical v1 files (do not use the edited commit path to create the compatibility input). Capture its bytes, digest and IDs, normalize, publish new v2 child, reopen both; assert v1 on-disk bytes, IDs, ancestry and SQL version remain intact. Keep existing foundation tests and do not replace the v1 fixture with v2.
4. Route the mandatory docs checkpoint through `/aif-docs`. Update `README.md`, `docs/architecture.md`, `docs/krita-contract.md` and add `docs/project-format.md` with exact versions, file contracts, Markdown import/edit example, deterministic serialization and compatibility, portable path rules, staged blobs/digest-checked reads, artist save/ownership behavior, error categories, `open_existing` vs initializing `open`, migration/backup and read-first rollout. Update future capability example to `[1, 2]` without changing future API major or introducing route behavior. Backup immutable referenced blobs and `.nemu/state.sqlite3` with `storyboard/`; source/`.kra` files require their own backups. Document unknown versions, fail-closed recovery from a known consistent backup and no history reconstruction by directory scan.

### Required Interfaces and Contracts

Test fixtures contain text only; all runtime checks run offline with existing `--disable-socket`. No renderer/composer/editor SDK/API implementation or ORM. The milestone supplies model/storage contracts for `v1-07`, with downstream renderer and import responsibilities explicitly documented.

### Requirement Evidence

Original Request 1–9 and Acceptance; `pyproject.toml` offline test settings; current `tests/fixtures/example-project/` and `docs/krita-contract.md`.

### Error Handling and Logging

Assert stored error category and safe log fields for invalid references, ownership and malformed snapshots. No prompts, source text, raw exceptions, user paths, or revision payloads in logs. Fixtures and docs themselves add no runtime logging.

### Tests

Use the end-to-end fixtures and adversarial cases above; keep all v1 regression, workspace and import-boundary tests enabled. Use the repo’s existing Ruff and mypy settings.

### Acceptance Criteria

- `v1-02-domain-models-project-persistence`: both fixture generations validate offline through the actual storage entrypoints, v2 round trips byte-for-byte, source normalization and pinning are testable, and editor/migration failures cannot advance the head.

### Verification

Using the project's dev environment on Python 3.12 and 3.13: `python -m pytest -q`. On 3.12 also run `python -m ruff check src tests`, `python -m ruff format --check src tests`, `python -m mypy`, and `git diff --check`. Expected: suite and static checks pass, no socket use or live editor/provider requirement.

## Phase Risks and Mitigations

- File visibility can diverge from database state: readers consult SQL first and verify the entire selected snapshot; fault-injection tests exercise each write boundary.
- Reencoding historic data through v2 would break digests: verify preserved v1 bytes using the original serializer before projecting the normalized view.
- A generated update may follow an artist edit: preserve working metadata and keep the editor file outside all Core write paths.

## Phase Completion Checklist

- Tests, docs checkpoint and all three task gates pass; mark only the verified tasks in [the plan index](index.md).
