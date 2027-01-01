# NemuGraph

NemuGraph is a local-first, AI-assisted manga nemu (storyboard) harness. The
Core is a standalone Python process that owns creative structure, revisions,
generation boundaries, and deterministic structural composition. Krita remains
the editor; the Core does not embed a canvas or GUI.

This repository contains the foundation, domain/persistence, workflow-runtime,
panel-direction, structural-composition, and optional ComfyUI render milestones:
an installable offline Core, typed configuration, versioned v2 creative and
sidecar schemas, JSON/SQLite local storage with v1 read-through migration, a
read-only project-status graph, a durable checkpointed chapter workflow runtime
with offline stubs, a replaceable DeepSeek adapter behind a bounded
structured-generation gateway, an offline Structural Nemu SVG layout engine, and
an opt-in loopback ComfyUI render-draft backend, and deterministic layered page
export. Rendering is disabled by default and never replaces artist files,
revisions, approvals, or dialogue. It also exposes an authenticated loopback
editor API and a host-side Krita docker; the Core never embeds Qt, LibKis, or a
canvas, and Core code never reads or writes artist `.kra` files.

## Requirements

- Python 3.12 or newer (3.12 and 3.13 are tested)
- A local filesystem with hard-link support for exclusive publication
- SQLite 3.35 or newer (from the standard library)

## Install

Development installs resolve dependencies from the configured index:

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
# optional layered PNG/PDF/ORA export codecs
python -m pip install -e '.[dev,page-export]'
```

Release verification is hash-locked for Linux x86-64 on CPython 3.12 and 3.13:

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip download --require-hashes --only-binary=:all: \
  -r requirements/v1-linux-py312.txt -d wheelhouse
python -m pip install --no-index --find-links wheelhouse \
  --require-hashes -r requirements/v1-linux-py312.txt
python -m pip install --no-index --no-deps --no-build-isolation -e .
```

Use `requirements/v1-linux-py313.txt` on 3.13. The same commands reproduce the
non-editable wheel check and the fixture-backed CLI smoke; see
[Clean release verification environment](docs/v1-mvp.md#clean-release-verification-environment).
The locked environment includes the `dev`, `page-export` and `comfyui` extras;
everyday Core use does not require the provider or GPU extras.

Cold `nemu plan` needs a configured structured provider (DeepSeek); the offline
stub cannot publish direction. `tests/test_installed_cli_smoke.py` labels its
fixture setup separately and replays pinned IDs through the installed script
without provider dispatch.

## CLI

```sh
nemu --help
nemu --version
nemu config-check --env-file .env.example
nemu init --project-root ./project --title "Title" --chapter-title "Chapter 1"
nemu plan --project-root ./project --chapter-id <uuid> --revision-id <uuid> \
  --run-id <uuid> --script scripts/chapter.md [--story-only]
nemu build --project-root ./project --mode structural --direction-id <sha256>
nemu export --project-root ./project --structural-manifest-id <sha256> \
  --inputs scripts/page-export.json [--page N]
nemu editor prepare --project-root ./project --expected-head <uuid> \
  --structural-manifest-id <sha256> --export-id <sha256> \
  --bindings-out scripts/bindings.json
nemu workflow status --project-root ./project --run-id <uuid> --history 5
nemu structural-nemu --project-root ./project --direction-id <sha256>
nemu page-export --project-root ./project --structural-manifest-id <sha256> \
  --inputs scripts/page-export.json [--page N]
nemu render panel --help
nemu render concept --help
nemu render status --project-root ./project --draft-id <uuid>
nemu serve --project-root ./project --port 8765 --commands \
  --reviewer-id <uuid> --bindings-file editor-bindings.json
python -m nemu_graph --help
```

`config-check` validates configuration shape and precedence only. It does not
create a project, touch SQLite, bind a port, or contact a provider.

`nemu workflow start|status|resume` drives durable chapter runs through offline
stub stages. `--generation structured` replaces `script_parse`,
`narrative_plan`, and `continuity` with bounded, validated provider calls; add
`--script-path scripts/<file>.txt` to read an explicit artist script. Usage and
cost are available with `nemu workflow usage --project-root ./project --run-id
<uuid>`. See [Durable Workflow Runtime](docs/workflow-runtime.md).

`nemu workflow direction-start|direction-redirect|direction` produces typed,
renderer-neutral panel direction from a published story plan and continuity
artifact, stages each panel in one depicted segment, recomputes exactly one page
from a published parent, and reads only receipt-backed immutable manifests or
pages without a provider. See [Panel direction
(v1-08)](docs/workflow-runtime.md#panel-direction-v1-08).

`nemu catalog bootstrap` publishes an optional, versioned Visual Bible authoring
catalog before planning. Story-only planning can stop for an explicit concept
review; an approved visual revision is then passed to `nemu plan
--visual-revision-id`, which reuses the story and continuity artifacts and only
repins direction. See [V1 MVP Journey](docs/v1-mvp.md#optional-visual-bible-review-before-direction).

`nemu structural-nemu` derives a deterministic multi-page SVG storyboard from a
completed direction. It runs fully offline, reuses unchanged page objects by
content fingerprint, and writes an immutable chapter manifest under
`pages/exported/structural-nemu/`. Presets are `manga` (default) and `compact`;
no GPU, Krita, ComfyUI, provider, or concept approval is involved. See
[Structural Nemu](docs/structural-nemu.md).

`nemu page-export` assembles generated drafts, structural guides, panel borders,
balloons, SFX, author overlay snapshots, and paper as separate layers. It
publishes one OpenRaster `.ora`, PNG, PDF, layer map, source-text JSON, and a
manifest per page, with manifest-last visibility and deterministic bytes. Page,
panel, and RTL order are preserved; `.kra` files and the editorial sidecars are
never touched. See [Layered Page Export](docs/page-export.md).

`nemu render panel|concept|status|resume|cancel|media` creates or inspects one
immutable render-only draft. Starts require an explicit draft UUID, an exact
panel or brief selector, a checkpoint, an operator model-version label, seed, and
dimensions; `--regenerate-from` links an optional published parent without
replaying unrelated work. Published media is scrubbed, hash-verified, and read
back locally even when the backend is disabled. See [ComfyUI Render
Drafts](docs/comfyui-rendering.md).

Exit codes: `0` when the command returned a durable run status (including
`failed`; inspect `status`), `2` usage/validation/configuration failure, `1`
provider or storage failure outside the graph, `130` cancellation. The
structural command uses `2` for invalid/not-found/not-ready inputs and `1` for
storage or other operational failures. Render starts and resumes use `2` for a
pending/unresolved deadline as well as validation failures.

## Offline by default

No provider, renderer, project, or database is used unless code explicitly
selects one. Defaults are:

| Environment key | Default | Notes |
|---|---|---|
| `NEMU_WORKSPACE_ROOT` | `./workspaces` | Relative to the invocation directory; never created by the CLI. |
| `NEMU_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, or `ERROR`. |
| `NEMU_LLM_PROVIDER` | `disabled` | `disabled` or `deepseek`. |
| `NEMU_DEEPSEEK_API_KEY` | unset | Required only when DeepSeek is selected. |
| `NEMU_DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | HTTPS, no credentials, query, or fragment. |
| `NEMU_DEEPSEEK_MODEL` | `deepseek-flash` | Nonblank. |
| `NEMU_DEEPSEEK_THINKING_MODE` | `disabled` | `enabled` or `disabled`; structured JSON uses non-thinking by default. |
| `NEMU_RENDER_BACKEND` | `disabled` | `disabled` or opt-in `comfyui`. |
| `NEMU_COMFYUI_BASE_URL` | `http://127.0.0.1:8188` | HTTP loopback literal, explicit port, no credentials/path/query/fragment. |
| `NEMU_RENDER_CONNECT_TIMEOUT_SECONDS` | `3` | Bounded connect timeout. |
| `NEMU_RENDER_REQUEST_TIMEOUT_SECONDS` | `15` | Per-request bound. |
| `NEMU_RENDER_POLL_INTERVAL_SECONDS` | `1` | Observation/WS wait slice. |
| `NEMU_RENDER_TOTAL_WAIT_SECONDS` | `120` | Absolute command wait budget. |
| `NEMU_GENERATION_INPUT_TOKEN_CEILING` | `5120` | Conservative admission estimate per stage attempt. |
| `NEMU_GENERATION_OUTPUT_TOKEN_CEILING` | `1024` | Global fallback `max_tokens` per attempt. |
| `NEMU_GENERATION_STAGE_OUTPUT_TOKEN_CEILINGS` | `{"script_parse":2048,"narrative_plan":2048,"continuity":2048,"concept_brief":1024,"direction":4096}` | JSON object of per-stage output ceilings; omitted stages use the global fallback. |
| `NEMU_GENERATION_STAGE_TIMEOUT_SECONDS` | `30` | Includes waits and repairs. |
| `NEMU_GENERATION_REPAIR_CREDITS` | `1` | `0` or `1`. |
| `NEMU_GENERATION_THROTTLE_CREDITS` | `1` | `0` or `1`. |
| `NEMU_GENERATION_INPUT_PRICE_USD_PER_MILLION` | unset | Unset means unknown cost. |
| `NEMU_GENERATION_OUTPUT_PRICE_USD_PER_MILLION` | unset | Unset means unknown cost. |

Process environment values override an explicit `--env-file`. Unknown keys in
an explicit dotenv file are rejected. The checked-in example is
[.env.example](.env.example).

Logs are JSON Lines on stderr with a fixed allowlist of contextual fields. They
never include prompts, responses, URLs, paths, credentials, document text, or
raw exceptions.

## Example project data

Storage uses an explicitly selected project root:

```
project/
  project.json                     # workspace identity/display title (schema v1)
  scripts/                         # artist-authored input
  knowledge/                       # artist-authored references / Markdown sources
  visual-bible/                    # artist-authored notes and Markdown sources
  visual-bible/concepts/           # concept assets
  storyboard/revisions/<id>/       # Core-owned immutable snapshots + sidecars
  renders/                         # generated render files
  pages/layered/                   # generated layered SVG/OpenRaster assets
  pages/exported/                  # generated exports
  krita/                           # artist-owned .kra working files (never written)
  .nemu/assets/                    # immutable reference/concept blobs
  .nemu/render-recipes/            # optional trusted project API recipes
  .nemu/renders/live/              # immutable render objects and draft manifests
  .nemu/revision-review/           # sealed review baselines, candidates, members
  .nemu/review-checkpoints.sqlite3 # review-thread LangGraph saver
  .nemu/state.sqlite3              # publication, head, and render-draft journal
```

Creative structure lives in `storyboard/revisions/<revision_id>/storyboard.json`.
A published v2 revision also has `assets.json` (visual-bible catalog, source
provenance, immutable artifact metadata) and `editor-map.json` (ORA/`.kra`
associations and tagged layer/group bindings). `manifest.json` binds all three
sidecars by digest. SQLite owns publication and head state. Artist `.kra` files
are never written, replaced, deleted, or synchronized by Core.

A small v1 fixture lives in
[tests/fixtures/example-project](tests/fixtures/example-project), and a
two-page v2 authoring fixture with Markdown visual-bible sources lives in
[tests/fixtures/example-project-v2](tests/fixtures/example-project-v2). The
format contract is in [docs/project-format.md](docs/project-format.md).

Visual-development runs read explicit concept JSON from `visual_bible/inputs/`
and imported PNG sheets from `visual_bible/media/` (underscore tree, created by
the operator — distinct from the artist-authored `visual-bible/` Markdown
sources). Versioned samples live in
[tests/fixtures/visual_bible/v1](tests/fixtures/visual_bible/v1); the recipe,
review commands, and freshness rules are in
[docs/workflow-runtime.md](docs/workflow-runtime.md#visual-development-v1-07).

## Development

```sh
python -m pytest -q
python -m ruff check .
python -m ruff format --check .
python -m mypy src/nemu_graph
```

Tests run with sockets disabled. Provider tests use `httpx.MockTransport`; no
credentials, model downloads, services, or live AI requests are required.

## Documentation

| Guide | Description |
|-------|-------------|
| [Architecture](docs/architecture.md) | Process model, package boundaries, ownership, publication |
| [V1 MVP Journey](docs/v1-mvp.md) | Install, full CLI path, configuration, recovery, security, metrics, limitations |
| [Workflow Runtime](docs/workflow-runtime.md) | Durable chapter runs, resume, effects, recovery |
| [Review & Incremental Revision](docs/workflow-runtime.md#review-and-incremental-revision-v1-12) | Version-bound decisions, scoped invalidation, previews, retry accounting |
| [Structural Nemu](docs/structural-nemu.md) | Offline SVG layout command, geometry, manifests, selective reuse |
| [Layered Page Export](docs/page-export.md) | OpenRaster/PNG/PDF export, layer map, deterministic publication, Krita migration |
| [ComfyUI Render Drafts](docs/comfyui-rendering.md) | Optional local renderer, recipes, draft journal, hashes, retries, cancellation |
| [Project Format](docs/project-format.md) | Schemas, sidecars, migration, paths, artist ownership |
| [Krita Contract](docs/krita-contract.md) | Loopback API and editor mapping contract |
| [Krita Install](docs/krita-install.md) | Plugin packaging, install, compatibility matrix, bindings |
| [Krita Smoke](docs/krita-smoke.md) | Target-build GUI/layer acceptance checklist |

Design record: [ADR 0001: standalone Core](docs/adr/0001-standalone-core.md).

## License

CC0 1.0 Universal. See [LICENSE](LICENSE).
