# V1 release evidence

Status: **measured at candidate `e8b167d76d5e8b6a843cb505c33dec2e34e0307b`**.
Verdict: **NOT VERIFIED** — Krita 6.0.5 host actions pass, but live ComfyUI and
full native HTTP/GUI legs are `NOT TESTED`.

This file is the single release record for NemuGraph V1. The matrix below is
frozen by Task 9. Task 10 builds exclusively from `git archive` of the candidate
SHA, runs the gates, and replaces the pending rows with measurements. Until a
row names a candidate SHA, it is not release evidence.

## Evidence classes

| Class | Meaning |
|---|---|
| `offline` | Socket-disabled suite, fixtures, fake providers, deterministic artifacts. |
| `loopback` | Isolated real loopback process through the installed wheel. |
| `native-host` | Real Krita 6.0.5 Linux host with the packaged plugin. |
| `live-service` | Real ComfyUI 0.47.0 or an explicitly authorized DeepSeek call. |
| `historical` | A dated observation from an older SHA or environment; never current acceptance. |

## Primary audit and planning baseline

- Audit: **NemuGraph V1 — Independent Acceptance Audit**, 2026-12-03, OpenCode
  session `ses_dc26b9accffe4kXhqWTrbxegs4`, message
  `msg_23d9cea39001yz7sWr02QQK0UT` (assistant text SHA-256
  `2c15e8a98bf971adfa4352aaa2b101a37dca901348ceaae28564695ed7656855`).
- Audited revision: `a36dbecc00145fffc5cb3af354c37cdf74dc440a` (branch `main`),
  no tracked edits. Audit verdict: **NOT VERIFIED** for full V1; no P0 in the
  exercised paths.
- Planning baseline for this bundle: the same SHA. Rediscovery at planning time
  reproduced four strict mypy `unused-ignore` errors with the exact no-cache
  command.
- Historical preflight: [V2 V1 readiness preflight](../.ai-factory/plans/v2-01-v1-compatibility-foundation/index.md#v1-readiness-preflight)
  at `783b3b6ac59c0b317d2dbbd6ba465e410c65a7d5` plus local changes.

The audit report was delivered in chat; there is no committed
`V1_ACCEPTANCE_AUDIT.md`. The V2 preflight is a separate historical artifact and
is not a clean release result.

## Audit crosswalk

Disposition values: `confirmed`, `resolved on candidate`, `still unverified`,
`out of V1 scope`.

| Area | Audit / preflight observation | Current reproduction or test | Owner | Disposition |
|---|---|---|---|---|
| Strict typing | Audit ran `python -m mypy src/nemu_graph` and reported PASS; preflight ran `.venv/bin/mypy --cache-dir /dev/null src/nemu_graph` and found four errors. Planning rerun at `a36dbec` with mypy 1.20.2 found four `unused-ignore` errors in 121 files (`revision_reviews.py:235,1400`, `local_api_commands.py:487`, `local_api.py:57`). | Task 2 reruns the exact command; no strictness change. | Task 2 | confirmed |
| Clean install / unsupported minor | 3.12 passed 1,118 tests with 5 skips. Local 3.13 lacked page-export codecs (57 failures, 1,046 passes, 5 skips); no distinct 3.13 logic failure established. No locked resolution or isolated wheel test. | Hash-locked 3.12/3.13 source and wheel installs plus the full suite; Task 3/10. | Task 3 | resolved on candidate (development run; Task 10 republishes) |
| Installed CLI | Cold `nemu plan` failed with `generation_not_configured`; the offline stub produced no buildable direction. Fixture injection produced four RTL pages and twelve panels, verified exports, and byte-identical rebuilds. | Installed-wheel fixture journey on `tests/fixtures/mvp-v1/chapter.md`; cold provider-disabled negative case; Task 4/10. | Task 4 | resolved on candidate (development run; Task 10 republishes) |
| Packaged Docker / save / host | The old 5.2.13 claim contradicted unchecked steps. On 2026-12-04 the acceptance target was deliberately changed to Krita 6.0.5, which is installed on this host. Shipping-path defects were reported for default construction, bindings, callback order and explicit save/recovery. | Task 5 repairs shipped contracts; the Krita 6.0.5 native run covers probe, plugin import, docker construction, ORA import, KRA save/reopen, additive draft and sync planning. | Task 5, Task 6 | resolved on candidate for tested host actions; HTTP/GUI legs still unverified |
| Panel mapping / async / concept | Preflight reported shipped defects in registration, delayed callbacks and concept round authority. Existing fake-host tests hide delayed callbacks and disconnect before completion. | Task 5 delayed-callback, stale-epoch and concept-round regressions. | Task 5 | resolved on candidate |
| Layered artifact spec | API OpenAPI equality and 27 routes passed; both generator and checked artifact can be wrong together. Runtime `layeredArtifact` serves ORA/SVG bytes while the spec advertises JSON. | Task 5 runtime/spec binary parity with digest and media-type fixtures. | Task 5 | resolved on candidate |
| Review identity / replay | Terminal review identity bypass was not covered; exact actor/body/run/interrupt mismatches and CLI/API concurrency were unproven. | `tests/test_local_api_decisions.py` terminal CLI replay, isolated mismatch copies, and cross-process gate race. | Task 1 | resolved on candidate |
| Review recovery | Existing tests cover process-crash recovery and replay, but not a same-workspace CLI/API race. | Task 1 race pre-reserves the API command, starts installed `nemu review decide`, and holds the gate seam at the invocation boundary. | Task 1 | resolved on candidate |
| ComfyUI live | No live server result; mocks cover unavailable and ambiguous outcomes. | Opt-in test now counts one real `POST /prompt`, verifies the published PNG and proves zero-dispatch replay; no local server was available for this candidate, so the live row is NOT TESTED. | Task 7 | still unverified |
| DeepSeek live | No live result; the legacy opt-in request had only a post-response length assertion. No authorization or budget was recorded. | Bounded `generate_structured` smoke plus socket-disabled authorization, endpoint, price, over-budget and metering negatives; paid execution was not authorized, so the live row is NOT TESTED. | Task 8 | still unverified |
| Architecture / roadmap / status docs | P2 findings: stale architecture, roadmap and v1-14 status; contradictory Krita/API/release claims. | Task 9 reconciles docs, roadmap numbering and v1-14 implementation status. | Task 9 | confirmed |
| Native host acceptance | The audit host ran Krita 6.0.5 but the old target was 5.2.13. | Target changed to Krita 6.0.5; the native run passes host probe, plugin import, docker construction, page-3 ORA import, KRA save/reopen, additive draft and sync planning/pending. Interactive selection and HTTP rerender/concept/export remain separately unverified. | Task 6, Task 10 | partially resolved on candidate |

## Candidate matrix (frozen by Task 9)

Candidate SHA: `e8b167d76d5e8b6a843cb505c33dec2e34e0307b` (branch `main`).

Freeze rules:

- The candidate is the `main`-branch commit that contains Tasks 1–9 and this
  frozen matrix. Untracked V2 planning files are excluded.
- Task 10 builds exclusively from `git archive "$candidate_sha"` into a clean
  directory; measurements are kept outside that tree until publication.
- The attestation commit adds only this evidence file and the Task 10 progress
  checkbox; it names the already-tested source artifact explicitly.

| Required gate | Linux 3.12 | Linux 3.13 | Evidence class | Status |
|---|---|---|---|---|
| Hash-checked dependency install | PASS | PASS | offline | 60 pins per minor; `pip check` clean |
| Full socket-disabled suite | PASS: 1,135 passed, 6 skipped | PASS: 1,135 passed, 6 skipped | offline | from `git archive` at the candidate SHA |
| Exact strict mypy, Ruff lint and formatter | PASS | PASS | offline | mypy 1.20.2, 121 files; 270 files formatted |
| Installed-wheel fixture journey | PASS | PASS | offline | 1 journey test each; wheel `488e532a...` |
| Isolated real loopback CLI lifecycle | PASS: 3 tests | PASS: 3 tests | loopback | installed wheel, real 127.0.0.1 and fixture release server |
| Review identity / race / packaged editor regressions | PASS | PASS | offline | part of the full suite |
| Real Krita 6.0.5 host probe/import/save/reopen/append/sync-plan | PASS | n/a | native-host | 16 nodes/7 groups imported; 18 layers after additive draft; pending sync survived save/reopen |
| Real Krita 6.0.5 HTTP rerender/concept/export and interactive GUI | NOT TESTED | n/a | native-host | not exercised in the headless `kritarunner` run |
| Real ComfyUI 0.47.0 publish and replay | NOT TESTED | n/a | live-service | no compatible local server available |
| Authorized budgeted DeepSeek structured smoke | NOT TESTED | optional | live-service | no current paid authorization |

## Recorded commands

| Date | SHA / scope | Command | Result |
|---|---|---|---|
| 2026-12-04 | `a36dbec` planning baseline | `.venv/bin/mypy --cache-dir /dev/null src/nemu_graph` | FAIL: 4 `unused-ignore` errors, 121 files, mypy 1.20.2 |
| 2026-12-04 | `a36dbec` + Task 1/2 worktree (dirty) | `.venv/bin/mypy --cache-dir /dev/null src/nemu_graph` | PASS: no issues, 121 source files, mypy 1.20.2, Linux x86-64, exit 0 |
| 2026-12-04 | `a36dbec` + Task 1/2 worktree (dirty) | `.venv/bin/ruff check --no-cache .` / `.venv/bin/ruff format --no-cache --check .` | PASS: all checks; 267 files formatted |
| 2026-12-04 | worktree (dirty), fresh CPython 3.12.14 lock env | `pip download --require-hashes` + `pip install --no-index --require-hashes` + editable source install | PASS: 60 pins, `pip check` clean |
| 2026-12-04 | worktree (dirty), fresh CPython 3.12.14 lock env | `PYTHONDONTWRITEBYTECODE=1 python -m pytest -p no:cacheprovider -q` | PASS: 1,121 passed, 5 skipped |
| 2026-12-04 | worktree (dirty), fresh CPython 3.12.14 lock env | exact strict mypy / Ruff lint / Ruff format | PASS |
| 2026-12-04 | worktree (dirty), fresh CPython 3.12.14 lock env | `NEMU_MVP_LOOPBACK=1 pytest -o addopts= --allow-hosts=127.0.0.1 tests/test_mvp_loopback.py` | PASS: 2 tests |
| 2026-12-04 | worktree (dirty), fresh CPython 3.13.15 lock env | `pip download --require-hashes` + `pip install --no-index --require-hashes` + editable source install | PASS: 60 pins, `pip check` clean |
| 2026-12-04 | worktree (dirty), fresh CPython 3.13.15 lock env | `PYTHONDONTWRITEBYTECODE=1 python -m pytest -p no:cacheprovider -q` | PASS: 1,121 passed, 5 skipped |
| 2026-12-04 | worktree (dirty), fresh CPython 3.13.15 lock env | exact strict mypy / Ruff lint / Ruff format | PASS |
| 2026-12-04 | worktree (dirty), fresh CPython 3.13.15 lock env | `NEMU_MVP_LOOPBACK=1 pytest -o addopts= --allow-hosts=127.0.0.1 tests/test_mvp_loopback.py` | PASS: 2 tests |
| 2026-12-04 | worktree (dirty), built `nemu_graph-0.1.0-py3-none-any.whl` | non-editable wheel install on 3.12 and 3.13 lock envs, `pip check`, `nemu --version`, `nemu config-check`, `RenderRecipeRepository.load("baseline-v1")` | PASS; wheel SHA-256 `63ac21018d585cffd5b287b4af78d4e871db385b4fe028104da56a414ac9d815` (development build) |
| 2026-12-04 | worktree (dirty), editable `.venv` | `pytest -q tests/test_installed_cli_smoke.py` | PASS: installed console script initializes, replays, builds 4 pages/12 panels, exports ORA/PNG/PDF, prepares bindings; bad selector leaves output unchanged |
| 2026-12-04 | worktree (dirty), non-editable wheel venv | `NEMU_INSTALLED_WHEEL=1 pytest -q tests/test_installed_cli_smoke.py` | PASS; package origin under the wheel venv `site-packages` |
| 2026-12-04 | worktree (dirty), editable and wheel venvs | `NEMU_MVP_LOOPBACK=1 pytest -o addopts= --allow-hosts=127.0.0.1 tests/test_mvp_loopback.py` | PASS: 2 tests each; installed `nemu serve`, health/auth, SIGTERM, SIGINT, token rotation, command-mode bindings |
| 2026-12-04 | worktree (dirty), offline | `pytest -q tests/test_local_api_contract.py` | PASS: layered-artifact ORA/SVG bytes match runtime media type, length, digest and regenerated OpenAPI |
| 2026-12-04 | worktree (dirty), offline | `pytest -q tests/test_krita_plugin_contract.py tests/test_krita_page_actions.py tests/test_krita_workspace_binding.py tests/test_krita_concept_actions.py` | PASS: delayed reserve/execute, failed reservation, load-job missing/unreachable/terminal, stale concept round, exact panel bindings, default adapter, one submit path |
| 2026-12-04 | worktree (dirty), offline | `pytest -q tests/test_krita_api_end_to_end.py tests/test_local_api_decisions.py tests/test_local_api_reads.py tests/test_local_api_jobs.py` | PASS: 43 API/editor tests |
| 2026-12-04 | worktree (dirty), isolated loopback | `NEMU_MVP_LOOPBACK=1 pytest -o addopts= --allow-hosts=127.0.0.1 tests/test_mvp_loopback.py` | PASS: 3 tests; fixture release server publishes one panel draft and exact same-ID replay still reports one fake submit |
| 2026-12-04 | worktree (dirty), offline | `pytest -q tests/test_comfyui_backend.py tests/test_render_cli.py tests/test_comfyui_live.py` | PASS: 2 skipped live cases; offline reconciliation and artifact contracts pass |
| 2026-12-04 | worktree (dirty), offline | `pytest -q tests/test_providers.py tests/test_deepseek_live.py` | PASS: 1 skipped live case; authorization, endpoint/model, price, over-budget, incomplete-metering and no-redirect cases pass |
| 2026-12-04 | `a36dbec` planning baseline | `python -m pytest -q tests/test_local_api_decisions.py tests/test_mvp_restart.py tests/test_project_state_gate.py tests/test_revision_review_cli.py` | PASS: 21 tests |
| 2026-12-04 | `e8b167d` archive, CPython 3.12.14 | `pip download --require-hashes` + `pip install --no-index --require-hashes` + editable source + full pytest + exact mypy + Ruff | PASS: 60 pins, `pip check` clean, 1,135 passed / 6 skipped |
| 2026-12-04 | `e8b167d` archive, CPython 3.13.15 | same locked source procedure | PASS: 60 pins, `pip check` clean, 1,135 passed / 6 skipped |
| 2026-12-04 | `e8b167d` archive, 3.12/3.13 wheel venvs | build wheel, install with `--no-index --no-deps`, `pip check`, `nemu --version`, `nemu config-check`, installed journey | PASS both; wheel SHA-256 `2fde830e7f28c0963f406ad2a74b1a367875210022e0a86c2a4891b14e203885` |
| 2026-12-04 | `e8b167d` archive, 3.12/3.13 wheel venvs | `NEMU_MVP_LOOPBACK=1 pytest -o addopts= --allow-hosts=127.0.0.1 tests/test_mvp_loopback.py` | PASS: 3 tests each |
| 2026-12-04 | `e8b167d` archive | `python plugins/krita/package_plugin.py --output nemugraph-krita-v1.zip` | PASS: 39,239 bytes, 14 members, SHA-256 `421315a2188b5bc95320c1d2edcf552d529f6158b7f51a124c110b75c6631849` |
| 2026-12-04 | `e8b167d` candidate host | Krita 6.0.5 host probe via `kritarunner` | PASS: Krita 6.0.5, Python 3.14.10, Qt/PyQt 6.12.1; annotation, UUID and BGRA pixel round-trips |
| 2026-12-04 | `e8b167d` candidate host | Krita 6.0.5 plugin import, docker construction, page-3 ORA import/save/reopen/additive draft/sync plan | PASS: 16 nodes/7 groups, 18 layers after draft, pending annotation persisted; `setActiveNode` needs the manual fallback |
| 2026-12-04 | `e8b167d` candidate host | ComfyUI 0.47.0 live / authorized DeepSeek | NOT TESTED: no compatible ComfyUI server, no paid authorization |

## Frozen candidate measurements

- Candidate: `e8b167d76d5e8b6a843cb505c33dec2e34e0307b` on `main`.
- Date: 2026-12-04 UTC. Platform: Linux x86-64.
- Source method: `git archive "$candidate_sha"` into a clean directory; untracked
  V2 planning files were excluded. Measurements were kept outside that tree.
- Interpreters/tools: CPython 3.12.14 and 3.13.15, pytest 9.2.0, mypy 1.20.2,
  Ruff 0.17.6, pip 26.3.
- Project wheel: `nemu_graph-0.1.0-py3-none-any.whl`, SHA-256
  `2fde830e7f28c0963f406ad2a74b1a367875210022e0a86c2a4891b14e203885`.
- Plugin zip: `nemugraph-krita-v1.zip`, 39,239 bytes, 14 members, SHA-256
  `421315a2188b5bc95320c1d2edcf552d529f6158b7f51a124c110b75c6631849`.
- Offline suite: 1,135 passed, 6 skipped on both minors. Loopback: 3 passed on
  both minors. Installed-wheel journey: 1 passed on both minors.
- Native host: Krita 6.0.5 host probe, plugin import, docker construction,
  page-3 ORA import, KRA save/reopen, additive draft append and sync
  planning/pending pass. HTTP rerender/concept/export and interactive
  `setActiveNode` remain **NOT TESTED** in the headless run.
- ComfyUI: no compatible loopback server was available. **NOT TESTED**.
- DeepSeek: no current paid authorization or approved budget. **NOT TESTED**.

### Krita 6.0.5 native run (2026-12-04)

- Host: KDE Krita `6.0.5`, embedded CPython `3.14.10`, Qt/PyQt `6.12.1`,
  Linux x86-64.
- Bindings: distribution `python-pyqt6` package; the plugin supports PyQt6 and
  keeps the PyQt5 fallback for Krita 5.
- Entry point: `kritarunner -s <operator-module>` imported the checked-in
  `plugins/krita` package and the exact page-3 ORA generated by
  `tests/test_page_export_cli.py::test_krita_acceptance_package`.
- Host probe: `createDocument`, annotation round-trip, layer UUID round-trip and
  BGRA pixel readback pass.
- Plugin: `nemugraph`, client, docker, extension and `krita_host` import;
  `NemuGraphDocker()` constructs; `QtTransport` selects Qt 6. A live loopback
  `ApiClient`/`QtTransport` capabilities call returned API v1 with the read-only
  extension and ORA/SVG media types.
- Page: 960×1440 ORA verifies and imports as 16 nodes / 7 groups. KRA save,
  close and reopen preserve the annotation, page identity and all 16 layer UUIDs.
- Draft: one hidden generated draft appends under `Generated Drafts`; save/reopen
  keeps 18 layers, the generated owner and every prior UUID.
- Sync: native sync planning returns `can_sync` with one command; the pending
  annotation and artist save ID survive save/reopen.
- Known failure: `setActiveNode` did not stick in the headless run; the manual
  Layers-docker selection fallback remains required.
- Not exercised in this run: HTTP command routes (rerender/concept/export)
  through the docker and interactive GUI selection.

## Verdict

**NOT VERIFIED.** Offline, installed-wheel, loopback and Krita 6.0.5 host-action
readiness pass at the frozen candidate. The required real ComfyUI publish/replay
gate still has no acceptable evidence; the Krita 6.0.5 HTTP rerender/concept/
export and interactive GUI legs were not exercised; and the optional paid
DeepSeek smoke was not authorized. Required rows that were not run prevent a
positive V1 verdict. Narrower offline and host-action readiness is reported above
and is not a full V1 acceptance.
