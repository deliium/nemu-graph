# ADR 0001: Standalone Core with explicit provider and editor boundaries

- Status: Accepted
- Date: 2026-11-29
- Scope: `v1-01-project-foundation-architecture`

## Context

NemuGraph is a local-first harness for AI-assisted manga nemu work. Krita is the
primary editor and must remain authoritative for manual edits. Generation
providers and future renderers are optional, replaceable, and must not become a
hard dependency of local project storage or the editor workflow.

The alternative would be to embed orchestration inside Krita's Python
environment, or to depend directly on one provider SDK throughout the codebase.
Both couple release cadences and failure modes: Krita's runtime would own AI
orchestration, and a provider SDK would leak into domain and storage code.

## Decision

1. **Core is a standalone Python process.** It owns configuration, domain
   schemas, local storage, LangGraph orchestration, generation ports, and future
   composition/export. It has no GUI, no canvas, and no Krita SDK import.
2. **LangGraph runs in-process inside Core.** Workflows are explicit,
   synchronous, process-local, and checkpoint-free. No autonomous loop or
   background service is introduced.
3. **Krita remains a separate process and future client.** It will communicate
   with Core over a future authenticated loopback API. Krita owns `.kra` files.
4. **Storage is local and file-first.** Creative snapshots are immutable JSON
   files; sidecars own revision/asset identity; SQLite owns publication and head
   state. Publication is a scoped compare-and-swap.
5. **Providers are ports, not dependencies.** `LLMProvider` and `RenderBackend`
   are structural protocols. DeepSeek is one adapter built by an explicit
   factory; HTTPX is confined to integration code. Tests substitute fakes and
   `MockTransport`.
6. **Explicit opt-in.** Disabled providers are the default. Selecting DeepSeek
   requires validated settings and an explicit factory call. No application
   command sends a request implicitly.

## Consequences

### Revisions and concurrency

Revision ancestry is project-wide. Each publication advances one head with
optimistic concurrency: a writer supplies the head it observed, and a stale
writer receives `revision_conflict`. Callers must rebase explicitly and use a new
revision ID. Identical retries are safe only while the expected head still
matches and the payload is unchanged.

JSON and SQLite cannot share a transaction. Files are published before the
SQLite commit. A crash can leave invisible orphan files; there is no implicit
recovery after database loss, and no directory scan is a publication listing.
Backups must include both `storyboard/` and `.nemu/state.sqlite3`.

### Two runtimes

Maintaining a standalone Core and a separate editor client costs process
boundaries, a localhost protocol, authentication, and version negotiation. In
exchange, Core can evolve and be tested headlessly without Krita, and Krita is
not blocked on or destabilized by generation work.

### Provider substitution

A direct SDK dependency would be simpler initially, but would spread provider
types into Core and make substitution, offline tests, and future renderers
harder. The port/factory approach adds a small amount of adapter code and an
explicit ownership contract for HTTP clients.

### Local security and data movement

Project data stays local by default. If DeepSeek is explicitly selected and a
Core use case invokes it, prompts may be transmitted to DeepSeek. There is no
project-wide upload, no background synchronization, and no asset telemetry.
Credentials come from the process environment or an explicitly supplied local
file; they are never logged. Logs exclude prompts, responses, URLs, paths,
assets, and raw exceptions. No network listener exists in this milestone.

A future localhost listener must bind `127.0.0.1`, require an out-of-band
session bearer token, restrict the Host header, reject `Origin`, avoid
unauthenticated health routes, and expose only explicitly opened projects. These
controls are described in the [Krita contract](krita-contract.md); they are not
implemented in `v1-01`.

## Alternatives considered

- **Embed orchestration in Krita.** Rejected: couples Core to editor runtime and
  UI lifecycle, weakens headless testing, and complicates provider isolation.
- **Depend directly on a provider SDK.** Rejected: leaks provider-specific types,
  complicates substitution and offline tests, and invites implicit network use.
- **ORM or server database.** Rejected for the foundation: adds dependencies and
  hides the explicit publication boundary that local file assets require.
- **Automatic crash recovery.** Deferred: recovery policy needs explicit tooling
  and user-visible semantics; silent repair could resurrect unpublished data.

## Extension 2026-11-30: durable chapter threads (`v1-03`)

Decision 2 above remains accurate for the read-only project-status graph: it is
still ephemeral and checkpoint-free. It is extended, not reversed, for chapter
runs.

Chapter orchestration now uses the official LangGraph SQLite saver for durable
threads, interrupt state, and crash recovery. Execution stays synchronous and
in-process; no autonomous agent loop, background worker, server, or custom
checkpoint engine is introduced. `StateGraph` remains the only scheduler.

Business artifacts remain outside graph checkpoints. Checkpoint values carry
pinned IDs, selectors, stage status, stable artifact pointers, bounded warnings,
a retry budget, and a safe terminal outcome. Immutable run inputs and effect
receipts live in `.nemu/workflow-effects.sqlite3`; the saver owns
`.nemu/workflow-checkpoints.sqlite3`; a separate gate database serializes runtime
operations. Publication state in `.nemu/state.sqlite3` remains independently
authoritative and is not opened by the runtime.

Backups for projects with chapter runs must include all three workflow databases
(plus WAL/SHM state) in addition to `storyboard/` and `.nemu/state.sqlite3`.
Provider work remains later scope: external dispatch requires a persisted intent
and an explicit backend reconciliation contract before any real image node is
registered.
