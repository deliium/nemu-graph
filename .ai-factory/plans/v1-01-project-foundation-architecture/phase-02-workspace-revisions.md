# Phase 2: Workspace ownership and revision storage — v1-01-project-foundation-architecture

Plan: [v1-01-project-foundation-architecture](index.md)  
Tasks: 4–6  
Depends on: [Phase 1 — v1-01-project-foundation-architecture](phase-01-installable-core.md), Tasks 1–2.

## Objective

Open a local project through Python ports, validate its JSON, and publish an incremental revision with conflict detection and no writes to artist-owned files.

## Current-Code Evidence

| Path | Evidence | Implication |
|---|---|---|
| `LICENSE` and repository tree | No existing workspace directories, persisted files, migrations, or data model | Establish version 1 from scratch; verify against checked-in example assets introduced here. |
| `src/nemu_graph/errors.py`, `settings.py` | Introduced by Phase 1; typed error codes and explicit workspace root | Reuse error classes; do not introduce a global home directory or a second configuration loader. |

## Files to Change

| Path | Action / responsibility |
|---|---|
| `src/nemu_graph/domain/__init__.py`, `domain/storyboard.py`, `domain/revisions.py` under `src/nemu_graph/` | Create creative schemas and identity/manifest schemas. |
| `src/nemu_graph/repositories/__init__.py`, `repositories/workspace.py`, `repositories/filesystem.py` under `src/nemu_graph/` | Create workspace conventions, JSON serialization and immutable filesystem artifact adapter. |
| `src/nemu_graph/services/__init__.py`, `services/ports.py`, `repositories/sqlite.py` under `src/nemu_graph/` | Create storage ports and SQLite-backed project/revision adapter. |
| `tests/fixtures/example-project/project.json`, `tests/fixtures/example-project/storyboard.json`, `tests/test_storyboard.py`, `tests/test_workspace.py`, `tests/test_revisions.py` | Create a portable example pair and offline regression coverage. |

## Task 4: Specify canonical JSON and IDs

### Intent

Give creative and revision data distinct homes and stable versioned types without making a plugin or DB define the document format.

### Implementation Steps

1. Define strict JSON validation and `extra="forbid"` in Pydantic v2 models. In `domain/storyboard.py`, define `Storyboard(schema_version: Literal[1], title: str, pages: list[Page])`, `Page(id: UUID, panels: list[Panel])`, `Panel(id: UUID, description: str, dialogue: list[str])`. Require nonblank title and description; allow empty page, panel, and dialogue lists; reject duplicate page/panel UUIDs across the document. Preserve list order as creative reading order; edits preserve IDs for unchanged entities. No revision IDs, file paths or raster data in the creative document.
2. In `domain/revisions.py`, define `ProjectDescriptor(schema_version: Literal[1], project_id: UUID, title: str)` with a nonblank title, `ArtifactRef(artifact_id: UUID, kind: Literal["render", "layered", "export"], path: str, sha256: str)`, and `RevisionManifest(schema_version: Literal[1], project_id: UUID, revision_id: UUID, parent_revision_id: UUID | None, storyboard_sha256: str, artifacts: list[ArtifactRef])`. Require lowercase 64-digit hex for hashes; reject duplicate artifact IDs or paths within a manifest and self-parenting. Project title is workspace display metadata; creative title belongs to the storyboard and need not match.
3. Require schema version on read; validate from JSON input without coercing strings into integers. Reject unknown versions explicitly through `InvalidDataError` at storage boundaries; provide no migration before schema v2 exists. Add the actual `project.json` and minimal one-page, one-panel `storyboard.json` fixture with reproducible UUIDs and manga sample text, including non-ASCII dialogue. Do not check in runtime SQLite files or generated outputs.

### Required Interfaces and Contracts

Storyboard JSON owns page/panel structure and text. `project.json` owns project ID; per-revision sidecar manifests own revision IDs, parent linkage, and generated asset references. SQLite stores publication/head state and lookup data. Artist `.kra` files own manual edits; generated references cannot point at them.

### Requirement Evidence

Original Request items 4, 6 and 7, and Architecture line (Pydantic v2/JSON). Tests load the checked-in example instead of relying entirely on synthetic dicts.

### Error Handling and Logging

Model validation raises Pydantic errors internally; repositories map to `InvalidDataError` without embedding raw JSON. Pure domain code emits no logs.

### Tests

`tests/test_storyboard.py`: example validates, version 1 round-trip preserves list order and Unicode, empty drafts validate, unknown/missing version, malformed/duplicated UUIDs, forbidden fields, invalid hashes, duplicate artifact refs and self-parenting fail.

### Acceptance Criteria

`v1-01-project-foundation-architecture` Task 4: A valid portable example round-trips as versioned JSON, and revision/asset metadata has a separate model.

### Verification

`python -m pytest -q tests/test_storyboard.py` — example, schema, and failure-path tests pass.

## Task 5: Establish workspace paths and artifact storage

### Intent

Give local files predictable ownership and keep machine-written output away from artist files.

### Implementation Steps

1. In `repositories/workspace.py`, expose `Workspace(root: Path)` for an explicitly selected project root, `descriptor() -> ProjectDescriptor`, and `initialize(descriptor: ProjectDescriptor) -> None`. Check an existing `project.json` before creating directories: a malformed descriptor raises `InvalidDataError` and a valid but different descriptor raises `InvalidDataError`, both without changes to the workspace. The same descriptor only repairs missing directories. For a new workspace, create directories before publishing `project.json` so a failed create can be retried; use exclusive publication and reread and compare the winner if two initializers race. Reading a descriptor never creates directories; absence is `NotFoundError`.

   | Project-relative path | Owner / usage |
   |---|---|
   | `scripts/`, `knowledge/` | Artist-authored input and references. |
   | `visual-bible/`, `visual-bible/concepts/` | Artist-authored visual reference notes and concept assets. |
   | `storyboard/revisions/<revision_id>/storyboard.json`, `.../manifest.json` | Core-owned immutable creative snapshots and sidecars; only SQLite-published snapshots are visible through the store. |
   | `renders/`, `pages/layered/`, `pages/exported/` | Generated render files, layered SVG/OpenRaster assets, and flattened/exported pages respectively. |
   | `krita/` | Artist-owned working `.kra` files; only create the directory, never write, replace, delete, or sync its contents. |
   | `.nemu/state.sqlite3` | SQLite publication/index state, local to this project. |

2. In `repositories/workspace.py`, implement shared `encode_json(model: BaseModel) -> bytes` with `model_dump(mode="json")`, UTF-8, sorted keys, compact separators, and one final LF; arrays preserve supplied order. Use this encoding for descriptors, storyboard hashes and manifests. Define `publish_exclusive(path: Path, data: bytes) -> None` in the same module for the filesystem and SQLite adapters to call on validated paths. Write a complete private temporary file in the destination directory, close it, then publish exclusively via a same-directory hard link to the final name and remove the temporary file. Report `FileExistsError` to the caller for the relevant comparison or collision handling; map other IO errors to `StorageError`, with no overwrite fallback. Require a local filesystem supporting hard links. This guarantees complete per-file visibility; power-loss recovery and shared/network filesystems are outside the foundation guarantee.
3. Implement `FilesystemArtifactStore` with constructor `__init__(self, workspace: Workspace) -> None`, `put(kind: ArtifactKind, suffix: str, data: bytes) -> ArtifactRef`, and `read(ref: ArtifactRef) -> bytes`, conforming to `ArtifactStore` in Task 6. Generate UUIDs with `uuid4()` and use `<kind directory>/<artifact_id><suffix>`. Suffix allowlists: `render`: `.png`; `layered`: `.svg`, `.ora`; `export`: `.png`, `.pdf`. Store raw file bytes and SHA-256 of those bytes. Read only the canonical name for the ref's kind and ID, check hash, and never accept a caller-supplied absolute or arbitrary path.
4. Treat project root as trusted user selection. For machine-owned paths beneath it, reject absolute input, traversal, platform path separators other than `/`, mismatched generated names, or symlink components; refuse access if resolved path leaves the project root. No new directory is created while reading. This guards mistakes and static symlinks, not adversarial concurrent filesystem changes by a user with write access.

### Required Interfaces and Contracts

`workspace_root` from settings is the default parent for future project selection. Storage is constructed with an explicit project root (an absolute path or one resolved against caller CWD), never inferred from `.env` location. In portable JSON use canonical project-relative POSIX paths and lowercase hyphenated UUIDs. `ArtifactKind` is the literal kind type in `domain/revisions.py`.

### Requirement Evidence

Original Request items 4–6 and ADR local-security requirement. The example descriptor exercises initialization and the workspace matrix; tests exercise generated paths and rejection of `krita/` paths.

### Error Handling and Logging

Missing owned files map to `NotFoundError`, hash or name mismatches to `InvalidDataError`, and other IO failures to `StorageError`. Emit DEBUG `artifact_written` or `artifact_read` with operation; leave safe failure logging to the entry point. Do not log root, paths, bytes or text.

### Tests

`tests/test_workspace.py` initializes from the checked-in descriptor; checks exact directories, idempotence, mismatched and malformed descriptors failing without repairing a deliberately missing directory, artifact read/write and byte hash, invalid suffix, path traversal, static symlink, duplicate publication and mismatch errors. Place a sentinel `.kra` under `krita/`; assert unchanged bytes after init and artifact writes.

### Acceptance Criteria

`v1-01-project-foundation-architecture` Task 5: Generated files are confined to their owned paths; the workspace is portable and manual edits remain intact.

### Verification

`python -m pytest -q tests/test_workspace.py` — workspace and artifact checks pass on the documented local filesystem.

## Task 6: Publish revisions through typed storage ports

### Intent

Provide one application-facing publication boundary for a project, with predictable optimistic concurrency and safe retries.

### Implementation Steps

1. In `services/ports.py`, add synchronous structural protocols. `ArtifactStore` has Task 5 signatures; `ProjectStore` has `descriptor() -> ProjectDescriptor`, `head_revision_id() -> UUID | None`, `load_revision(revision_id: UUID) -> tuple[RevisionManifest, Storyboard]`, and `revision_transaction(expected_head: UUID | None) -> RevisionTransaction`. `RevisionTransaction` exposes `commit(revision_id: UUID, storyboard: Storyboard, artifacts: Sequence[ArtifactRef]) -> RevisionManifest`. Construction of a transaction performs no writes. This is a scoped compare-and-swap operation with one logical revision per commit call, not a generic unit of work.
2. Implement `SQLiteProjectStore.open(workspace: Workspace, artifact_store: ArtifactStore) -> SQLiteProjectStore` in `repositories/sqlite.py`. Require a valid descriptor; create `.nemu/state.sqlite3` on first explicit open for an empty project. Use `PRAGMA user_version = 1`; reject unknown versions and IDs differing from the workspace descriptor. Store project ID plus nullable head in one singleton row; revision rows store `revision_id` primary key and nullable `parent_revision_id`, with foreign keys for parent and head. Use parameterized queries, enable foreign keys on every connection, use a five-second busy timeout and close the fresh connection for each operation. Connect with `isolation_level=None`, explicitly begin write transactions with `BEGIN IMMEDIATE`, and commit or roll back on the same connection. Bootstrap inside that lock, recheck version after acquiring it, and execute schema statements individually rather than using `executescript`, which can commit a pending transaction. If the database is missing/uninitialized but `storyboard/revisions/` contains revision directories, fail closed (`StorageError`); do not create a new history.
3. Under `BEGIN IMMEDIATE`, check whether the requested ID is already published using that same connection. Return the validated stored snapshot's manifest only when parent, canonical storyboard bytes and ordered artifact refs match, regardless of current head. A different payload with the same ID is `RevisionConflictError`. For a new ID, require current head equal to `expected_head` (`None` is valid for the first revision only). Verify each artifact through `ArtifactStore.read()`, compute the canonical storyboard bytes and digest, and build the manifest with that digest, parent and ordered refs. Publish the immutable manifest **first** to bind the complete payload to the ID, then publish `storyboard.json`. Reuse an existing file only when its bytes match exactly; otherwise raise `RevisionConflictError` without replacing either file. Insert the revision row, update head, and commit SQLite last. Use full snapshot JSON; reuse unchanged asset refs and preserve unchanged page/panel IDs.
4. Expose only committed rows in lookup. If publishing stops after the manifest (with or without the storyboard), roll back SQLite; `load_revision` still rejects the unpublished ID. An identical retry may finish publication while the expected head still matches. If head advanced, return conflict; the caller must rebase explicitly and use a new ID, leaving the unpublished files for later recovery tooling. `load_revision` checks storyboard hash and manifest project/revision/parent against the row and descriptor; no automatic fallback to older or corrupted data. No graph checkpoint coupling or cross-filesystem atomicity promise.

### Required Interfaces and Contracts

`repositories` may implement and import `services.ports`; the storage protocols depend on domain and the standard library. Never expose a SQL connection or staging path. The commit sequence is `validate current state → verify artifacts → publish immutable manifest → publish immutable storyboard → insert revision/update head → commit DB`. Commit return is the persisted manifest; head can advance independently after commit.

### Requirement Evidence

Original Request items 5–7 and SQLite architecture requirement; verify first commit, advance, stale writer, retry, interrupted publish, and persisted previous snapshots using the repo's example JSON.

### Error Handling and Logging

Map stale head or ID/payload collision to `RevisionConflictError`, missing revision row to `NotFoundError`, committed missing files/DB busy to `StorageError`, and mismatched digest/IDs/unsupported schema to `InvalidDataError`. Roll back on failure and close connections. Emit INFO `revision_committed` after first successful DB commit, DEBUG `revision_reused` for equivalent replay and `revision_conflict` for rejected writes; include safe project/revision IDs, operation and error code as applicable, never document content.

### Tests

`tests/test_revisions.py` uses a real temporary SQLite workspace and the checked-in example pair: initialize and reopen empty; commit first then child revision reusing an artifact; read both via a reopened store; replay original ID after advancement; reject duplicate ID/different payload and stale head. Use two independently opened stores and a thread barrier to start two writes from the same expected head with distinct IDs; assert one success, one `RevisionConflictError`, one new committed row, and no revision directory for the loser. Inject failures before storyboard publication and before DB commit. In both cases, assert unchanged head and an invisible new ID; reject a same-ID retry with different asset refs and allow the identical retry. Also verify that an unpublished ID cannot be finished after a different revision advances head. Test absent artifact, corrupted committed storyboard, missing DB with existing revision directories, unknown DB version, and the untouched `.kra` sentinel.

### Acceptance Criteria

`v1-01-project-foundation-architecture` Task 6: Local publication is visible only after a successful transaction; conflicts and retries have deterministic outcomes; preceding creative history and manual files are retained.

### Verification

`python -m pytest -q tests/test_storyboard.py tests/test_workspace.py tests/test_revisions.py` — all schema, filesystem and SQLite checks pass without external services.

## Phase Risks and Mitigations

- JSON and SQLite cannot share a transaction; exclusive file publishing followed by SQLite commit allows retry and prevents partial visibility through Core. Preserve orphan files for explicit future recovery tooling.
- Users may assume a directory scan lists published revisions. Document that backups must include JSON and SQLite (close writers while copying), and readers use the store for publication state.

## Phase Completion Checklist

- Tasks 4–6 for `v1-01-project-foundation-architecture` meet their acceptance criteria.
- Run the phase commands and update only the verified tasks in [the plan ledger](index.md#tasks).
