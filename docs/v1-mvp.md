# V1 MVP: project to exported chapter

This is the complete v1 operator path: initialize one local project, plan a
Markdown chapter, build deterministic RTL pages, optionally render draft panels
or approve concept art, review one panel, export ORA/PNG/PDF, and hand the
chapter to the Krita docker.

The Core is local-first and offline by default. Nothing here requires a web
editor, cloud service, GPU, LoRA training, a VLM reviewer, or an autonomous
agent loop.

## Install and verify

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev,page-export,comfyui]'
python -m pytest -q
python -m ruff check .
python -m ruff format --check .
python -m mypy src/nemu_graph
```

The default test suite blocks sockets and uses fake LLM/ComfyUI ports. It does
not start a server, call a provider, or open Krita.

## Exact CLI path

```sh
# 1. Project plus one empty chapter.
nemu init --project-root ./project \
  --title "The Last Bus" --chapter-title "Chapter 1"

# 2. Optional authoring catalog (skip for a no-concept chapter).
nemu catalog bootstrap --project-root ./project \
  --expected-head <head-uuid> --assets scripts/assets.json

# 3. Story-only planning may stop for concept review.
nemu plan --project-root ./project \
  --chapter-id <uuid> --revision-id <uuid> --run-id <uuid> \
  --script scripts/chapter.md --story-only

# 4. After approval, plan the full direction. Repeating the same command is a
#    replay and never dispatches already committed work.
nemu plan --project-root ./project \
  --chapter-id <uuid> --revision-id <uuid> --run-id <uuid> \
  --script scripts/chapter.md

# 5. Structural RTL SVG pages, offline and dependent only on the direction.
nemu build --project-root ./project --mode structural \
  --direction-id <sha256> [--preset manga|compact]

# 6. Optional one-panel ComfyUI draft (repeat explicitly per panel).
nemu build --project-root ./project --mode visual \
  --structural-manifest-id <sha256> --page 1 --panel-id <uuid> \
  --draft-id <uuid> --model CHECKPOINT --model-version LABEL \
  --seed 42 --width 512 --height 768 [--regenerate-from <uuid>]

# 7. Layered ORA plus PNG/PDF previews and text/layer maps.
nemu export --project-root ./project \
  --structural-manifest-id <sha256> --inputs scripts/page-export.json [--page N]

# 8. Exact identity bindings for the editor.
nemu editor prepare --project-root ./project \
  --expected-head <uuid> --structural-manifest-id <sha256> \
  --export-id <sha256> --bindings-out scripts/bindings.json \
  [--presets scripts/presets.json]

# 9. Loopback editor API.
nemu serve --project-root ./project --port 8765 \
  --bindings-file scripts/bindings.json [--commands --reviewer-id <uuid>]
```

`nemu plan --story-only` returns the story plan ID and leaves continuity and
direction fields `null`. An explicit `--continuity-input` must already name the
committed story digest. Without it the Core publishes an empty, canonical
`scripts/nemu-generated/continuity/<story_plan_id>.json`; this is the only
generated input the planning façade writes.

## Review one panel

```sh
nemu revise --project-root ./project --request-file scripts/revision-request.json
nemu review status --project-root ./project --run-id <uuid>
nemu review preview --project-root ./project --run-id <uuid> \
  --candidate <uuid> [--member ID]
nemu review decide --project-root ./project --run-id <uuid> \
  --interrupt-id <id> --decision-file scripts/decision.json
nemu review render --project-root ./project --run-id <uuid> --requirement <uuid>
nemu export --project-root ./project --structural-manifest-id <sha256> \
  --inputs scripts/page-export.json \
  --accepted-review-id <candidate-uuid> \
  --accepted-manifest-sha256 <sha256>
```

A review request without render pins persists a `disabled` policy. With pinned
render settings it persists `deferred`, so reopening the review cannot silently
change how the requirement is fulfilled. A persisted policy is authoritative on
`decide`, `continue`, `render`, and API operations.

`--accepted-review-id` is the accepted incremental revision ID (the candidate
ID), not the review-run ID. The digest is that candidate's sealed manifest
digest. Accepted export verifies the delivery selection, the published draft
records/media hashes, the original overlays, and untouched selections. A
historical candidate without a delivery selection stays readable but is not
guessed into an accepted export.

## Serve, health, and recovery

`GET /v1/health` returns `200 {"status":"ready","api_major":1}` after the
validated settings and bindings are frozen and before the listener accepts
requests. It performs no provider/renderer call and no database mutation.
Draining processes return `503 {"error":{"code":"service_unavailable"}}` when
still reachable. The bearer token and exact `Host` are always required.

`SIGINT` exits `130`; `SIGTERM` stops admitting commands and exits `0`. There is
no server-side stop endpoint. A retried command is reconciled by durable command
ID, canonical body, and actor before any live-head admission check. If a native
effect may have happened but cannot be proved, the job becomes
`needs_recovery`; it is not redispatched.

## Configuration precedence

1. Process `NEMU_*` environment.
2. Explicit `--env-file`.
3. Built-in defaults.

There is no implicit dotenv search and no project-wide settings file. Defaults:

```text
NEMU_LLM_PROVIDER=disabled
NEMU_RENDER_BACKEND=disabled
NEMU_WORKSPACE_ROOT=./workspaces
NEMU_LOG_LEVEL=INFO
NEMU_DEEPSEEK_BASE_URL=https://api.deepseek.com
NEMU_DEEPSEEK_MODEL=deepseek-chat
NEMU_COMFYUI_BASE_URL=http://127.0.0.1:8188
NEMU_RENDER_CONNECT_TIMEOUT_SECONDS=3
NEMU_RENDER_REQUEST_TIMEOUT_SECONDS=15
NEMU_RENDER_POLL_INTERVAL_SECONDS=1
NEMU_RENDER_TOTAL_WAIT_SECONDS=120
```

See `.env.example` for the exact generation ceilings/price keys. Missing prices
or metering produce `null`, never an invented cost.

## Error and remediation table

| Code | Meaning | Action |
|---|---|---|
| `invalid_data` | Arguments, owned input, or a schema do not match | Correct the named input; no file was rewritten |
| `not_found` | The selected run/artifact/draft does not exist | Re-read status; start a new pinned run if it was never registered |
| `workflow_conflict` | Same ID or head with different bytes/scope/actor | Keep the original ID or start a new run; never reuse it for different intent |
| `workflow_busy` | Another writer holds the project gate | Wait and retry the same command ID |
| `storage_error` | Corrupt/unreadable durable state | Stop, back up, inspect; Core will not synthesize a replacement |
| `provider_ambiguous` | A send may have happened | Reconcile the attempt; do not resend |
| `render_unresolved` | No terminal renderer observation | Inspect/resume the original draft |
| `generation_not_configured` | Paid work is needed but no provider is configured | Configure a provider or use committed artifacts |
| `service_unavailable` | The loopback server is draining | Wait for restart and retry explicitly |

Usage/exit convention for the MVP façades: `0` completed or explicit human/
external wait, `2` usage or selector conflict, `1` operational failure, `130`
interruption. Status-only reads return `0` for a readable failure record.

## Security defaults

- Loopback only (`127.0.0.1`), exact port in `Host`, bearer token required, no
  CORS/origin, bounded request targets and bodies, no transfer encoding.
- Read-only API unless `--commands` is combined with an explicit reviewer ID.
- Provider/renderer settings are validated before listening; tokens are printed
  once to stdout and never written to disk.
- Logs are JSON Lines with allowlisted IDs/status/codes; no prompts, source
  text, credentials, URLs, filesystem paths, or raw exceptions.
- Provider HTTP clients use `trust_env=False`, no retries, and no implicit
  proxies.

## Data ownership and backup

- `project.json` and `.nemu/state.sqlite3` own identity and publication state.
- `storyboard/revisions/<revision>/` holds immutable storyboard, assets, editor
  map, and manifest members.
- `scripts/` and `krita/` are artist-owned input/working areas.
- `pages/`, `renders/`, and `.nemu/assets/` are generated, content-addressed
  derived data.
- The Core never opens or writes `.kra` bytes. Sync stores metadata receipts
  only.
- Back up the whole project directory (including `krita/`) before major
  upgrades. Do not reset/delete `.nemu/` to recover; use status and the original
  IDs. Repeating the same command with the same bytes is the supported recovery
  path.

## Manual artist edits

- A `.kra` selected by the operator is authoritative. Core reads only a
  canonical relative `krita/*.kra` locator, never the file body.
- Imported/generated layers are appended beneath protected artist groups. A
  regeneration adds at most one hidden positioned layer and rolls back only the
  nodes it added on failure.
- Page export retains the selected ordered PNG overlays and untouched page
  members. Accepted panel export replaces only the changed panel selection.
- A changed save or changed head makes an old preview stale. Reload and
  re-confirm; there is no automatic acceptance, rebase, or overwrite.

## Metrics and baselines

`nemu workflow usage` and `nemu review usage` add per-stage and aggregate
`dispatch_attempts`, completed provider attempts, known token totals, missing
metering, completeness, estimated USD (only with complete prices and metering),
cache hits/misses/rate, replayed/reused units, and observed timing. Same-run
replay is neither a new cache hit nor new spend.

Record an observed baseline (not a target) with:

```sh
NEMU_MVP_BASELINE=1 python -m pytest -o addopts= -q -s tests/test_mvp_baseline.py
```

The output is one versioned JSON document with raw and median milliseconds,
fixture, preset, backend, counts, and output digests. Treat timings as
environment-specific observations.

### Recorded baseline (2026-12-03)

Environment: Python 3.12.14, Linux, fixture backend, `manga` preset, four pages.

```json
{"backend":"fixture","fixture":"tests/fixtures/mvp-v1/chapter.md","output_manifest_id":"df92331e554e33c316539ea6fe52eb8c5ad4624365a21c39c6e0dc3710f26523","page_count":4,"preset":"manga","python":"3.12.14","scenarios":[{"median_ms":8.16805200156523,"samples_ms":[8.16805200156523],"scenario":"init"},{"median_ms":92.03030000207946,"samples_ms":[92.03030000207946],"scenario":"cold_plan"},{"median_ms":92.55612199922325,"samples_ms":[90.10038399719633,106.65391600196017,94.19525999692269,83.46679299938842,92.55612199922325],"scenario":"plan_replay"},{"median_ms":10.88486099979491,"samples_ms":[10.88486099979491],"scenario":"structural_build"},{"median_ms":487.3465839991695,"samples_ms":[487.3465839991695],"scenario":"base_export"}],"schema_version":1}
```

These are observations, not thresholds. Publication hashes above are
correctness evidence, not a latency target.

## Opt-in live smoke

```sh
NEMU_DEEPSEEK_LIVE=1 NEMU_LLM_PROVIDER=deepseek \
  python -m pytest -o addopts= -q tests/test_deepseek_live.py

NEMU_COMFYUI_LIVE=1 NEMU_RENDER_BACKEND=comfyui \
  NEMU_COMFYUI_LIVE_MODEL=CHECKPOINT \
  python -m pytest -o addopts= --allow-hosts=127.0.0.1 -q tests/test_comfyui_live.py

NEMU_MVP_LOOPBACK=1 python -m pytest -o addopts= \
  --allow-hosts=127.0.0.1 -q tests/test_mvp_loopback.py

python plugins/krita/package_plugin.py --help
```

Follow `docs/krita-install.md` for the install command and `docs/krita-smoke.md`
for the target-host checklist. Live evidence is not required by CI.

## Known V1 limits

- One project and one primary chapter journey; no multi-chapter orchestration.
- Page exports and PDFs are per page, not a chapter-wide bound volume.
- Lettering in ORA is rasterized; it is not native editable text in Krita.
- ComfyUI drafts are optional previews, never canonical art or approvals.
- Only explicitly selected PNG overlays are protected artist inputs.
- Concept review and panel review are local human gates; no web editor, LoRA
  training, full VLM reviewer, agent swarm, or cloud infrastructure.
- The Krita plugin requires a real host build for final acceptance; fake-host
  tests do not prove LibKis persistence.
