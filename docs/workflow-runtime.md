[← Architecture](architecture.md) · [Back to README](../README.md)

# Durable Chapter Workflow Runtime (v1-03)

## Status

Implemented for `v1-03-langgraph-workflow-runtime`. LangGraph `StateGraph` is
the authoritative scheduler for chapter runs. The runtime executes synchronous,
in-process, offline stub stages; it does not call an LLM, ComfyUI, Krita, or any
network service. Real script parsing, media composition, export, and provider
dispatch remain later work.

The earlier read-only project-status graph is unchanged and still checkpoint-free.

## Process and storage model

One project root owns three runtime databases under `.nemu/`:

| Path | Owner | Purpose |
|---|---|---|
| `.nemu/workflow-gate.sqlite3` | Runtime | Per-project write gate. Holds `BEGIN IMMEDIATE` for one operation; stores no progress. |
| `.nemu/workflow-effects.sqlite3` | Runtime | Immutable run inputs and committed effect receipts/artifact bytes (`user_version = 1`). |
| `.nemu/workflow-checkpoints.sqlite3` | LangGraph `SqliteSaver` | Threads, pending tasks, interrupts, and bounded state (`application_id = 0x4E475743`). |
| `.nemu/state.sqlite3` | Publication store | Authoritative revision head and publication rows. Not opened by the workflow runtime. |

`.nemu/workflow-gate.sqlite3` serializes runtime operations. Process exit releases
the gate automatically. A second writer receives `workflow_busy` after a
two-second wait.

Checkpoint values contain only:

- schema version and pinned `project_id`, `chapter_id`, `revision_id`, `run_id`
  (as `thread_id`)
- `mode` (`structural` or `comfyui`), concept and approval selectors
- per-stage status and artifact pointers (`artifact_id`, `revision_id` only)
- bounded warning codes, `retries_remaining`, a terminal outcome, and a safe
  error code

Business payloads are never checkpointed. They live as canonical JSON effect
rows addressed by a deterministic `effect_key` and `uuid5` `artifact_id`.

## Transition diagram

```mermaid
flowchart TD
  Start([START]) --> load --> script_parse --> narrative_plan --> continuity
  continuity -- concept off --> direction
  continuity -- concept on --> concept
  concept -- approval off --> direction
  concept -- approval on --> concept_approval
  concept_approval -- interrupt until explicit approve --> direction
  concept_approval -- explicit reject --> Stop([END: rejected])
  direction --> layout
  layout -- structural --> compose
  layout -- comfyui stub --> render --> compose
  compose --> review --> export --> Done([END: completed])
```

Failure and retry path:

```text
Stage -> success -> guarded next edge (or completed END)
      -> known safe retry error + credit -> persist budget - 1 and retry_pending -> same stage
      -> known safe retry error + no credit -> failed END (retry_exhausted)
      -> known fatal / invariant error -> failed END
      -> unexpected exception / process loss -> latest durable state -> explicit continue
```

Only a `RetryableStageError` from a side-effect-safe stub consumes budget.
`retries_remaining` never goes negative. Expected domain/storage failures use
fixed safe codes; unexpected failures persist only the sanitized
`workflow_interrupted` message and require an explicit status inspection.

## Mode and approval matrix

| Mode | Concept | Approval | Persisted result |
|---|---|---|---|
| `structural` | off | off | Concept, approval, and render are `skipped`; layout-only composition. |
| `structural` | on | off | One text-only concept marker; approval and render skipped. |
| `structural` | on | on | Concept committed, then interrupt; approve continues without render, reject is terminal. |
| `comfyui` | off | off | Offline render stub only; composition uses its receipt. |
| `comfyui` | on | off | One concept plus one render stub receipt. |
| `comfyui` | on | on | Pause after concept; approve creates one render receipt, reject creates none. |
| either | off | on | Rejected as `invalid_data` before registration or effects. |

`--mode comfyui` selects the offline visual stub branch. It does not change
`NEMU_RENDER_BACKEND` handling, instantiate ComfyUI, or dispatch a backend job.

Declared upstreams are selector-aware and feed the deterministic effect key:
`direction` depends on `continuity` plus the `concept` receipt when concept
development is selected, and requires a completed `concept_approval` when
approval is requested; `compose` depends on `layout` plus the `render` receipt in
`comfyui` mode. A changed concept or visual artifact therefore cannot reuse a
stale downstream receipt.

## CLI

```sh
nemu workflow start \
  --project-root ./project \
  --run-id  d0000000-0000-4000-8000-000000000001 \
  --project-id 11111111-1111-4111-8111-111111111111 \
  --chapter-id 10000000-0000-4000-8000-000000000001 \
  --revision-id b0000000-0000-4000-8000-000000000001 \
  --mode comfyui --concept --require-concept-approval --retry-budget 1

nemu workflow status \
  --project-root ./project \
  --run-id d0000000-0000-4000-8000-000000000001 --history 5

nemu workflow resume \
  --project-root ./project \
  --run-id d0000000-0000-4000-8000-000000000001 \
  --interrupt-id <ID from status> --decision approve
```

Resume forms are exclusive:

- `--interrupt-id ID --decision approve|reject` answers one active approval.
- `--continue` continues pending work without a human decision.

`--history N` accepts `0`–`20` and returns latest-first checkpoint IDs, next
stage names, and derived status only. Add `nemu workflow --log-level DEBUG ...`
for local stage/edge trace events on stderr. Logs never include payloads,
documents, prompts, tokens, paths, URLs, or raw exceptions.

Successful service results print one JSON object on stdout and exit `0`, even for
terminal `rejected` or `failed` runs; callers inspect `status`. Validation errors
(`invalid_data`, `not_found`, `workflow_conflict`) exit `2`.
`workflow_busy`, `storage_error`, and unexpected invocation failures exit `1`
with a fixed error code on stderr and no JSON on stdout.

### Start request

`StartWorkflow` is the in-process request; the CLI passes the same fields as
flags. This milestone exposes no HTTP endpoint.

```json
{
  "run_id": "d0000000-0000-4000-8000-000000000001",
  "project_id": "11111111-1111-4111-8111-111111111111",
  "chapter_id": "10000000-0000-4000-8000-000000000001",
  "revision_id": "b0000000-0000-4000-8000-000000000001",
  "mode": "comfyui",
  "develop_concept": true,
  "require_concept_approval": true,
  "retry_budget": 1
}
```

`retry_budget` accepts `0`–`3`; `require_concept_approval` is rejected unless
`develop_concept` is also true.

### Status example

```json
{
  "schema_version": 1,
  "run_id": "d0000000-0000-4000-8000-000000000001",
  "project_id": "11111111-1111-4111-8111-111111111111",
  "chapter_id": "10000000-0000-4000-8000-000000000001",
  "revision_id": "b0000000-0000-4000-8000-000000000001",
  "mode": "comfyui",
  "develop_concept": true,
  "require_concept_approval": true,
  "status": "interrupted",
  "next_stages": ["concept_approval"],
  "stage_statuses": {"load": "done", "concept": "done", "concept_approval": "pending"},
  "retries_remaining": 1,
  "artifact_refs": {
    "concept": {
      "artifact_id": "3cd7142c-95a5-5ce0-beeb-81dba62d6f5f",
      "revision_id": "b0000000-0000-4000-8000-000000000001"
    }
  },
  "warning_codes": [],
  "error_code": null,
  "approval": {
    "interrupt_id": "<id>",
    "kind": "concept_approval",
    "concept": {
      "artifact_id": "3cd7142c-95a5-5ce0-beeb-81dba62d6f5f",
      "revision_id": "b0000000-0000-4000-8000-000000000001"
    }
  },
  "history": []
}
```

## Restart and recovery policy

| Latest durable state | Status view | Approval resume | Continue |
|---|---|---|---|
| Registered, no persisted checkpoint | `ready` | conflict | Invoke the original input |
| One active interrupt | `interrupted` with token and concept pointer | Exact token + valid decision | Conflict |
| Pending work, no interrupt | `recoverable` | Conflict | `invoke(None, ...)` |
| Terminal outcome, no next work | `completed` / `rejected` / `failed` | Conflict | Conflict |

Additional rules:

- A process killed **after** an effect commit but **before** the next checkpoint
  resumes with the committed receipt; the producer is not called again and the
  artifact ID/payload stay identical.
- A process killed **before** the effect commit leaves no receipt; recomputation
  under the same deterministic key is safe and produces one receipt.
- If receipts survive while the registered run has no checkpoint progress, start,
  status, and resume fail closed with `storage_error`.
- If a crash occurs after an approval decision is returned but before the node
  commits, the original interrupt is still active. `--continue` is refused; a
  fresh explicit decision for that same interrupt ID is required.
- A lost client response is not a retry signal. Re-read `status`; stale or
  duplicate decisions are rejected and committed effects are never repeated.
- Missing gate storage is never recreated while other runtime files survive.
  Unsupported schemas and invalid database identities fail closed.

Back up the whole project directory atomically, or stop all writers and copy
`storyboard/`, `.nemu/state.sqlite3`, and the three `.nemu/workflow-*.sqlite3`
files (including any WAL/SHM state). SQLite here provides local-process crash
semantics, not power-loss or network-filesystem guarantees. Do not migrate or
rewrite runtime databases without a reader-first compatibility plan.

## External side effects (future providers)

The shipped render producer is a local stub. Before any real image-generation or
provider node is registered:

1. Persist a unique dispatch intent with the stable task key and immutable
   request/expected-result identity **before** dispatch. Do not wrap a remote call
   in a SQLite transaction.
2. Reserve a backend idempotency key or reconciliation handle when the backend
   supplies one, and record its job ID when known.
3. Query a known job by ID; never resend blindly. Without an explicit backend
   deduplication contract, keep the ambiguous record blocked and require
   operator reconciliation.
4. Stage bytes under a deterministic immutable ID, publish exclusively, and
   verify digests before reusing anything. Pin revision ID and expected head
   before publication; recover an orphan only while the original head matches.

There is no exactly-once claim for external provider work.

## Version matrix

Verified locally with the repository's two test environments:

| Component | Version |
|---|---|
| Python | 3.12.14 and 3.13.15 |
| Platform | Linux 6.18.65-1-lts x86_64 (glibc 2.44), local filesystem |
| SQLite | 3.53.1 (3.12) and 3.54.1 (3.13) |
| `langgraph` | 1.2.24 |
| `langgraph-checkpoint` | 4.3.2 |
| `langgraph-checkpoint-sqlite` | 3.1.3 |
| `langsmith` | 0.16.3 |
| `aiosqlite` | 0.22.1 (transitive; no async API used) |
| `sqlite-vec` | 0.1.9 (transitive) |

`pyproject.toml` pins the direct LangGraph and SQLite-saver versions and declares
`langsmith` for the scoped tracing opt-out. The repository has no lockfile.
`langgraph-checkpoint` stays a resolved transitive dependency
(`>=4.3.1,<5` for the saver, `>=4.3.0,<5` for the graph).

Chapter workflow invocations and inspections run inside
`langsmith.tracing_context(enabled=False)`. An inherited tracing environment does
not attach a remote tracer. Local JSON-Lines stderr events remain available.

## See Also

- [Architecture](architecture.md) — package boundaries and ownership
- [Project Format](project-format.md) — revision and sidecar contracts
- [Future Krita contract](krita-contract.md) — unchanged read-only API surface
