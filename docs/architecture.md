[Back to README](../README.md) · [Workflow Runtime →](workflow-runtime.md)

# NemuGraph Architecture

## Status

Panorama through structural composition (`v1-09`). The Core installs, runs
offline, publishes versioned v2 creative snapshots with visual-bible/asset and
editor-map sidecars, executes durable checkpointed chapter runs, and derives
deterministic structural SVG page layouts from completed panel direction.
Layered media export, the localhost API, and the Krita plugin remain reserved
boundaries.

## Process model

- **Core** is a standalone Python 3.12+ process. It owns configuration, domain
  schemas, local storage, orchestration, generation ports, and future
  composition/export.
- **LangGraph** runs in-process inside Core for explicit, synchronous workflows.
  A read-only project-status graph stays ephemeral and checkpoint-free. Chapter
  runs use the official SQLite saver for durable threads, interrupts, and crash
  recovery. There is no autonomous loop, background service, or server
  dependency.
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
| `repositories` | `domain`, `services.ports`, `services.workflow_effects` | Filesystem, SQLite, revision, and workflow-runtime implementation |
| `workflows` | `domain`, `services` | Core-owned orchestration |
| `layout` | `domain` | Pure structural input projection, integer templates, validation |
| `composition` | `domain`, `layout` | Deterministic structural SVG assembly and bounded RGBA page raster assembly |
| `export` | `domain`, `composition` | Deterministic OpenRaster, PNG, and PDF encoders |
| `integrations` | `domain`, `generation`, `services.ports`, `settings` | Replaceable external provider adapters |
| `transport` | `settings`, `domain`, `generation`, `services`, `workflows`, `repositories`, `integrations`, `layout`, `composition`, `export` | In-process dependency assembly; future local API |
| `cli.py`, `__main__.py` | `settings`; `cli.py` may import `transport.workflow_runtime`; `__main__` may import `cli` | Installed entry points |

Consequences:

- Domain and storage layers cannot import concrete provider adapters.
- LangGraph belongs in `workflows`; HTTPX belongs in provider `integrations`;
  SQLite belongs in `repositories`; Pydantic schemas and settings stay at typed
  data boundaries.
- `repositories` may import only the transport-neutral `services.workflow_effects`
  contract in addition to `services.ports`; graph definitions never import
  repositories, renderers, or providers.
- `cli.py` may import `transport.workflow_runtime` for assembly and DTO
  re-exports. Provider settings are resolved only for an invocation that can
  dispatch a structured stage; status, usage, and completed replay stay
  provider-free.
- `transport` additionally imports `generation` because it is the composition
  root for the structured-generation gateway and its typed stage schemas.
- `transport` imports `layout`, `composition`, and `export` only to assemble the
  structural Nemu and layered page exports. `layout`, `composition`, and `export`
  never import repositories, providers, editors, or workflow schedulers.
- Optional Pillow/fontTools codecs are imported lazily inside the page-export
  execution path; a base install can still import the CLI and every pure module.
  Layered export is derived: it reads published structural pages and verified
  render drafts, writes only content-addressed page members, and never opens a
  `.kra` file or mutates `editor-map.json`.
- No dynamic cross-boundary imports are used.

## Workspace ownership

A workspace is an explicitly selected project root. `NEMU_WORKSPACE_ROOT` is only
a default parent for future project selection; storage never infers a project
from the location of `.env`.

| Project-relative path | Owner / usage |
|---|---|
| `project.json` | Workspace descriptor: schema version, project ID, display title. |
| `scripts/`, `knowledge/` | Artist-authored input and references. |
| `visual-bible/`, `visual-bible/concepts/` | Artist-authored notes, explicit Markdown sources, and concept assets. |
| `storyboard/revisions/<revision_id>/storyboard.json` | Core-owned immutable creative snapshot. |
| `storyboard/revisions/<revision_id>/manifest.json` | Core-owned sidecar: revision/parent IDs, storyboard digest, ordered asset refs (v1) or revision identity/origin/reviews and three sidecar digests (v2). |
| `storyboard/revisions/<revision_id>/assets.json` | Core-owned v2 sidecar: normalized sources, visual-bible catalog, immutable artifact metadata. |
| `storyboard/revisions/<revision_id>/editor-map.json` | Core-owned v2 sidecar: ORA and artist working-document associations, tagged layer/group bindings. |
| `renders/` | Generated render files. |
| `pages/layered/` | Generated layered SVG/OpenRaster assets. |
| `pages/exported/` | Generated flattened/exported pages. |
| `krita/` | Artist-owned `.kra` working files. Core only creates the directory and never reads or writes file bytes. |
| `.nemu/assets/` | Immutable generated reference/concept blobs addressed by blob ID plus digest. |
| `.nemu/state.sqlite3` | SQLite publication and head state, local to the project. |
| `.nemu/workflow-gate.sqlite3` | Per-project workflow write gate; stores no progress. |
| `.nemu/workflow-effects.sqlite3` | Immutable run inputs and committed effect receipts/artifacts. |
| `.nemu/workflow-checkpoints.sqlite3` | LangGraph saver threads, pending tasks, and interrupts. |

### Data ownership

- **Storyboard JSON** owns creative structure: chapters, scenes, beats, pages,
  panels, descriptions/intent, camera direction, geometry, dialogue, SFX, and
  explicit panel reading order. It contains no revision IDs, file paths, prompts,
  media bytes, or raster data.
- **V2 sidecars** own revision identity, parent linkage, origin, reviews,
  normalized source provenance, the visual-bible catalog, ordered immutable
  artifact references (ID, kind, canonical path, SHA-256), and explicit
  ORA/`.kra`/layer associations. A mapping is data, not a convention that layer
  names encode panel IDs.
- **SQLite** owns publication state, the current head, and revision lookup rows.
  Only rows committed here are visible through the store.
- **`.kra` files** own manual artist edits and are never read or written by Core.
  Generated references cannot point at them.

Canonical JSON is UTF-8, sorted-key, compact, and newline-terminated. Manifest
artifact refs and semantic arrays are ordered; list order is meaningful.

## Publication protocol

A revision transaction is a scoped compare-and-swap, not a generic unit of work:

```
validate current state
  -> verify artifacts through the injected verifier
  -> publish immutable manifest.json
  -> publish immutable storyboard.json
  -> publish assets.json and editor-map.json (v2 only)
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
  matches. Replaying an already committed ID returns the stored manifest only
  when version, canonical payload, origin, and reviews match (v1: ordered
  artifact refs). The stored parent remains authoritative, so a committed replay
  succeeds even when the caller supplies a later or absent `expected_head`; the
  supplied head guards only initial or orphan publication. If another revision
  advanced the head before the publication became visible, the caller must
  rebase and use a new ID.
- There is no automatic fallback to older or corrupted data, and no
  cross-filesystem atomicity promise.

### Read paths

`SQLiteProjectStore.open` is the initializing/write entrypoint: it creates the
database only when no publication history exists. `open_existing` opens the
descriptor and an existing regular database read-only, never bootstraps, and
returns an inspection-only store whose write entrypoints fail with
`storage_error`. Reads dispatch on the manifest version, require canonical bytes
and matching digests for v2, validate all sidecar links, and never fall back to
an older head or an empty sidecar.

### Local filesystem assumptions

The foundation guarantees complete per-file visibility on a local filesystem
that supports hard links. Power-loss recovery, shared/network filesystems, and
concurrent adversarial filesystem changes are out of scope. Core-owned paths
(including `project.json`, `.nemu/state.sqlite3`, revision snapshots, and
generated assets) reject absolute input, traversal, non-POSIX separators,
non-canonical spellings, and static symlink components. Artist-owned
directories such as `scripts/` and `krita/` may be symlinked by the artist.

### Backup procedure

Back up both `storyboard/` and `.nemu/state.sqlite3`. For durable chapter runs,
also include `.nemu/workflow-gate.sqlite3`, `.nemu/workflow-effects.sqlite3`, and
`.nemu/workflow-checkpoints.sqlite3` with any WAL/SHM state. Close all writers
while copying, or snapshot the whole project directory atomically. A directory
scan of `storyboard/revisions/` alone is not a publication listing; readers must
use the store.

## Durable chapter workflow runtime

`StateGraph` exclusively decides chapter-run scheduling. The compiled graph
receives injected ports and offline producers; it never imports SQLite,
renderers, or providers. One project-scoped run UUID is the saver `thread_id`.

- Checkpoint state pins project/chapter/revision IDs and carries only selectors,
  stage status, stable artifact pointers, bounded warnings, a retry budget, and
  a safe terminal outcome. Business payloads stay in
  `.nemu/workflow-effects.sqlite3`.
- Effects use deterministic task keys derived from pinned identity, selectors,
  the storyboard digest, and ordered upstream artifact digests. A committed
  receipt is returned on replay; a producer is not invoked again.
- Optional concept approval is a single `interrupt()`. The node performs no
  side-effecting work before it. An active interrupt requires an
  interrupt-ID-targeted decision; pending non-interrupt work requires an explicit
  continuation. Terminal, stale, and duplicate attempts are refused.
- `structural` mode skips concept/approval when unselected and always skips
  render. `comfyui` mode runs an offline visual stub. Neither mode dispatches an
  external backend.
- Chapter-run invocation and inspection run inside
  `langsmith.tracing_context(enabled=False)`; inherited remote tracing is ignored
  while local stderr events remain.
- Missing checkpoints with surviving receipts fail closed. Unsupported saver or
  effect schemas and invalid database identities also fail closed.

See [Durable Workflow Runtime](workflow-runtime.md) for commands, diagrams, the
mode matrix, and recovery procedures.

## Version compatibility

Package version, storyboard JSON schema version, revision manifest schema
version, SQLite `user_version`, and the future localhost API major are
independent.

- Python: `>=3.12`; tested on 3.12 and 3.13. Newer interpreters are eligible by
  metadata but are not claimed as tested.
- SQLite: `>=3.35` in tested environments; only basic transactions, constraints,
  PRAGMAs, and SQLite features available in that version are used.
- JSON schemas: creative documents support v1 (read-only, migrated in memory)
  and v2 (canonical). V2 revision manifests and both v2 sidecars are schema v1.
  Unknown or missing versions are rejected; future breaking shapes require a new
  explicit version, a pure sequential migration with validated inputs, and a
  reader-first rollout. V1 bytes are never rewritten on read.
- SQLite: `user_version = 1`; unknown versions are rejected.
- Workflow runtime: effect storage `user_version = 4` (older `1`–`3` remain
  readable and migrate additively on the next write) and checkpoint storage
  `application_id = 0x4E475743`; unknown identities or versions fail closed.
  LangGraph and its official SQLite saver are direct pinned dependencies.
- Future HTTP API: major 1; additive fields tolerated; breaking changes require
  `/v2`. Clients check the major before use.

## Deterministic composition invariants

Structural layout/composition and future layered export obey these rules:

- Layout uses integer pixel coordinates, positive page dimensions, and explicit
  back-to-front layer order. The structural engine is documented in
  [Structural Nemu](structural-nemu.md).
- Identical persisted layout/asset inputs under the same composer version yield
  byte-identical SVG and OpenRaster output. Element/entry order and IDs are
  stable; ZIP timestamps and metadata are normalized; compression settings are
  fixed.
- Only persisted inputs are used. There is no random state, wall clock, or
  provider call inside composition.
- SVG carries no scripts or external references. Structural SVG is a preview
  product; OpenRaster remains a separate future generated layered asset.
- Structural exports live under Core-owned
  `pages/exported/structural-nemu/` and are addressed by content digests. They
  are not creative revisions and never reuse or mutate an editable `.kra`.
- Krita imports future generated layers into a separately saved `.kra`.
  Rerender/export creates a new artifact ID and never mutates a working file.
- Golden-byte tests cover structural SVG today. No unified renderer, layer
  composer, or `.kra` writer ships in this milestone.

## Error mapping

Stable Core error codes: `invalid_config`, `invalid_data`, `not_found`,
`revision_conflict`, `storage_error`, `provider_unavailable`,
`provider_response`, `provider_auth`, `provider_rate_limited`,
`provider_rejected`, `provider_deadline`, `provider_cancelled`,
`provider_ambiguous`, `structured_output_invalid`,
`structured_output_exhausted`, `generation_input_too_large`,
`generation_not_configured`, `workflow_busy`, `workflow_conflict`, and
`workflow_interrupted`. Messages are sanitized; user-controlled values, secrets,
document content, URLs, and raw exception text are not forwarded.

Future localhost logging is limited to route template, status, elapsed time, and
non-secret IDs. Tokens, query strings, paths, and payload contents are excluded.

See [ADR 0001](adr/0001-standalone-core.md) and the
[future Krita contract](krita-contract.md).

## See Also

- [Project Format and Compatibility](project-format.md) — exact on-disk schemas,
  migration, paths, and ownership.
- [Durable Workflow Runtime](workflow-runtime.md) — chapter runs, effects,
  approval, and crash recovery.
- [Future Krita and Localhost Contract](krita-contract.md) — editor boundary and
  mapping sidecar.
- [ADR 0001: standalone Core](adr/0001-standalone-core.md) — rationale for the
  process and storage boundaries.
