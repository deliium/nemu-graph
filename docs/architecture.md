# NemuGraph Architecture

## Status

Foundation milestone (`v1-01`). The Core installs and runs offline. Composition,
export, the localhost API, and the Krita plugin are reserved boundaries only.

## Process model

- **Core** is a standalone Python 3.12+ process. It owns configuration, domain
  schemas, local storage, orchestration, generation ports, and future
  composition/export.
- **LangGraph** runs in-process inside Core for explicit, synchronous,
  process-local workflows. There is no autonomous loop, background service,
  graph checkpointer, or server dependency.
- **Krita** is the editor and a separate future client process. It communicates
  over a future authenticated localhost API. Core never imports the Krita SDK or
  Qt bindings, and no canvas UI is built here.
- **Providers** are replaceable adapters behind Core ports. Provider selection
  is explicit; disabled is the default.

## Package boundaries

All project-local imports must follow this table. Same-boundary imports, root
package metadata, and `nemu_graph.errors` / `nemu_graph.logging` are additionally
allowed from runtime modules. `settings` may import `errors`. Imports not listed
are forbidden, are checked with `ast`, and include imports under `TYPE_CHECKING`.

| Boundary under `src/nemu_graph/` | Additional allowed inbound dependencies | Responsibility |
|---|---|---|
| `domain` | none | Creative and revision schemas, no IO |
| `generation` | `domain` | Provider-neutral request/results |
| `services` | `domain`, `generation` | Ports and reusable project use cases |
| `repositories` | `domain`, `services.ports` | Filesystem, SQLite, revision implementation |
| `workflows` | `domain`, `services` | Core-owned orchestration |
| `layout` | `domain` | Future pure page geometry |
| `composition` | `domain`, `layout` | Future deterministic assembly |
| `export` | `domain`, `composition` | Future output conversion |
| `integrations` | `domain`, `generation`, `services.ports`, `settings` | Replaceable external provider adapters |
| `transport` | `settings`, `domain`, `services`, `workflows`, `repositories`, `integrations` | Future local API and dependency assembly |
| `cli.py`, `__main__.py` | `settings`; `__main__` may import `cli` | Installed entry points |

Consequences:

- Domain and storage layers cannot import concrete provider adapters.
- LangGraph belongs in `workflows`; HTTPX belongs in provider `integrations`;
  SQLite belongs in `repositories`; Pydantic schemas and settings stay at typed
  data boundaries.
- No dynamic cross-boundary imports are used.

## Workspace ownership

A workspace is an explicitly selected project root. `NEMU_WORKSPACE_ROOT` is only
a default parent for future project selection; storage never infers a project
from the location of `.env`.

| Project-relative path | Owner / usage |
|---|---|
| `project.json` | Workspace descriptor: schema version, project ID, display title. |
| `scripts/`, `knowledge/` | Artist-authored input and references. |
| `visual-bible/`, `visual-bible/concepts/` | Artist-authored notes and concept assets. |
| `storyboard/revisions/<revision_id>/storyboard.json` | Core-owned immutable creative snapshot. |
| `storyboard/revisions/<revision_id>/manifest.json` | Core-owned sidecar: revision/parent IDs, storyboard digest, ordered asset refs. |
| `renders/` | Generated render files. |
| `pages/layered/` | Generated layered SVG/OpenRaster assets. |
| `pages/exported/` | Generated flattened/exported pages. |
| `krita/` | Artist-owned `.kra` working files. Core only creates the directory. |
| `.nemu/state.sqlite3` | SQLite publication and head state, local to the project. |

### Data ownership

- **Storyboard JSON** owns creative structure: pages, panels, descriptions,
  dialogue, and reading order. It contains no revision IDs, file paths, or raster
  data.
- **Sidecar manifests** own revision identity, parent linkage, storyboard
  checksum, and generated artifact references (ID, kind, canonical path, SHA-256).
- **SQLite** owns publication state, the current head, and revision lookup rows.
  Only rows committed here are visible through the store.
- **`.kra` files** own manual artist edits. Generated references cannot point at
  them.

Canonical JSON is UTF-8, sorted-key, compact, and newline-terminated. Manifest
artifact refs are ordered; list order is meaningful.

## Publication protocol

A revision transaction is a scoped compare-and-swap, not a generic unit of work:

```
validate current state
  -> verify artifacts through ArtifactStore.read()
  -> publish immutable manifest.json
  -> publish immutable storyboard.json
  -> insert revision row and update head under BEGIN IMMEDIATE
  -> commit SQLite
```

- The expected head must match the current head. A stale writer receives
  `revision_conflict`.
- The manifest is published first so the ID is never bound to an incomplete
  payload.
- Files are published exclusively with a same-directory temporary file and a
  hard link. Existing files are reused only when their bytes match exactly.
- JSON and SQLite cannot share a transaction. A failure after file publication
  rolls back SQLite; the revision remains invisible because no row exists.
  Orphan files are retained for future explicit recovery tooling.
- An identical retry may finish publication while the expected head still
  matches. If another revision advanced the head, the caller must rebase and use
  a new ID.
- Replaying an already committed ID returns the stored manifest only when
  parent, canonical storyboard bytes, and ordered artifact refs match. A
  different payload with the same ID is a conflict.
- There is no automatic fallback to older or corrupted data, and no
  cross-filesystem atomicity promise.

### Local filesystem assumptions

The foundation guarantees complete per-file visibility on a local filesystem
that supports hard links. Power-loss recovery, shared/network filesystems, and
concurrent adversarial filesystem changes are out of scope. Core-owned paths
(including `project.json`, `.nemu/state.sqlite3`, revision snapshots, and
generated assets) reject absolute input, traversal, non-POSIX separators,
non-canonical spellings, and static symlink components. Artist-owned
directories such as `scripts/` and `krita/` may be symlinked by the artist.

### Backup procedure

Back up both `storyboard/` and `.nemu/state.sqlite3`. Close all writers while
copying, or snapshot the whole project directory atomically. A directory scan of
`storyboard/revisions/` alone is not a publication listing; readers must use the
store.

## Version compatibility

Package version, storyboard JSON schema version, revision manifest schema
version, SQLite `user_version`, and the future localhost API major are
independent.

- Python: `>=3.12`; tested on 3.12 and 3.13. Newer interpreters are eligible by
  metadata but are not claimed as tested.
- SQLite: `>=3.35` in tested environments; only basic transactions, constraints,
  PRAGMAs, and SQLite features available in that version are used.
- JSON schemas: version 1 only. Unknown or missing versions are rejected; no
  migration exists before schema v2.
- SQLite: `user_version = 1`; unknown versions are rejected.
- Future HTTP API: major 1; additive fields tolerated; breaking changes require
  `/v2`. Clients check the major before use.

## Reserved deterministic composition invariants

Future layout/composition/export code must obey these rules:

- Layout uses integer pixel coordinates, positive page dimensions, and explicit
  back-to-front layer order.
- Identical persisted layout/asset inputs under the same composer version yield
  byte-identical SVG and OpenRaster output. Element/entry order and IDs are
  stable; ZIP timestamps and metadata are normalized; compression settings are
  fixed.
- Only persisted image inputs are used. There is no random state, wall clock, or
  provider call inside composition.
- SVG carries no scripts or external references. OpenRaster is a separate
  generated layered asset.
- Krita imports generated layers into a separately saved `.kra`. Rerender/export
  creates a new artifact ID and never mutates a working file.
- A future golden-bytes test will cover both formats. No renderer or composer is
  implemented in `v1-01`.

## Error mapping

Stable Core error codes: `invalid_config`, `invalid_data`, `not_found`,
`revision_conflict`, `storage_error`, `provider_unavailable`,
`provider_response`. Messages are sanitized; user-controlled values, secrets,
document content, URLs, and raw exception text are not forwarded.

Future localhost logging is limited to route template, status, elapsed time, and
non-secret IDs. Tokens, query strings, paths, and payload contents are excluded.

See [ADR 0001](adr/0001-standalone-core.md) and the
[future Krita contract](krita-contract.md).
