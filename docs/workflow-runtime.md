[← Architecture](architecture.md) · [Back to README](../README.md) · [Project Format →](project-format.md)

# Durable Chapter Workflow Runtime

## Status

Implemented for `v1-03-langgraph-workflow-runtime` and extended by
`v1-04-llm-gateway-token-efficiency`. LangGraph `StateGraph` is the
authoritative scheduler for chapter runs. The default runtime executes
synchronous, in-process, offline stub stages and does not call an LLM, ComfyUI,
Krita, or any network service. An explicitly selected `structured` run replaces
only `script_parse`, `narrative_plan`, and `continuity` with bounded,
provider-backed stages; media composition and export remain stub work.

The earlier read-only project-status graph is unchanged and still checkpoint-free.

## Process and storage model

One project root owns three runtime databases under `.nemu/`:

| Path | Owner | Purpose |
|---|---|---|
| `.nemu/workflow-gate.sqlite3` | Runtime | Per-project write gate. Holds `BEGIN IMMEDIATE` for one operation; stores no progress. |
| `.nemu/workflow-effects.sqlite3` | Runtime | Run inputs, generation ledger and committed effect receipts/artifact bytes. |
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
  load -. visual-continuity .-> continuity
  continuity -- concept off --> direction
  continuity -- concept on --> concept
  continuity -. visual-continuity .-> Done2([END: completed])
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

## Structured generation (v1-04)

Structured generation is opt-in per run. Offline runs and previously registered
runs keep their original identities, effect keys, and stub output.

```sh
nemu workflow start ... --generation structured [--script-path scripts/chapter.txt]
nemu workflow resume ... --continue [--script-path scripts/chapter.txt]
nemu workflow usage --project-root ./project --run-id <uuid>
```

`--generation structured` requires an explicitly configured provider
(`NEMU_LLM_PROVIDER=deepseek` plus a key) or an injected fixture provider in
tests. Without a script, the first stage reads a compact projection of the pinned
chapter. With `--script-path`, the file must be a canonical `.txt`/`.md` path
under `scripts/`, contain no symlink component, and fit the bounded UTF-8 input.
Only its SHA-256 is persisted.

### Stages, context, and budgets

| Stage | Input | Validated output |
|---|---|---|
| `script_parse` | Ordered source spans plus referenced cast/location facts | `ParsedScriptV1` with exact resolved cast/location IDs where a label is unambiguous |
| `narrative_plan` | Typed candidates, resolved upstream IDs, selected facts and constraints | `NarrativePlanV1` with stable beat keys and validated catalog refs |
| `continuity` | Typed beat state/transition facts and constraints | `ContinuityReportV1` with bounded advisory issues |

Templates are versioned and render an explicit `<stage_input>` block plus a
compact JSON Schema. Only `VersionRef`-pinned or in-revision facts relevant to
the selected chapter crosses the boundary; reviewer identities, free-form notes,
unrelated catalog rows, and full chapter history are excluded. Unknown labels
remain bounded labels and never become invented catalog IDs. Every text field is
length-bounded, and required spans, candidates, and references survive every
reduction step or the stage rejects before dispatch.

Admission uses a reproducible estimate (UTF-8 bytes of canonical rendered
messages plus a fixed framing allowance), not a provider tokenizer. The builder
reserves a fixed repair-hint allowance inside the same ceiling so a bounded
repair can be sent without growing past the configured input limit. Defaults:
estimated input ≤ 5120, `max_tokens` output ≤ 1024, wire request/response ≤ 64
KiB, one repair credit, one throttle credit, and 30 seconds per stage. Optional
descriptions, review constraints, and catalog rows are dropped in a fixed order
before the budget is enforced; required spans, candidates, and beats still
reject when they cannot fit.

### Failure, repair, and accounting

- A completed but invalid reply or an output-limit finish may consume the single
  repair credit; a repair resends the original compact context plus a fixed
  validation class, never the previous raw answer.
- Only a trusted complete `429` may consume the throttle credit. `Retry-After`
  is honored within the stage deadline.
- Authentication, request rejection, ambiguous transport outcomes, and exhausted
  budgets are terminal for the run. An unresolved intent is never resent.
- Provider-supplied usage fields are recorded independently. Missing or invalid
  counts stay unknown; totals are never inferred. Cost is estimated only when
  both counts and configured USD-per-million prices are known.
- Local admission limits (default 6 requests and 30,720 reserved tokens per
  rolling minute) are project guardrails, not provider quotas.

### Cache, receipts, and restart

Offline runs and existing structured runs with a version 2 binding retain
their original run-specific `effect_key` format. New structured runs use a
version 3 binding: their three generation stages also bind the structured
identity version, source kind and digest, and pinned policy fingerprint.
A separate cross-run `cache_key` hashes the stage, pinned project/chapter/revision, source digest,
projected context digest, upstream normalized output digests, prompt, template
and schema digests, and effective non-secret policy, including a hashed endpoint
identity. Run IDs, receipt identities, prices, and observation data never affect
reuse.

`.nemu/workflow-effects.sqlite3` stores `user_version = 5` with generation
bindings, pre-dispatch stage deadlines, ordered attempts, immutable cache rows,
run-stage result associations, persisted stage lookup/elapsed metrics, and the
story-planning unit, parse, artifact, run-link, and failure tables described
below. `status` and `usage` never migrate or repair it. Databases with
`user_version = 1`, `2`, `3`, or `4` remain readable; the first write-capable
start/resume migrates them under the project gate. A fresh offline registration
also writes an `offline` binding so diagnostics can distinguish it from a
historical run whose binding is absent; offline effect keys stay byte-identical
to `v1-03`.

Reservation limits are rechecked inside the same `BEGIN IMMEDIATE` transaction
that inserts an attempt intent, so concurrent writers cannot overbook the
request or token window. Stage timestamps are validated against the persisted
stage start before any dispatch; a backward clock or a rollback of stage
progress fails closed.

A duplicate `start` inspects the registered run and its checkpoint before any
provider settings or script bytes are loaded. Successful attempt accounting,
cached output, and its run-stage association commit together. A restart after
that commit but before the effect receipt reconstructs the same receipt
without reading the script or provider settings. A crash before intent leaves
no possible send. An unresolved intent or finalized ambiguous outcome blocks
dispatch and requires inspection.

### `workflow usage` output

```json
{
  "schema_version": 1,
  "run_id": "d0000000-0000-4000-8000-000000000001",
  "generation_mode": "structured",
  "stages": [
    {
      "stage": "script_parse",
      "disposition": "completed",
      "cache_hit": false,
      "cache_lookup_ms": null,
      "attempts_count": 1,
      "elapsed_ms": 812,
      "attempts": [
        {
          "ordinal": 1,
          "outcome": "completed",
          "latency_ms": 812,
          "estimated_input_tokens": 3165,
          "input_token_ceiling": 5120,
          "output_token_ceiling": 1024,
          "input_tokens": 1204,
          "output_tokens": 233,
          "total_tokens": 1437,
          "estimated_cost_usd": "0.000257"
        }
      ],
      "input_tokens": 1204,
      "output_tokens": 233,
      "total_tokens": 1437,
      "estimated_cost_usd": "0.000257",
      "known_input_tokens": 1204,
      "known_output_tokens": 233,
      "known_total_tokens": 1437,
      "known_estimated_cost_usd": "0.000257",
      "completeness": "complete"
    }
  ]
}
```

Dispositions are `unavailable` (historical data with no binding), `offline`
(fresh deterministic run), `not_started`, `cache_hit`, `completed`, `failed`,
`unresolved`, or `in_progress`. A verified cross-run hit reports `attempts: []`
and `estimated_cost_usd: "0"`, keeps the persisted cache lookup time, and
reports stage elapsed time from the durable result. A partial summary keeps
`known_*` subtotals where at least one attempt reported a field and nulls the
complete aggregate.

### Exit codes and cancellation

`Ctrl-C` signals an invocation-scoped cancellation token, cancels in-flight
transport I/O, returns `130`, and leaves the durable outcome for
`status`/`usage`. A second `Ctrl-C` exits immediately. Validation errors exit
`2`. In-stage provider failures become a durable `failed` status with
`error_code` and exit `0`; configuration, storage, or dispatch-setup failures
outside the graph exit `1` with a fixed code and a sanitized follow-up line.

## Story planning (v1-05)

`--generation story-plan` is a planning-only recipe over one owned Markdown
chapter. It reuses the `load → script_parse → narrative_plan` stages, then ends
the graph: `narrative_plan` success sets the run `completed`, downstream stages
are `skipped`, and no concept, layout, render, composition, or export work runs.
The run never advances the creative revision head and never writes under
`renders/`, `pages/`, `visual-bible/concepts/`, or artist-owned files.

```sh
nemu workflow start --project-root ./project --run-id <uuid> \
  --project-id <uuid> --chapter-id <uuid> --revision-id <uuid> \
  --generation story-plan --script-path scripts/chapter.md \
  [--scene-boundaries hybrid|explicit] [--scene-boundary-line N ...] \
  [--max-pages N]
nemu workflow resume --project-root ./project --run-id <uuid> \
  --continue [--script-path scripts/chapter.md]
nemu workflow story-plan --project-root ./project (--run-id <uuid> | --plan-id <sha256>)
```

Options are pinned at registration (`StoryPlanOptions` v1): `boundary_mode`
(`hybrid` default), ordered one-based `boundary_lines`, and a strict
`max_pages` in `1..100` (default 12). Duplicate starts reuse the existing
checkpoint; changed source or options require a new run. `resume --continue`
needs the pinned bytes only while planning is unfinished; reading a committed
artifact needs neither source nor provider.

### Markdown grammar

The scanner owns event identity and authoritative dialogue.

- Input is strict UTF-8 with LF or CRLF; a BOM, NUL, bare CR, or empty input is
  rejected. Byte offsets refer to the original bytes and are half-open; line
  ranges are inclusive and one-based.
- Column-one `# ` on the first nonblank line is an optional title. Column-one
  `## Scene: <title>` is a reserved hard-scene heading and needs a body event
  before the next heading or end of file.
- Column-one `**<speaker>:** <payload>` and `> <speaker>: <payload>` are explicit
  dialogue. The speaker starts with a Unicode letter and contains letters,
  marks, numbers, spaces, apostrophes, periods, or hyphens (1–80 characters).
  Exactly one ASCII space follows the marker; every later payload byte is kept
  verbatim, including inline Markdown.
- Fenced blocks (0–3 leading spaces, at least three identical backticks or
  tildes) are one opaque event including both fence lines; an unclosed or
  mismatched fence fails. Everything else outside those forms — ordinary
  blockquotes, bold prose, lists, plain lines — is an opaque event. Markdown is
  never parsed inside dialogue or fences.
- A recipe admits at most 256 events and 64 scenes; larger inputs fail with
  `source_limit` before dispatch and are never truncated.

`hybrid` treats headings and explicit `--scene-boundary-line` overrides as hard
cuts. Only the unmarked prefix before the first hard cut (or the whole chapter
when there is none) with more than one event may be segmented by the model; a
single event is deterministic. `explicit` keeps that prefix as one deterministic
scene. An override must be the first line of a non-structural event, unique and
increasing; it cannot be the first event of a headed scene or an interior fence
line, and it starts a new scene without inheriting a heading label. A
first-event override is valid for an unheaded chapter and suppresses
segmentation.

### Scene decisions and allocation

The `segment_unheaded_v1` unit returns ordered, contiguous local ranges that
cover every event exactly once or an `ambiguous` list. The `plan_scene_v1` unit
returns ordered beat event ranges, emphasis, pacing weight `1..3`, an optional
break-after, an optional reveal-at-beat-start, opaque-event speech guesses, and
source-backed mention claims. Explicit dialogue is never reproduced by the
model: each dialogue event carries a stable `dialogue_id` and every beat must
reference the supplied ids it owns, in source order. A beat may own several
dialogue ids. Dialogue text is resolved only from the canonical script, so
Unicode and punctuation remain byte-exact. A replacement `dialogue` or
`rewritten_dialogue` field is still reported as `dialogue_rewrite`; unknown,
duplicated, reordered, missing, and wrongly owned references fail closed.

Validation rebases local ids only after the reply is proven to cover every event
in original order. Missing explicit dialogue is `dropped_dialogue`; overlaps,
reordering, and gaps are reported separately. A character/location/prop/style
claim is accepted only when its label appears literally in each cited event or
matches a supplied pinned catalog fact id and version; otherwise the claim is
omitted and an `unsupported_assumption` advisory is anchored to its events.
Model-classified speech without explicit syntax is `ambiguous_dialogue`. Literal
explicit speaker mentions and heading labels remain requirements even when the
model returns no claim.

Pages are deterministic. With `W` the ordered beat weights, `K = min(max_pages,
beats, max(1, ceil(sum(W)/3)))`; a bounded dynamic program partitions the beats
into exactly `K` nonempty contiguous slices, minimizing
`sum((K * page_weight - total_weight)^2)`. Ties prefer more fulfilled
break/reveal requests, then the lexicographically earliest break vector. A reveal
is recorded only at the start of a non-first page; an unplaced reveal is an
advisory `reveal_not_placed`. Pages contain beat references only — never panel
geometry, camera framing, or final layout.

### Artifact and visual handoff

The published `StoryPlan` v1 is canonical UTF-8 JSON keyed by its SHA-256. It is
independent of the storyboard, project revision, creative `user_version`, and
panel generation. It carries project/chapter/base-revision IDs, source digest and
length, the structural/anchor ledger, effective options, scenes, beats, pages,
verbatim explicit dialogue with stable source event ids, payload spans and
digests, advisory/blocking findings, and `VisualRequirement(kind, label,
source_event_ids, origin, catalog_ref?)` for `character`, `location`, `prop`,
and `style`.

Encoding and decoding require a gap-free byte partition, event IDs `1..N`, scene
and beat ranges that flatten to `1..N` in order, page beat references that
flatten to the ordered beats, consecutive page numbers within the cap, exactly
one dialogue record per explicit dialogue event with an exact payload digest and
subspan, and reveal/requirement evidence inside the cited beats/events.
Publication re-verifies the whole-source digest, anchor digests, and dialogue
slices against the pinned bytes; a plan with a blocking finding cannot be
published. Identical provenance and bytes deduplicate across runs.

`workflow story-plan` prints `{"plan_id": ..., "story_plan": ...}` and exits `0`.
Failures print exactly one JSON object to stderr with `error_code`, `findings`
(each `code`, `severity`, `event_ids`, `spans`, fixed `remediation`), and
`findings_truncated`; no stdout is written and no source line or provider string
is exposed. Structured-stage schema findings additionally carry safe `schema`,
`field_path`, `category`, and `expected` values; rejected field values, prompts,
headers, and credentials are never included. `not_found` and `story_plan_not_ready`
exit `2` (the conflict class); a recorded terminal planning code such as
`ambiguous_segmentation` or `dropped_dialogue` exits `1`; corrupt storage reports
`storage_error`.

### Unit cache and restart

Story-planning units use a separate run-specific effect key and a separate
cross-run cache key. The effect key binds the run, graph stage, unit kind,
ordinal, pinned project/chapter/revision, source digest, binding fingerprint,
and ordered input/spec digests. The cache key omits run/revision IDs, whole-source
digests, unit positions, and page cap; it binds only the exact local input bytes,
projected facts, rendered prompt, template/schema, and non-secret policy. An
edited scene therefore misses only its own unit, while an unchanged scene or a
page-cap change is a verified hit. A registered `(run, stage, slot)` must match
its effect and cache keys on replay; a conflict, corrupt cache body, or wrong
association is a storage error, never a repairable reply or a miss.

Unit registration, attempts, parse metadata, the artifact, its run link, and
terminal failures live in the v5 story-planning layout of the v6 effect database. Parse metadata stores only
source digests, anchors, and canonical ranges — never raw chapter text. A
terminal failure record stores the failed stage, safe code, and at most 32
anchored findings; a run with a committed plan cannot also gain one. Restart
reuses committed units without redispatch. If the artifact commits but its
receipt write is lost, the run surfaces as interrupted/recoverable, and
`resume --continue` reconstructs the receipt from the plan association before
opening the source or a provider. Completed reads and duplicate starts need
neither the source nor credentials.

## Visual continuity (v1-06)

`--generation visual-continuity` is a deterministic, renderer-free recipe over
one already-published StoryPlan. It runs exactly `load → continuity → END`, then
sets the run `completed`; all other stages are `skipped`. It starts no source
plan run, re-parses no Markdown, and instantiates no provider or renderer.

```sh
nemu workflow start --project-root ./project --run-id <uuid> \
  --project-id <uuid> --chapter-id <uuid> --revision-id <uuid> \
  --generation visual-continuity --story-plan-run <uuid> \
  --continuity-input scripts/chapter-continuity.json
nemu workflow resume --project-root ./project --run-id <uuid> \
  --continue [--continuity-input scripts/chapter-continuity.json]
nemu workflow continuity --project-root ./project --run-id <uuid>
```

Both selectors are required on start, including an idempotent duplicate start.
The CLI resolves the StoryPlan digest, evidence SHA-256, storyboard digest, and
normalized `AssetManifest` digest before registration; syntactically invalid,
oversized, or non-canonical evidence fails before a run is written. `status` and
a committed artifact read need no input file. `resume --continue` needs
matching evidence only while analysis is uncommitted; changed or missing bytes
are a recoverable `workflow_conflict` that consumes no retry credit.

The continuity stage is an independent artifact in `.nemu/workflow-effects.sqlite3`
(effects schema v6). It pins the StoryPlan artifact digest, evidence digest,
storyboard digest, catalog digest, and recipe version, and never changes the
creative revision head or writes artist-owned files. A changed plan, evidence,
revision, catalog, or recipe is a new run; reusing a run UUID with different pins
is `workflow_conflict`. Identical inputs deduplicate by artifact content across
runs, while older artifacts remain readable after later revisions.

Publication and its run link commit in one transaction. A committed publication
is durable progress even before its receipt exists: restart reconstructs the
marker and receipt without opening evidence or the StoryPlan. A publication-only
run with a missing checkpoint fails `status`/`resume` as `storage_error`, while
`workflow continuity` still reads the artifact. Corrupt bytes, a dangling link,
or a mismatched effect key are `storage_error`; a registered but unpublished
continuity run is `continuity_not_ready`; unknown or other-mode runs are
`not_found`.

`workflow continuity` prints exactly one canonical JSON response
`{"continuity_id": ..., "continuity": ...}`. Findings are data and do not change
the exit status. `continuity_not_ready`, `not_found`, `workflow_conflict`, and
`continuity_output_limit` exit `2`; malformed or oversized input exits `2`; a
storage failure exits `1`.

Continuity remains opt-in: offline, structured, story-plan, and legacy creative
v1/v2 reads are unchanged. Panel-direction consumers call
`build_panel_continuity_context(artifact, panel_id)` for bounded structured JSON
(2,048 UTF-8 bytes, complete trailing records only) plus separate reference
pins. Disputed or missing slots appear as fixed markers, not as canonical
values. Render pins stay empty unless explicitly requested, and a future ComfyUI
adapter must materialize them through verified asset reads.

## Visual development (v1-07)

`--generation visual-development` is an opt-in, checkpointed concept-art recipe
over one published StoryPlan. It runs `load → concept_brief →
concept_candidates → concept_review`, pauses on one persisted review interrupt,
and loops through `concept_brief` only after an explicit `revise`. It never runs
`script_parse`, `narrative_plan`, `continuity`, layout, composition, export, or a
production renderer. Approve ends `completed`; reject ends `rejected`; both leave
every other stage `skipped`. Structural, offline, story-plan, and continuity
recipes remain unchanged and require no concepts.

```sh
nemu workflow start --project-root ./project --run-id <uuid> \
  --project-id <uuid> --chapter-id <uuid> --revision-id <uuid> \
  --generation visual-development --story-plan-id <sha256> \
  --planner fixture|structured --media fixture|artist \
  --concept-input visual_bible/inputs/costume.json \
  [--fixture-replies visual_bible/inputs/costume-replies.json] \
  [--media-input visual_bible/inputs/costume-media.json] \
  [--concept-input-sha256 <sha256>] [--fixture-replies-sha256 <sha256>] \
  [--media-input-sha256 <sha256>]
nemu workflow concepts --project-root ./project <run-id> [--round 0|1|2]
nemu workflow concept-media --project-root ./project <run-id> \
  --round 0 --asset <uuid> --asset-version <n>
nemu workflow concept-decide --project-root ./project <run-id> \
  --interrupt-id <id> --decision-file visual_bible/inputs/decision.json
```

Planner and media are independent. `fixture` planning consumes a checked-in
reply document and builds no provider; `structured` planning goes through the
same token-efficient gateway as v1-04 and caches the projected unit across
identical runs. `fixture` media invokes only the named dummy renderer;
`artist` media imports explicit PNG snapshots and never renders. A structured
planner may not take fixture replies, and fixture media may not take a media
manifest; a mismatched flag combination is `invalid_data`.

Concept inputs are strict canonical JSON (`schema_version: 1`) under
`visual_bible/inputs/`, at most 64 KiB each. Media paths are relative PNGs such
as `visual_bible/media/costume-a.png`. Track `character` accepts `turnaround`,
`expressions`, and `costume` sheet kinds; `location` accepts `environment`,
`prop` accepts `object`, and `style` accepts `style_sample`. Sheet kinds must
appear in that fixed order. The document pins the
StoryPlan SHA-256, an exact subject `UUID@version` (or `project_style`), sheet
kinds, optional scene IDs, facts, artist constraints, catalog fields, and
reference subjects/assets. Inputs, replies, and the media manifest are bound at
registration and are not needed again once a round commits.

### Review, decisions, and rounds

`workflow concepts` returns the immutable package: the structured brief,
candidates, variants, assets and media metadata, the derived candidate statuses
(`draft`, `candidate`, `approved`, `superseded`, `rejected`), and, while the run
is paused, a `review` object. Output is a projection for inspection: it hides
blob paths and never mutates stored package bytes.

Two identifiers are distinct and both are required:

- `review_id` is derived from the run, round, and package digest. It names the
  exact review package.
- `interrupt_id` names the paused LangGraph checkpoint. A new round always has
  a new interrupt ID.

A decision file (`ConceptReviewCommandV1`) carries a new idempotency
`decision_id`, the `review_id`, the exact `expected_head`, the exact
`expected_entry`, one exact candidate `UUID@version`, `approve|reject|revise`,
a reviewer UUID, and an optional note. `revise` requires a note of at most
1,024 UTF-8 bytes. `concept-decide` reserves the intent, then resumes the
checkpoint. An identical replay returns its original result; a consumed review
with a different decision, a stale head or entry, an unreviewable candidate, or
a wrong review ID is `workflow_conflict` and does not consume the review.

Only `approve` publishes. It creates exactly one child revision derived from the
decision ID, preserves project and editor mappings byte-for-byte, adds the
approval and active Visual Bible entry, and records `origin: artist`. `reject`
records a rejected decision and leaves the head unchanged. `revise` advances to
round 1, then 2, and requires successor artist or fixture input; round 2 cannot
revise again. The cap or a missing next round fails as
`concept_revision_limit`/`concept_media_required` without consuming the review.
Superseded versions stay readable.

### Source-free continuation and recovery

Registration stores a normalized seed, reference fingerprints, the optional
artist snapshot, and round inputs in `.nemu/workflow-effects.sqlite3`. Once a
brief or package commits, `concepts`, `concept-media`, and a new decision need
neither the input JSON, the reply file, the StoryPlan source Markdown, nor a
provider. Deleting those files after registration does not change preview,
hashes, or approval; replacing an imported artist PNG after registration also
leaves the recorded hash authoritative.

`resume --continue` finishes an unfinished round from its stored snapshot and
verifies the persisted projection before dispatching. A lost checkpoint with
committed packages still allows inspection but fails `status`/`resume` as
`storage_error`; committed packages remain readable. Corrupt payloads, a
dangling media row, a mismatched effect key, or a missing v7 table fail closed
and are never repaired by a read.

### Visual handoff and freshness

Approved designs reach downstream direction only through an explicit
projection, never by mutating continuity:

```sh
nemu workflow visual-context --project-root ./project <continuity-run-id> \
  --visual-revision <uuid> (--panel <uuid> | --scene <scene-id>) \
  [--prop-bindings visual_bible/inputs/props.json] \
  [--include-references] [--fixture-render]
nemu workflow visual-freshness --project-root ./project <artifact-sha256> \
  --against <uuid>
```

The visual revision must be the continuity base or an attested approval-only
descendant. Scene selectors return ordered entry/exit snapshots; panel selectors
require a v1-06 panel binding and otherwise fail `not_found`. Resolution uses
exact approved slots in the pinned catalog — project style, confirmed location,
confirmed character/appearance (costume first with identity fallback), and
prop only via explicit `prop_id → catalog UUID@version` bindings. Disputed
costume suppresses that character's design. Up to eight subject slots and eight
primary media entries are projected; text keeps a separate 2,048-byte base and
guidance budget per snapshot and omits whole records in a fixed order.

`--include-references` passes the fresh renderer-neutral package and verifies
each blob hash on materialization; without it both render reference fields stay
empty. `--fixture-render` is panel-only, stages an immutable dummy
`ArtifactRef(kind="render")`, and records its exact request and reference
identity. The projection and its audit link commit atomically; historical
records are never rewritten.

`visual-freshness` reads the stored projection, verifies its scope and pinned
render bytes, then compares every stored exact-slot fingerprint with the current
applicable entry at `--against`. It prints sorted `changed_slots` (each a
`kind`/`id` pair) plus `fresh` or `stale`. Staleness is derived, not stored or
scheduled. Replacing one costume marks only consumers that watched that slot
stale; unrelated scene, panel, and render projections and all narrative and
base-continuity artifacts stay fresh. To refresh, call `visual-context` again
with the newer pinned revision and the same continuity run; never rerun
narrative planning or continuity.

Errors follow the normal workflow classes: unbound selectors are `not_found`,
scope/binding/digest mismatches are `invalid_data`, unproven ancestry is
`concept_ancestry_unverified`, and corrupt links or media are `storage_error`.
`workflow concepts`/`visual-context` return `2` for validation and conflict
codes and `1` for storage failures.

### Fixtures

`tests/fixtures/visual_bible/v1/` holds four track inputs, matching fixture
replies, artist media round manifests, distinct round-zero and revised PNG
sheets, a prop/style sample, a review decision, and a future editor board
example. The PNGs are synthetic fixtures, not artwork. The layout and recipe are
documented in [Project Format](project-format.md#concept-and-visual-development-artifacts).

## Panel direction (v1-08)

`panel-direction` is an opt-in, checkpointed creative recipe that turns one
published StoryPlan plus one published continuity artifact into typed,
renderer-neutral page directions. It runs `load → direction → END`; every other
stage is `skipped`. The creative model chooses shot scale, camera angle,
blocking, eyelines, beat grouping, action clarity, emotional intent, emphasis,
pacing, later-panel transitions, page-turn hooks, and optional region placement
preferences. Page-opening transitions, reveals, the depicted segment, text
allocations, and default axis state are derived from verified page evidence. It
never returns renderer prompts, identifiers, exact dialogue, geometry, image
bytes, or design references.

```sh
nemu workflow direction-start --project-root ./project --run-id <uuid> \
  --continuity-run-id <uuid> --script-input scripts/chapter.md \
  --continuity-input scripts/chapter-continuity.json \
  [--visual-revision-id <uuid>] [--retry-budget 0..3] [--env-file .env]
nemu workflow direction-redirect --project-root ./project --run-id <uuid> \
  --parent-direction-id <sha256> --page <n> --note "TEXT"
nemu workflow direction --project-root ./project \
  (--run-id <uuid> | --direction-id <sha256>) [--page <n>]
```

`direction-start` verifies the StoryPlan source bytes, the continuity artifact
and its exact evidence bytes, and the visual revision (the continuity base or an
attested approval-only descendant). It then builds one immutable seed per plan
page and registers the run, binding, and seeds atomically. Initial direction
dispatches one bounded creative unit per page in RTL page order and publishes
nothing until every page validates. Each page is addressed by the SHA-256 of its
canonical bytes; the ordered chapter manifest is addressed by its own digest,
which is the direction ID.

A page seed carries ordered beats and scene intersections, verbatim source
excerpts, the page text ledger, one-based character/location aliases, exact
beat-end continuity captures, one depicted segment per beat/scene capture, and
approval-only design evidence. Each segment exposes its stable one-based alias,
visible character aliases, confirmed location, and exact per-segment design
fallbacks. Exact dialogue and `SFX`/`Narrator` markers are preserved from the
StoryPlan; text is never rewritten or inferred from prose. Missing approvals fall
back per slot to exact catalog descriptions, continuity declarations, or source
excerpts. Approved style rules are the only source of renderer negative prompts
later. New seeds and pages use schema `2`; canonical schema-`1` seeds and pages
still decode and re-encode byte-identically.

The model returns alias-only JSON using a compact short-key schema generated from
the typed draft: `schema_version` and the required panel keys (`b`, `r`, `f`,
`a`, `x`, `m`, `h`, `p`) are declared; `c`, `e`, `t`, `i`, `o`, and `g` are
optional; positional rows carry exact arity and code enums; and the prompt
describes the same contract. Story-panel `b` groups must be contiguous ascending
lists whose concatenation is exactly the page beat aliases `1..N`, each once in
order. Heading-only beats are structural scene labels: when omitted they are
attached deterministically to the nearest compatible story group, never dropped.
Silent/reaction panels may only echo one adjacent story beat and reserve no text.

The advertised schema omits the source-owned segment (`s`), text-binding (`l`),
and reveal (`v`) fields. Normalization derives the depicted segment from the
beat grouping and verified scene/cast captures, builds exactly one
`visual_focus` plus one region per verified text line in source order, binds
every text alias once, sets the page-opening transition and reveal from page
position/evidence, and supplies a default axis. `g` is optional placement advice
only: one preference per derived region, padded or truncated deterministically.
Legacy replies that still supply `s`, `l`, or `v` remain accepted but verified
evidence wins.

Deterministic validation rejects missing, duplicated, split, reordered, or
unknown beats, segment/scene ownership mismatches, staging characters who are
absent from the selected segment, text aliases outside the panel's events,
unsupported characters, malformed target blocking, contradictory eyelines,
reversal of an established left/center/right baseline, scene cuts that retain an
axis without establishing/resetting, misplaced reveals, and illegal page turns.
Eyelines are optional; a direct left/center/right/offscreen gaze may omit a
target, and a named target makes the look mechanically determined by lane order.
Findings are structural and machine-readable: they carry the invariant,
category, page number, panel index, subject and target aliases, expected and
actual values, expected and actual relationships, expected beat range, actual
beat aliases, and relevant segment alias, never source text or provider
payloads. Repair prompts carry the same safe alias-level context so a bounded
repair can correct the specific violation. An explicit
`reset` deliberately discards the current axis at any panel; a scene cut accepts
`establish`, `reset`, or `neutral`. Invalid replies consume the gateway's bounded
repair credits; a failed later page leaves the run failed with no partially
readable direction.

`direction-redirect` verifies one published parent manifest and its selected
page, then recomputes only that page against the parent's immutable seed and a
bounded artist note. Sibling page bytes, panel IDs, text, and continuity are
inherited from the verified parent manifest; the parent and every earlier
direction stay readable. A child manifest records its parent and redirected
page. Repeating the same command with the same parent, page, and note replays
without dispatch; a changed note or page on the same run is
`workflow_conflict`. An inherited page can be redirected again from the child.
A canonical schema-`1` parent seed is redirectable only when its stored captures
supply exact segment evidence; otherwise the command fails as `invalid_data`.

`direction` and `--page` read back a manifest or page from
`.nemu/workflow-effects.sqlite3` without a provider, checkpoint, original script,
or continuity input. Public reads require a verified receipt: a known pending
link returns `direction_not_ready`, an unknown content ID is `not_found`, and a
receipt with missing or mismatched backing is `storage_error`. A content ID with
several run links selects the first receipt-backed link in canonical UUID order
and skips still-pending links. Redirection uses that same selected link as its
seed source. Read-only lookups never migrate an old effects database.
Redirection never rebases approvals: refreshing pinned visual evidence is a new
`direction-start` run.

Direction effects use the same gateway, cache, attempt ledger, retry budget,
usage report, and no-resend policy as earlier structured stages. Every selected
page is preflighted before the first paid call. Provider input and output
ceilings are enforced with 256 input tokens reserved for a repair hint; the
compact wire schema keeps the checked-in chapter inside the default `5120`/`1024`
policy. If input still does not fit, deterministic reduction sheds beat excerpts
and optional textual guidance from the end in stable order, but never drops the
alias tables, required text, segment eligibility, approved style rules, or turn
constraints. A still-oversized mandatory projection fails as
`generation_input_too_large` rather than dropping required evidence. A repeated
`direction-start` verifies pinned continuity-run, script, evidence, and visual
revision selectors before rebuilding seeds; identical bytes moved to another
owned path replay, while changed inputs are `workflow_conflict` and missing
files keep the owned-input error mapping. `resume --continue` uses the stored
seed data and pinned policy without the original files; a changed provider
backend is rejected before any new paid call. Logs are content-free:
`direction_context_bound`, `direction_unit_dispatched`,
`direction_unit_recovered`, `direction_page_validated`, `direction_published`,
and `direction_page_redirected` carry only run/stage/status/artifact fields.
There is no image generation, geometric layout, composition, or editor write in
this recipe.

## Render drafts (v1-10)

Rendering is deliberately outside the LangGraph scheduler. `nemu render panel`
and `nemu render concept` are synchronous, single-target commands over already
published direction, structural, continuity, and concept artifacts. They use an
independent project-side journal in `.nemu/state.sqlite3`, not graph checkpoint
state, and never start a background worker or a new graph run.

A draft pins its exact selectors, current head, recipe/model/seed/size, endpoint
digest, prompt UUID, and the final bound workflow digest before dispatch. The
journal is additive and versioned: legacy projects have no render tables until
the first explicit start, and partial or unsupported tables fail closed.
Duplicate starts with the same selectors replay the existing draft; changed
selectors conflict. Claimed jobs reconcile by their stored prompt UUID and never
rebuild or resend an ambiguous prompt. `status` is local and read-only;
`resume` advances exactly one existing draft; `cancel` persists no-publication
intent before contacting the backend. See
[ComfyUI Render Drafts](comfyui-rendering.md) for commands, states, timeouts,
hash verification, metadata scrubbing, and the offline fallback.

## Review and incremental revision (v1-12)

Review is an opt-in chapter workflow that binds every human decision to the
exact target, round, candidate, creative head, and accepted incremental parent
shown to the reviewer. It is separate from classic chapter runs and concept
review; it never edits creative revisions or artist files directly.

### Command surface

| Command | Purpose |
|---|---|
| `workflow review-start --project-root ROOT --request-file RELATIVE_JSON` | Register and run one review over a verified published baseline (direction, structural layout, story plan, continuity, optional export) |
| `workflow review-status RUN_ID --project-root ROOT` | Read thread, round, candidate, active interrupt, and remaining credits |
| `workflow review-preview RUN_ID --project-root ROOT --candidate UUID [--member ID]` | Read the sealed manifest or one machine-generated member |
| `workflow review-resume RUN_ID --project-root ROOT --interrupt-id ID --decision-file RELATIVE_JSON` | Journal and apply one exact human decision |
| `workflow review-resume RUN_ID --project-root ROOT --continue` | Recover a journaled decision or pending non-human transition |
| `workflow review-render RUN_ID --project-root ROOT --requirement UUID` | Explicitly complete one deferred render requirement |
| `workflow review-usage RUN_ID --project-root ROOT` | Report scoped stage work, attempts, and estimated savings |

`review-resume --continue` refuses an unanswered human gate and never answers
one implicitly. A decision on an external render gate is rejected; only
`review-render` resolves that gate.

### Targets, edits, and rounds

Supported targets are a concept slot, a scene, a page, or a panel inside its
owning page. Decisions are `approve`, `reject`, or `revise`; only `revise`
carries exactly one typed edit. A revise is allowed in rounds 0 and 1; round 2
can only approve or reject. A revise applies to the immediately reviewed
candidate and preserves earlier edits; only approval advances the accepted
pointer.

| Edit kind | Scope | Recomputed scope |
|---|---|---|
| `dialogue_placement` | panel/page | lettering, composition, export |
| `layout` | page | geometry, lettering, composition, export; generation only for an incompatible crop |
| `panel_regeneration` | panel | one panel generation, composition, export |
| `story_beat` | scene | affected scene narrative/continuity, local direction, changed panels, page outputs |

A panel target is scoped before materialization: only that panel's generation
plus the owning page's composition and export are required. A round-zero review
that starts from an accepted parent also inherits that parent's sealed delivery
selection, so a later approval keeps earlier panel drafts instead of dropping
them.
| `artist_paint` | page/panel | composition and page outputs only; generation and direction are reused |

Revision requests carry exact published IDs, not a hand-authored snapshot.
`published` names the v1-08 direction, v1-09 structural layout and optional
v1-11 export; the Core derives the round-zero snapshot from those artifacts and
rejects missing, foreign or non-reproducible lineage. `accepted` selects the
current accepted candidate. A request may also name an exact v1-07 concept run,
decision, and slot to derive the approved-slot change; concept approval itself
still runs through `workflow concept-decide`. A review that can issue panel
regeneration pins the render `recipe_id`, `model`, `model_version`, `seed`,
`width` and `height` in the start request; `review-render` refuses to invent
them.

### Implementation status

Implemented and exercised offline:

- verified baseline derivation and target membership checks;
- authored `story_beat` edits through the real `StoryPlan`, deterministic
  continuity reducer and page-scoped direction provider;
- `dialogue_placement` and `layout` through `layout_page` validators, with
  geometry and lettering identities kept separate;
- round-zero preview of the verified v1-11 page PNG through
  `review-preview --member page`;
- edited pages recomposed through the v1-11 page composer and served as a real
  PNG; draft-bearing pages use their verified v1-10 published media, and
  overlay-bearing pages use the overlay PNGs located by exact digest in the
  workspace. If an overlay byte cannot be resolved, the candidate stays on the
  JSON manifest rather than dropping artist pixels;
- usage estimates from comparable completed attempts.

`panel_regeneration` dispatches its explicit requirement through the v1-10
render runtime when the start request pins `recipe_id`, `model`,
`model_version`, `seed`, `width` and `height`. The published media is verified,
stored under the review namespace and attached to the candidate. Fixture
completion remains opt-in for tests; production `review-render` fails with
`workflow_conflict` instead of pretending media was published when no render
configuration or backend is available. Previews are recomposed for art-free,
draft-bearing and overlay-bearing pages when their verified media can be
resolved. Scoped direction is the review's only LLM provider stage and reserves
retry credits; render reconciliation never spends LLM credits.

### Invalidation and content keys

The pure planner in `services/revision_dependencies.py` builds one node per
concept slot, scene narrative, scene continuity, page direction, page geometry,
page lettering, panel generation, page composition, and page export. Content keys
hash the namespace version, project/chapter, stage/scope, relevant recipe/model/
font/backend pins, the direct semantic projection, and ordered consumed
projections. Run IDs, creative heads, and accepted revision IDs are provenance
and write preconditions, never cross-revision cache keys.

A node is reused only when its key is byte-identical. Page geometry hashes only
panel rectangles, reading order and template identity; source text and line
placement are a separate lettering identity, so moving dialogue never dirties
geometry or generation. A dirty upstream whose downstream projection is
unchanged stops propagation: unrelated pages, sibling panels, and lettering-free
generation keys remain reusable. Removed targets are tombstoned and excluded
from the successor; they are never silently matched by ordinal.

### Durable decisions and acceptance

Every decision is journaled before the graph resumes. The ledger enforces one
intent per `(run, round)`, a unique decision UUID with canonical bytes, and a
canonical replay result. Acceptance is one `BEGIN IMMEDIATE` transaction in
`.nemu/state.sqlite3` that compares the creative head, accepted pointer, active
round/candidate/digest, and sealed candidate members. A moved head, duplicate
decision with different bytes, or competing writer returns `workflow_conflict`
and leaves the accepted pointer untouched. Immediate human gates cannot be
continued without a decision.

### Retry and usage

The ledger owns one finite retry budget of 0–3 credits and exposes an atomic
reservation/credit path with `retry_exhausted` on depletion. Story-beat page
direction attempts reserve and complete through that path, recording observed
input/output tokens. Other stage dispatch does not yet route every provider
attempt through the reservation; the remaining wiring is tracked above. `review-usage` separates measured provider attempts from
reused units and reports estimated input-token savings only when a completed
attempt with the same stage/scope provides a comparable pinned estimate;
otherwise the estimate is `null` and the avoided unit is counted as unknown.
Deterministic lettering, layout, and artist stages never claim LLM savings.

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
| `httpx` | 0.29.0 |
| `pydantic` | 2.14.4 |
| `aiosqlite` | 0.22.1 (transitive; no async API used) |
| `sqlite-vec` | 0.1.9 (transitive) |

`pyproject.toml` pins the direct LangGraph and SQLite-saver versions and declares
`langsmith` for the scoped tracing opt-out. The repository has no lockfile.
`langgraph-checkpoint` stays a resolved transitive dependency
(`>=4.3.1,<5` for the saver, `>=4.3.0,<5` for the graph).

Chapter workflow invocations and inspections run inside
`langsmith.tracing_context(enabled=False)`. An inherited tracing environment does
not attach a remote tracer. Local JSON-Lines stderr events remain available.
Structured HTTP attempts also isolate inherited HTTPX and HTTP Core transport
loggers for the duration of the call, so endpoint URLs and request metadata are
never emitted even when the host application enabled them.

## See Also

- [Architecture](architecture.md) — package boundaries and ownership
- [Project Format](project-format.md) — revision and sidecar contracts
- [Future Krita contract](krita-contract.md) — unchanged read-only API surface
