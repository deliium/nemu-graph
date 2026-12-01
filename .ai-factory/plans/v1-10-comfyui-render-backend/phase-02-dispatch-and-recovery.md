# Phase 2: Persist dispatch intent and reconcile ComfyUI jobs

Plan: [v1-10-comfyui-render-backend](index.md)  
Tasks: 3–4  
Depends on: Phase 1 / Tasks 1–2; external milestone v1-03

## Objective

Reserve one durable operation per draft, submit at most once from NemuGraph, and recover progress, outputs and cancellation by exact prompt UUID.

## Current-Code Evidence

| Path | Symbols | Why it matters |
|---|---|---|
| `docs/workflow-runtime.md` | External side effects (future providers) | Intent before remote dispatch, reconciliation by ID, expected head, no ambiguous resend. |
| `src/nemu_graph/services/ports.py`, `src/nemu_graph/generation/models.py` | `RenderBackend.render`, `RenderRequest`, `RenderResult` | Immediate bytes-only fixture port cannot model durable job lifecycle; leave existing callers working. |
| `src/nemu_graph/repositories/sqlite.py` | `SQLiteProjectStore._connect_mode`, `head_revision_id`, `_commit_project` | Verified existing project DB, read/write connection behavior, and head/CAS precedent. |
| `src/nemu_graph/repositories/workflow_sqlite.py` | `WorkflowRuntimeRepository.open`, `_has_any_progress` | Existing LangGraph gate/progress applies to graph runs. Standalone drafts must not depend on or change it. |
| [ComfyUI route docs](https://docs.comfy.org/development/comfyui-server/comms_routes), [pinned upstream source](https://github.com/Comfy-Org/ComfyUI/blob/2d06125c9fa2706ce468ec85c30485fec8b9a691/server.py) | `post_prompt`, `get_history`, `websocket_handler`, `cancel_job_by_id` | The reviewed API supports caller UUIDs and targeted cancellation. The UUID is not a server deduplication guarantee. |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/services/ports.py`, `src/nemu_graph/domain/render_drafts.py`, `src/nemu_graph/services/render_jobs.py` | Modify/create | Durable job-aware render port, store port, state DTOs and request-driven coordinator. |
| `src/nemu_graph/repositories/render_jobs.py`, `src/nemu_graph/repositories/sqlite.py` | Create/modify | Versioned additive ledger in the existing project DB and a narrow project-head read within a transaction. |
| `src/nemu_graph/integrations/comfyui.py`, `src/nemu_graph/errors.py`, `src/nemu_graph/logging.py` | Create/modify | Loopback transport, safe error taxonomy and event fields. |
| `tests/test_render_jobs.py`, `tests/test_comfyui_backend.py` | Create | State-machine, migration, cancellation, crash and mock-server protocol tests. |

## Task 3: Add the durable render journal

### Intent

Ensure duplicate start, restart, concurrent calls and cancellation cannot create accidental duplicate generations or publish stale drafts.

### Implementation Steps

1. Add opt-in ledger schema version 1 in `.nemu/state.sqlite3`: `render_schema` singleton and `render_jobs` keyed by client `draft_id` UUID, with unique `prompt_id`, project ID, selector and resolved request fingerprints, typed provenance, pinned expected head, endpoint digest, nullable final bound workflow SHA-256, state/revision counter, cancellation intent and acknowledgement flags, last safe code and nullable manifest ID. A claimed job requires a workflow digest; a published job requires a manifest ID. Add a checked optional parent draft UUID for regeneration. Validate the table pair and version on open; initialize only on explicit valid start, using one `BEGIN IMMEDIATE` on an already verified project DB. Open existing storage for mutation without the project's create/bootstrap path; use the same transaction for head reads and render writes. Both tables absent in a legacy project is normal; a partial, malformed or unsupported extension fails closed. Normal project/structural reads remain read-only and do not create the extension. Leave project revision schema version, existing files, LangGraph persistence and keys intact; document that old clients ignore the new extension but should not be used to resume it.
2. `reserve(draft_id, selector_fingerprint, request_fingerprint, provenance, parent)` pins the current head in the same transaction. Hash canonical explicit selectors, recipe logical ID, model/version, size/seed and parent separately from the fully resolved request (which also pins input/projection/recipe/endpoint digests). Matching duplicate compares explicit selectors and returns the existing intent; it never acquires a new head, prompt UUID or recipe. A different explicit selector or parent with the same UUID is `workflow_conflict`; before first submit revalidate the full resolved fingerprint. Parent may be any terminal, verified draft in the same project and logical target (same panel UUID/chapter or same brief UUID/sheet); do not branch an ambiguous/in-flight job. Allocate a fresh draft and prompt UUID for explicitly new generations, even with identical content. Never derive a current/latest draft by scanning files.
3. Reuse `RenderBackend.render` unchanged for synchronous fixture callers. Add the versioned job-aware `RenderJobBackend` protocol in `services/ports.py` for `preflight`, `submit`, `observe`, `fetch_output` and `cancel`; `ComfyUIRenderBackend` implements this render-backend capability. `RenderJobStore` exposes `get`, `reserve`, `claim_dispatch`, `record_observation`, `request_cancel` and `publish`, all by exact draft and monotonic CAS. Preflight returns a transient canonical bound workflow after upload names are resolved. The sole dispatch claimant commits its SHA-256 with the transition from `prepared` before giving those same bytes to submit; no rebinding after claim. Keep HTTP/WS outside DB transactions.
4. Use these transitions and race rules; terminal rows are sealed and misses never regress a confirmed phase or restore `prepared`.

   | Current state and evidence | Transition |
   |---|---|
   | `prepared`, cancellation wins before claim | Seal `cancelled` locally; claim fails and no prompt is sent. |
   | `prepared`, claim wins | Commit `dispatching` and the workflow digest. Only this claimant may submit, at most once. A cancellation seen before wire invocation allows only that claimant to seal with `not_sent`; another caller cannot infer this from a missing job. |
   | `dispatching`, timeout, malformed reply or queue/history miss | Remain claimed; expose `render_unresolved`. Late exact accepted/queued/running evidence can still advance the job, including when the durable cancellation flag is set. |
   | Claimed, matching acceptance/queue/running/success evidence | Advance through `accepted`, `queued`, `running`, `output_ready` monotonically, allowing forward skips. If cancellation is set, do not fetch/publish; reconcile and target cancellation when presence is confirmed. A definitive terminal success/failure after the flag seals local `cancelled` and records whether it finished before the backend could stop it. |
   | Claimed, definitive validation rejection, history failure or interruption | Seal `failed` or `cancelled` as applicable; with cancellation set, use `cancelled` and a bounded outcome reason. |
   | `output_ready`, verified candidate and no cancellation | `published` at matching head, otherwise `stale`. Cancellation committed first prevents the link; cancellation after `published` is a no-op. |

   A CAS loser re-reads the flag and latest state before merging exact matching evidence; do not drop a late successful submit response merely because cancellation changed the row counter. Do not hold a lock during waiting or use LangGraph's graph-run gate.
5. `status` is local and read-only. `resume` advances exactly one existing job: only `prepared` can claim first dispatch after revalidating its inputs, config and recipe fingerprints; all claimed states use the stored prompt UUID and endpoint digest for reconciliation, without rebuilding or resending the prompt. On deadline or Ctrl-C leave the record resumable; Ctrl-C does not cancel remote work. Preflight/read retries are bounded; `/prompt` is never automatically retried, including when delivery is uncertain. A definitively failed or cancelled job can be regenerated only as an explicit new draft.

### Required Interfaces and Contracts

- CAS losers re-read authoritative state; observations cannot regress `published`, cancellation intent, or a known later state. A transient miss must not erase a confirmed handle. Record no raw request, response, URLs, paths, bytes, prompts or exceptions in SQLite.
- For the caller's first start, validate/pin all local inputs before creating the intent. A duplicate completed start returns the verified existing manifest without network access; after dispatch, credentials/config cannot silently redirect reconciliation to a different server. There is no exactly-once claim.

### Requirement Evidence

- Cases E–H in [v1-10-comfyui-render-backend](index.md#requirements-reconciliation); `docs/workflow-runtime.md` external effects and v1-03 restart precedent.

### Error Handling and Logging

- Fixed `render_unavailable`, `render_rejected`, `render_failed`, `render_unresolved` codes for external failures; reuse `storage_error` and `workflow_conflict` for storage and invariants. Deadline is a resumable result with safe status/code. DEBUG `render_state_changed`; WARN `render_reconciliation_pending` once per invocation. Permit job/prompt UUID, state, attempt count and safe code, never exception text.

### Tests

- In `tests/test_render_jobs.py`, exercise fresh/legacy/malformed ledger, rollback, two simultaneous claims, same/different UUID replays, post-claim/pre-send crash, late acceptance after cancel and after a CAS loss, transient misses after known running, deadline/restart, stale head, and cancellation vs publication in both orderings. Force a reload after persisting the claim and verify the bound workflow digest. Use a fake candidate store until Task 5; inspect counters and stored data for at most one prompt submit and no raw content.

### Acceptance Criteria

- `v1-10-comfyui-render-backend` survives process restart at dispatch boundaries and never submits twice for a draft even when the backend lost its queue/history.

### Verification

- `python -m pytest tests/test_render_jobs.py tests/test_workflow_restart.py tests/test_workflow_effects.py`; legacy graph behavior and new dispatch claims pass offline.

## Task 4: Implement the ComfyUI HTTP and WebSocket adapter

### Intent

Map stock ComfyUI responses to typed job observations and bytes without relying on WebSocket delivery or global queue operations.

### Implementation Steps

1. Build `ComfyUIRenderBackend` in `integrations/comfyui.py` with injectable `httpx.AsyncClient` transport and async WebSocket connector (use the async `websockets` client in Task 2's extra), monotonic clock and sleeper. The CLI remains synchronous; execute the bounded network phase in a command-owned event loop, with no background workers, following `integrations/deepseek.py::_attempt_once` for cancellation and owned-client cleanup. Apply an absolute `asyncio` deadline around connection, streaming, WebSocket wait and retry sleeps; HTTPX's idle limits are additional guards, not the deadline. Default connect/request/poll/total wait: 3/15/1/120 s. Cap command preflight/read retries at three attempts per operation; a new explicit resume gets a new wait budget but never a new submission budget. Disable proxies, redirects and HTTP auto-retries. Use the same loopback authority and fixed paths. Request identity encoding, reject other Content-Encoding, stream with caps enforced before appending chunks (JSON 8 MiB, PNG 32 MiB); set WebSocket frame cap to 256 KiB and disable compression. Close owned streams on timeout/Ctrl-C; redact HTTP/WS library logs.
2. Preflight checks `/system_stats` and validates Task 2's recipe via `GET /object_info/{class}` before any upload. Upload only verified recipe-bound reference PNGs via multipart `POST /upload/image`, `type=input`, `overwrite=false`, `subfolder=nemu-references/<prompt_uuid>`, filename `<blob_sha256>.png`. Validate the returned namespace and filename; probe exact input with `GET /view` and compare bytes' SHA-256 before binding `LoadImage`. After a lost upload response, query the exact deterministic name and verify before retrying; different bytes at that name or an unexpected renamed upload is a conflict. Never overwrite a preexisting file. Preflight failures leave `prepared` or report definitive invalid input; they never queue a prompt.
3. Submit once with `POST /prompt` using `{prompt, prompt_id, client_id}`; client ID is the draft UUID, prompt ID is the separately reserved UUID. Validate echoed ID and success shape. Treat a structured upstream validation rejection with no acceptance proof as `failed` only for the pinned, supported contract; timeout, 5xx, malformed or mismatched ID is uncertain, with no resend and no following the foreign ID. Use `GET /history/{prompt_id}` then `GET /queue` for explicit terminal or queued/running observation; use exact history key and queue tuple ID, ignore unrelated rows and discard backend bodies after projection. A missing record is not proof of rejection. Support the ComfyUI API revision pinned in the evidence table; older servers that ignore caller-supplied prompt IDs are unsupported, and any unexpected echo fails closed.
4. Connect to `/ws?clientId=<draft_uuid>` during a wait, bounded by the same deadline. Accept only recognized bounded JSON events for matching `data.prompt_id`; ignore binary previews, unrelated, untagged and malformed events. Events update ephemeral progress or trigger a history read; only validated HTTP evidence authorizes output or terminal state. Disconnect falls back to polling. Recover outputs only from the recipe's one declared node's `images` list in successful history: exactly one `type=output` record within `nemu/` with a filename tied to this prompt prefix. Fetch with `GET /view?filename=…&subfolder=…&type=output`, check same-origin bounded response and reject links, absolute paths, traversal, foreign prompt prefixes, HTML and other unexpected content before Phase 3 validation.
5. Cancel through `POST /api/jobs/{prompt_id}/cancel` only for the locally owned claimed prompt with matching presence evidence, using the upstream atomically targeted route. Persist `{cancelled: true}` as a monotonic acknowledgement flag: it means dequeued or interrupt issued, not proof that a running job stopped. If a later observation shows absence after that acknowledged action, seal the local draft as cancelled with `cancel_action_acknowledged`, without claiming confirmed remote termination. Exact terminal interruption is separately identified. After a lost/negative ACK, absence alone, especially during an in-flight submit, stays pending/unknown; a later resume reconciles and may retry the targeted action. If the supported route is unavailable, return fixed `render_cancel_unsupported` and keep the durable no-publication intent. Never fall back to clearing a queue or `/interrupt`.

### Required Interfaces and Contracts

- Only known enumerated states and bounded progress numbers cross from the adapter. Bind endpoint on first reserve, validate IDs and host again at the adapter boundary. Accept one PNG result only; keep ComfyUI paths and server node payloads out of DTOs and storage.

### Requirement Evidence

- Cases D–G in [v1-10-comfyui-render-backend](index.md#requirements-reconciliation); ComfyUI routes and pinned source in Current-Code Evidence.

### Error Handling and Logging

- Use Task 3's safe errors; HTTP 4xx/5xx details and raw WS/frame data are never surfaced. DEBUG `render_backend_observed` with status/count and WARN `render_progress_fallback` on WebSocket loss; no payload, hostname, path or model identifiers.

### Tests

- Use stateful socket-free mock server routes via `httpx.MockTransport` and an injected fake WebSocket in `tests/test_comfyui_backend.py`. Assert request paths/body IDs, unsupported version with no uploads/submissions, model/node failures, reference verification, ACK loss, wrong-job events, WS disconnect, successful/failed history, oversized responses and declared-node selection. Use blocking and trickling `AsyncByteStream` cases to prove total deadline and stream close, plus blocked WS receive and Ctrl-C simulation. Exercise positive/negative/lost cancellation ACK, late queue appearance and an unrelated job starting after the target finishes.

### Acceptance Criteria

- `v1-10-comfyui-render-backend` performs supported queue, progress, history, output and targeted cancel operations through the mock server; fallback to HTTP preserves correctness without WS.

### Verification

- `python -m pytest tests/test_comfyui_backend.py tests/test_render_jobs.py tests/test_boundaries.py`; default socket guard stays enabled.

## Phase Risks and Mitigations

- Upstream accepts a caller UUID but does not deduplicate by UUID. The persisted dispatch claim, never a ComfyUI deduplication assumption, authorizes submission once.
- Clearing ComfyUI history or restarting it can make an accepted prompt unobservable. Keep the draft unresolved, retain its ID for inspection, and avoid automatic resubmission.

## Phase Completion Checklist

- Tasks 3–4 acceptance criteria and verification pass.
- Update only the corresponding checkboxes in [v1-10-comfyui-render-backend](index.md).
