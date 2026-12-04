# Phase 2: Reproduce installation and run the installed CLI

Plan: [index.md](index.md)  
Tasks: 3–4  
Depends on: Tasks 1–2

## Objective

Make a clean dependency install reproducible and exercise the shipped `nemu` executable against a checked-in chapter with the providers disabled.

## Current-Code Evidence

| Path | Anchor | Relevance |
|---|---|---|
| `pyproject.toml` | `[build-system]`, `[project.scripts]`, package data and pytest socket options | `nemu` resolves to `nemu_graph.cli:main`; recipe JSON is required wheel data; CI extras are `dev,page-export,comfyui`. |
| `.github/workflows/ci.yml` | offline matrix and loopback job | Current editable installs resolve dependency ranges anew on 3.12 and 3.13. |
| `tests/mvp_support.py`; `tests/test_mvp_e2e.py` | `run_cli`, `plan_fixture`, `test_public_cli_journey_from_empty_root` | Existing fixtures generate the actual persisted direction via injected service; `main(args)` is in-process. |
| `src/nemu_graph/transport/mvp_planning.py` | `plan_chapter` and lazy service | Persisted plan/continuity/direction are validated before any provider use on exact replay. |
| `tests/test_mvp_loopback.py` | `_start`; server lifecycle cases | Real loopback is independently opt-in and must not expand offline test networking. |

## Files to Change

| Path | Action |
|---|---|
| `requirements/v1-linux-py312.txt`, `requirements/v1-linux-py313.txt` | New version-and-hash locks for Linux x86-64; cover runtime, test/build tooling and both extras. |
| `.github/workflows/ci.yml` | Apply per-minor constraints, add the installed-wheel smoke, keep offline and localhost execution separate. |
| `README.md`, `docs/v1-mvp.md` | Document canonical release verification and single fixture-backed smoke invocation. |
| `tests/test_installed_cli_smoke.py` | New executable-level regression using existing fixture helpers for setup only. |
| `tests/test_mvp_loopback.py` | Run `serve` through the installed script, without forced source imports. |

## Task 3: Reproduce clean installation

### Intent and requirement evidence

The user requires a documented clean install and the full offline suite; preserve `pyproject.toml` package metadata and supported CI minors while pinning the release verification resolution.

### Implementation steps and contracts

1. For each Linux x86-64 CI Python minor, resolve in a fresh seed venv from `.[dev,page-export,comfyui]` plus `build`, `setuptools`, `wheel` and `pip`. Capture exact direct/transitive versions via `pip list --format=freeze`, excluding NemuGraph. Download wheels only for those pins and record their SHA-256 in `name==version --hash=sha256:<digest>` lock lines. Record how to regenerate and the runner platform; do not store index credentials, machine paths or source distributions. Task 3 may use implementation files and label development results as such; only Task 10 verifies a committed source archive.
2. In the verification procedure provision dependencies with `python -m pip download --require-hashes --only-binary=:all: -r "$lock" -d "$wheelhouse"`. In each fresh venv install dependencies with `--no-index --find-links "$wheelhouse" --require-hashes -r "$lock"`. In the source `.venv`, install the local source with `python -m pip install --no-index --no-deps --no-build-isolation -e .` and build using `python -m build --wheel --no-isolation`. Hash the project wheel; in the second venv separately install that exact wheel with `--no-index --no-deps` after verifying its digest. Compare the installed distribution metadata and active dependency closure for `dev,page-export,comfyui` against the lock (including extras, which `pip check` alone does not enforce), then run `pip check`, `nemu --version`, `nemu config-check`, and `RenderRecipeRepository(Workspace(root)).load("baseline-v1")` on a disposable root. Use an external working directory and no `PYTHONPATH`. Mirror the same per-minor setup in CI; once provisioned, no index fallback.
3. Document copyable setup lines with concrete constraints paths, both modes (verification checkout and non-editable wheel), and how to invoke Task 4. Retain base-only and optional extras instructions with clear scope; avoid making the GPU/provider extras mandatory for everyday Core use.

### Errors and logging

Report resolver and missing-wheel/package-data failures before testing; publish the Python minor, pip version, dependency set and wheel SHA-256, never index credentials. Keep Linux verification pins separate from broad runtime metadata.

### Tests, verification and acceptance

- From each fresh source venv run `PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider -q`, exact Task 2 mypy, Ruff lint and formatter. Run `NEMU_MVP_LOOPBACK=1 .venv/bin/python -m pytest -o addopts= --allow-hosts=127.0.0.1 -p no:cacheprovider -q tests/test_mvp_loopback.py` separately. Check default skips by reason.
- A second environment can replay the documented resolution; non-editable wheel is importable and `nemu` runs outside the source directory. Missing extras or an unavailable pinned dependency fail the gate.

## Task 4: Exercise the installed `nemu` entry point

### Intent and requirement evidence

Use the user-permitted fixture-backed CLI smoke. The representative input is `tests/fixtures/mvp-v1/chapter.md`; current in-process invocation is useful coverage but cannot establish the console-script contract.

### Implementation steps and contracts

1. In `tests/test_installed_cli_smoke.py`, follow `tests/test_cli.py::NEMU_SCRIPT` to resolve `nemu` beside `sys.executable`; fail if absent. Run subprocesses with captured output, bounded timeout, explicit expected exit and a minimal environment with `NEMU_LLM_PROVIDER=disabled`, `NEMU_RENDER_BACKEND=disabled`, and no inherited `PYTHONPATH`, credentials, tracing or project overrides. Use a disposable directory outside the source tree. In the wheel job assert package origin under that venv's `site-packages` both for fixture setup and a clean same-environment interpreter probe. Keep existing production CLI behavior.
2. Run `nemu --help`, `nemu --version`, then `nemu init --project-root <temp-root> --title "NemuGraph MVP" --chapter-title "The Last Bus"`; parse IDs from JSON. Use `mvp_support.plan_fixture` for cold fixture generation. Run installed `nemu plan --project-root … --chapter-id … --revision-id … --run-id … --script scripts/chapter.md --max-pages 12` and assert `completed` and the same direction ID. Run installed `build --mode structural`, `export --structural-manifest-id … --inputs scripts/page-export.json` using `support.write_page_export_request`, and `editor prepare --expected-head … --structural-manifest-id … --export-id … --bindings-out scripts/bindings.json --presets scripts/presets.json`. Write validated fixture presets using `docs/krita-install.md`: `render_preset` with `baseline-v1`, fixture model/version, 512×512 and seed 4242, and `export_preset` referencing `scripts/page-export.json`. Task 6 consumes these bindings. Derive downstream selectors from prior JSON.
3. Assert actual SVG, ORA, PNG, PDF and binding artifacts through existing verification/readers; assert manifest/member digest agreement, chapter/page bindings and the four-page/twelve-panel fixture result. Repeat build/export before editor preparation, comparing IDs and immutable bytes. Before fixture setup, assert cold provider-disabled `plan` fails with `generation_not_configured` and produces no buildable direction; use a distinct run ID so that failure cannot affect fixture setup. Add a bad selector case for stable nonzero exit and no new output. Document precisely that ordinary cold CLI planning needs DeepSeek, cold demo planning is fixture setup, and installed `nemu plan` is a provider-disabled replay.
4. Route **both** loopback tests through `_start`, including `test_loopback_health_and_graceful_stop` which launches its own source process today. Use installed `nemu serve`, the scrubbed environment, a disposable working directory and port 0. Bound the startup handshake with a deadline-aware reader (the existing blocking `readline` can outlive the deadline), and always drain/terminate the process on timeout or assertion failure without dumping tokens. Retain auth, SIGTERM/SIGINT and token rotation checks and generated bindings for command mode. Run the isolated command separately in the wheel venv.

### Errors and logging

Identify failing command verb, exit and safe code only; no raw `stderr` or environment dump in release evidence. The fixture publishes no live evidence and does not launch an HTTP listener.

### Tests, verification and acceptance

- Name the journey `test_installed_nemu_fixture_journey`; run `<wheel-venv>/bin/python -m pytest -p no:cacheprovider -q tests/test_installed_cli_smoke.py` from the candidate source root so fixture files are available. Each `nemu` child executes outside that root. Gate both editable CI coverage and the separate non-editable run.
- The installed executable initializes, replays, builds, exports and prepares real persisted fixture artifacts with zero provider dispatch; the failure case leaves published output intact.

## Phase Risks and Mitigations

An editable install can mask missing package data and source imports; the non-editable wheel check and external child working directory are mandatory. Fixture injection is limited to setup and explicitly labeled.

## Phase Completion Checklist

Fresh installs, static/offline/loopback gates and the documented fixture-backed installed CLI smoke all pass. Update `index.md` only after verification.
