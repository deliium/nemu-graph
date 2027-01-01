# V1 MVP: project to exported chapter

This is the complete v1 operator path: initialize one local project, plan a
Markdown chapter, build deterministic RTL pages, optionally render draft panels
or approve concept art, review one panel, export ORA/PNG/PDF, and hand the
chapter to the Krita docker.

The Core is local-first and offline by default. Nothing here requires a web
editor, cloud service, GPU, LoRA training, a VLM reviewer, or an autonomous
agent loop.

## Install and verify

Development installs resolve dependencies from the configured index:

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev,page-export,comfyui]'
python -m pytest -q
python -m ruff check .
python -m ruff format --check .
python -m mypy --cache-dir /dev/null src/nemu_graph
```

The default test suite blocks sockets and uses fake LLM/ComfyUI ports. It does
not start a server, call a provider, or open Krita.

## Clean release verification environment

Release acceptance uses only the version- and hash-locked Linux x86-64
environments in `requirements/`. They cover runtime, `dev`, `page-export` and
`comfyui` dependencies plus `build`, `setuptools`, `wheel` and `pip`.

Source checkout on CPython 3.12 (use `v1-linux-py313.txt` for 3.13):

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip download --require-hashes --only-binary=:all: \
  -r requirements/v1-linux-py312.txt -d "$PWD/wheelhouse"
python -m pip install --no-index --find-links "$PWD/wheelhouse" \
  --require-hashes -r requirements/v1-linux-py312.txt
python -m pip install --no-index --no-deps --no-build-isolation -e .
python -m pip check
PYTHONDONTWRITEBYTECODE=1 python -m pytest -p no:cacheprovider -q
python -m mypy --cache-dir /dev/null src/nemu_graph
python -m ruff check --no-cache .
python -m ruff format --no-cache --check .
```

Loopback is a separate opt-in run; the default suite never opens a network
socket:

```sh
NEMU_MVP_LOOPBACK=1 python -m pytest -o addopts= --allow-hosts=127.0.0.1 \
  -p no:cacheprovider -q tests/test_mvp_loopback.py
```

Non-editable wheel on the same lock:

```sh
python -m build --wheel --no-isolation --outdir dist
sha256sum dist/nemu_graph-0.1.0-*.whl
python3.12 -m venv /tmp/nemu-wheel
/tmp/nemu-wheel/bin/python -m pip install --no-index \
  --find-links "$PWD/wheelhouse" --require-hashes \
  -r requirements/v1-linux-py312.txt
/tmp/nemu-wheel/bin/python -m pip install --no-index --no-deps \
  dist/nemu_graph-0.1.0-*.whl
cd /tmp && /tmp/nemu-wheel/bin/nemu --version
```

Regenerate a lock only when the dependency set or platform changes. Resolve in a
fresh seed venv from `.[dev,page-export,comfyui]` plus `build`, `setuptools`,
`wheel` and `pip`; capture `pip list --format=freeze`; download one wheel per
pin with `pip download --no-deps --only-binary=:all:`; and write
`name==version --hash=sha256:<digest>` lines. Do not commit index credentials,
machine paths or source distributions.

### Installed CLI smoke

`tests/test_installed_cli_smoke.py` runs the real installed `nemu` executable
against a disposable project outside the source tree, with
`NEMU_LLM_PROVIDER=disabled` and `NEMU_RENDER_BACKEND=disabled`. It initializes a
project, checks the cold provider-disabled failure, replays a fixture-planned
chapter, builds structural pages, exports ORA/PNG/PDF, and prepares editor
bindings, asserting the published bytes through the normal readers.

Cold `nemu plan` requires a configured structured provider (DeepSeek). The
offline stub cannot publish a buildable direction. The smoke uses
`mvp_support.plan_fixture` only for cold fixture setup; the installed `nemu plan`
run is a provider-disabled replay of pinned IDs and never dispatches.

From a non-editable wheel environment:

```sh
NEMU_INSTALLED_WHEEL=1 /tmp/nemu-wheel/bin/python -m pytest -q \
  -p no:cacheprovider tests/test_installed_cli_smoke.py
```

The same environment runs the isolated loopback lifecycle separately:

```sh
NEMU_MVP_LOOPBACK=1 /tmp/nemu-wheel/bin/python -m pytest -o addopts= \
  --allow-hosts=127.0.0.1 -q -p no:cacheprovider tests/test_mvp_loopback.py
```

Without `NEMU_INSTALLED_WHEEL=1`, the editable CI run exercises the same
console-script contract through the source checkout.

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

## Optional Visual Bible review before direction

A no-concept chapter skips this section. The catalog is optional and versioned;
a draft or pending candidate is never an approval.

```sh
# Stage the first authoring catalog before planning (Aoi and the uniform).
nemu catalog bootstrap --project-root ./project \
  --expected-head <head-uuid> --assets scripts/assets.json

# Stop after the story plan so the concept review can bind it.
nemu plan --project-root ./project \
  --chapter-id <uuid> --revision-id <head-uuid> --run-id <uuid> \
  --script scripts/chapter.md --story-only

# Generate candidates with the fixture or structured planner and artist or
# fixture media. Fixture planning requires --fixture-replies; artist media
# requires --media-input and uses the verified v1-07 staging path.
nemu workflow start --generation visual-development --project-root ./project \
  --run-id <uuid> --project-id <uuid> --chapter-id <uuid> \
  --revision-id <head-uuid> --story-plan-id <sha256> \
  --concept-input visual_bible/inputs/costume.json \
  --planner fixture --media fixture \
  --fixture-replies visual_bible/inputs/costume-replies.json

nemu workflow concepts --project-root ./project <run-id>
nemu workflow concept-media --project-root ./project <run-id> \
  --round 0 --asset <uuid> --asset-version 1
nemu workflow concept-decide --project-root ./project <run-id> \
  --interrupt-id <id> --decision-file visual_bible/inputs/decision.json
```

An explicit approval publishes a visual revision. Re-run `plan` with the same
run ID and the exact approved revision; story and continuity are reused and
only direction is repinned:

```sh
nemu plan --project-root ./project \
  --chapter-id <uuid> --revision-id <head-uuid> --run-id <uuid> \
  --script scripts/chapter.md --visual-revision-id <approved-revision-uuid>
```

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

### Edited concept sheets after projection

When an edited concept sheet is submitted after `editor prepare` or another
non-approval creative commit, the operator explicitly replans and rebinds; the
server is never silently rebased:

1. Run `nemu plan --story-only` with a new run ID and the current head.
2. Regenerate the concept input with the new StoryPlan digest while retaining
   the exact catalog subject/version.
3. Copy the validated binding document to a new workspace-relative file and
   replace only `concept_preset.story_plan_id` and
   `concept_preset.concept_input_path` with the freshly pinned inputs. Keep
   `creative_revision_id`, every page/panel mapping and every `.kra` locator.
4. Restart `nemu serve` with `--bindings-file <new-file>` and confirm the
   preset matches the submitted current head. If it does not, replan/rebind;
   do not stretch ancestry or reproject existing pages.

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

The Krita docker binds the local workspace root to the negotiated project UUID
by reading `project.json`. Core receives only a canonical relative
`krita/<name>.kra`; absolute paths, traversal, and symlinks are rejected. A
concept snapshot registration publishes
`visual_bible/inputs/<command_id>-media.json` exclusively and keeps it for
retries: identical bytes are reused, while pre-existing or changed bytes
conflict and are never overwritten or removed.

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
NEMU_DEEPSEEK_MODEL=deepseek-flash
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
platform/dependency versions, fixture digest, fixed IDs, page/panel counts,
render dispatch counts, and output digests. Treat timings as environment-specific
observations.

### Recorded baseline

Environment: Python 3.12.14, Linux, fixture backend, `manga` preset, fixed
fixture UUIDs, four pages and twelve panels. Scenarios now cover init, cold
plan, replay, structural build, base export, fake one-panel render and accepted
panel export. Each scenario records five samples. The manifest IDs below are
reproducible because the fixture uses fixed IDs.

```json
{"backend": "fixture", "chapter_id": "14141414-1414-4141-8141-141414141415", "dependencies": {"langgraph": "1.2.24", "langgraph-checkpoint-sqlite": "3.1.3", "pydantic": "2.14.4"}, "direction_id": "aa44bd6e626ef820c53b450df4db65e75610a9ff54b7d7b03fb3cd3de817dedd", "fixture": "tests/fixtures/mvp-v1/chapter.md", "fixture_sha256": "a3b563988454e3d3335eac2eb119901632a4149846d21a7ead94663fddc88623", "output_manifest_id": "7a5d7904f647f7a6c35d726ddea565f24f12ce07fe665aa8967cfc6a3e50a54e", "page_count": 4, "panel_count": 12, "platform": "Linux-6.18.65-1-lts-x86_64-with-glibc2.44", "preset": "manga", "project_id": "14141414-1414-4141-8141-141414141414", "python": "3.12.14", "render_dispatches": [{"calls": {"fetch_output": 1, "observe": 3, "preflight": 1, "submit": 1}, "state": "published"}, {"calls": {"fetch_output": 1, "observe": 3, "preflight": 1, "submit": 1}, "state": "published"}, {"calls": {"fetch_output": 1, "observe": 3, "preflight": 1, "submit": 1}, "state": "published"}, {"calls": {"fetch_output": 1, "observe": 3, "preflight": 1, "submit": 1}, "state": "published"}, {"calls": {"fetch_output": 1, "observe": 3, "preflight": 1, "submit": 1}, "state": "published"}], "run_id": "14141414-1414-4141-8141-141414141416", "scenarios": [{"dispatch_attempts": 0, "median_ms": 7.7048059974913485, "samples_ms": [9.127763001743006, 7.506351998017635, 7.492746000934858, 7.7048059974913485, 7.8493189976143185], "scenario": "init"}, {"dispatch_attempts": 7, "median_ms": 94.99176499957684, "samples_ms": [94.99176499957684, 166.22907299824874, 91.14338899962604, 87.31757699933951, 97.27536600257736], "scenario": "cold_plan"}, {"dispatch_attempts": 0, "median_ms": 5.617716000415385, "samples_ms": [5.556359999900451, 6.0831429982499685, 5.627393999020569, 5.617716000415385, 4.917954000120517], "scenario": "plan_replay"}, {"dispatch_attempts": 0, "median_ms": 10.70354699913878, "samples_ms": [12.928357999044238, 10.70354699913878, 10.397919999377336, 10.34077099757269, 11.446851000073366], "scenario": "structural_build"}, {"dispatch_attempts": 0, "median_ms": 370.81833699994604, "samples_ms": [395.80367600137834, 378.38095299957786, 361.2868119998893, 363.944648001052, 370.81833699994604], "scenario": "base_export"}, {"dispatch_attempts": 5, "median_ms": 2029.4140609985334, "samples_ms": [2023.9421000005677, 2023.3643089995894, 2033.3498809995945, 2032.0332559967937, 2029.4140609985334], "scenario": "fake_panel_render"}, {"dispatch_attempts": 0, "median_ms": 220.70408600120572, "samples_ms": [259.2417720006779, 216.71512499960954, 216.6543509993062, 220.70408600120572, 221.9391690014163], "scenario": "accepted_panel_export"}], "schema_version": 1}
```

These are observations, not thresholds. Publication hashes above are
correctness evidence, not a latency target.

## Opt-in live smoke

No live provider or host call is part of CI. Record each row as **PASS**,
**FAIL** or **NOT TESTED** with the exact candidate SHA.

One bounded DeepSeek structured attempt requires fresh paid authorization and an
approved USD ceiling. The preflight refuses before dispatch when authorization,
endpoint, model, prices or the 512-input/64-output estimate are missing or over
budget. It never prints answer text or credentials.

```sh
NEMU_DEEPSEEK_LIVE=1 NEMU_LLM_PROVIDER=deepseek \
NEMU_DEEPSEEK_SMOKE_AUTHORIZED=1 \
NEMU_DEEPSEEK_SMOKE_MAX_USD=<approved-usd> \
NEMU_GENERATION_INPUT_PRICE_USD_PER_MILLION=<approved-input-rate> \
NEMU_GENERATION_OUTPUT_PRICE_USD_PER_MILLION=<approved-output-rate> \
  python -m pytest -o addopts= -q tests/test_deepseek_live.py
```

One real ComfyUI dispatch and a local replay:

```sh
NEMU_COMFYUI_LIVE=1 NEMU_RENDER_BACKEND=comfyui \
  NEMU_COMFYUI_LIVE_MODEL=CHECKPOINT \
  python -m pytest -o addopts= --allow-hosts=127.0.0.1 -q tests/test_comfyui_live.py
```

The ComfyUI smoke counts one actual `POST /prompt`, verifies the published PNG
through the normal reader, then repeats the exact options with the backend
disabled and asserts the same manifest/media with zero network activity. A
changed seed on the same draft ID must conflict without a request.

NEMU_MVP_LOOPBACK=1 isolates the installed loopback lifecycle:

```sh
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
