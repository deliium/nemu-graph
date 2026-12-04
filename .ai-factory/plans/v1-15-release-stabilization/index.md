<!-- aif:plan-mode:ultra -->
# Ultra Implementation Plan: v1-15-release-stabilization

Mode: ultra  
Branch: `main`  
Created: 2026-12-04  
Planning baseline: `a36dbecc00145fffc5cb3af354c37cdf74dc440a`

## Original Request

v1-15-release-stabilization

Plan the final V1 stabilization and acceptance work for NemuGraph.

Use the existing independent V1 acceptance audit as the primary evidence source.

Goals:
1. Reconcile previous V2 preflight findings with the current audit.
2. Verify strict mypy using the exact previously failing command.
3. Make fresh-environment installation and testing reproducible.
4. Add a public offline demo or fixture-backed CLI smoke test.
5. Verify the installed nemu entry point end-to-end.
6. Validate the real Krita 6.0.5 workflow and preserve artist edits.
7. Verify one live ComfyUI render and safe replay.
8. Add an optional budget-limited DeepSeek smoke test.
9. Correct contradictory Krita, API, roadmap and release documentation.
10. Record release evidence against an exact Git SHA.

Constraints:
- No V2 implementation.
- No new Git branches or worktrees.
- All changes remain on main.
- Preserve the existing architecture.
- Fix confirmed defects rather than speculating.
- Never report simulated tests as real integration evidence.
- Never submit paid API calls without authorization.

Acceptance:
- Full offline automated suite passes.
- Mypy and Ruff checks pass.
- Documented installation works in a clean environment.
- CLI demo runs end-to-end.
- Real Krita editing does not lose artist corrections.
- ComfyUI and DeepSeek live checks are recorded as PASS,
  FAIL or NOT TESTED.
- V1 release verdict is evidence-based.

Create the ultra plan with the exact name:
v1-15-release-stabilization

## Settings

- Testing: yes; socket-disabled default, isolated real loopback and opt-in integrations.
- Logging: verbose diagnostic events with only allowlisted fields.
- Docs: yes; mandatory documentation checkpoint before candidate freeze.
- Git: `main`, no branches or worktrees; no implicit push. Existing untracked V2 planning files are unrelated to the release candidate.

## Roadmap Linkage

Milestone: "v1-15-release-stabilization"  
Rationale: The existing roadmap predates this stabilization milestone; the v1-14 ledger is the predecessor and Task 9 aligns the roadmap to tracked V1 work and its acceptance state.

## Primary Evidence

**NemuGraph V1 — Independent Acceptance Audit**, 2026-12-03, OpenCode session `ses_dc26b9accffe4kXhqWTrbxegs4`, message `msg_23d9cea39001yz7sWr02QQK0UT` (assistant text SHA-256 `2c15e8a98bf971adfa4352aaa2b101a37dca901348ceaae28564695ed7656855`). The report was delivered in chat; there is no committed `V1_ACCEPTANCE_AUDIT.md`. It audited `main` at `a36dbecc00145fffc5cb3af354c37cdf74dc440a` with no tracked edits and concluded **NOT VERIFIED** for full V1; no P0 was found in the exercised paths.

| Audit finding | Planning disposition |
|---|---|
| P1-1 / P2-5: cold `nemu plan` failed with `generation_not_configured`; the offline stub produced no buildable direction. Fixture injection did yield four RTL pages and twelve panels, verified exports and byte-identical rebuilds. | State the provider requirement and add the checked-in fixture-backed smoke as the audit's explicit alternative. Exercise the non-editable installed executable with fixture cold setup and real CLI plan replay/build/export/bindings. |
| P1-2: the old 5.2.13 claim contradicted unchecked steps; the audit host had 6.0.5. | The acceptance target changed to Krita 6.0.5 on 2026-12-04 at the operator's request. Preserve the December 2 5.2.13 Xvfb evidence as historical. Repair independently confirmed shipped defects and record current 6.0.5 host evidence. |
| P1-3 / P2-4: 3.12 passed 1,118 tests with 5 skips; local 3.13 lacked page-export codecs (57 failures, 1,046 passes, 5 skips). No distinct 3.13 logic failure was established; no locked resolution or isolated wheel test. | Pin complete verification environments for existing CI minors and verify both clean builds. Keep runtime extras optional; full test installation includes them. |
| Audit used `python -m mypy src/nemu_graph` and reported PASS. The V2 preflight used `.venv/bin/mypy --cache-dir /dev/null src/nemu_graph` and reported four errors. | The exact latter command was rerun at the audit SHA with mypy 1.20.2: four `unused-ignore` errors across 121 files. Treat exact strict gate as FAIL at baseline; preserve both historical observations. |
| API OpenAPI equality and 27 routes passed; the V2 preflight flagged binary payload mismatch. | Generator and checked artifact can agree and both be wrong. Confirmed `layeredArtifact` runtime ORA/SVG vs spec JSON; also close terminal review identity bypass and prove CLI/API concurrency. `workspace_binding.py` and test are now tracked, so the older missing-file finding is resolved for source but still checked in the plugin zip. |
| P2-1 to P2-3: stale architecture, roadmap and v1-14 status. No live DeepSeek, ComfyUI or supported native host acceptance. | Correct claims independently of service availability, then record exact-SHA results with provider/target scope visible. |

## Requirements Reconciliation

Authority: the original request defines acceptance, payment and scope; the independent audit is primary evidence for what was observed. The [V2 V1 Readiness Preflight](../v2-01-v1-compatibility-foundation/index.md#v1-readiness-preflight), at `783b3b6ac59c0b317d2dbbd6ba465e410c65a7d5` plus local changes, supplies historical regressions to reproduce. The [v1-14 Definition of Done](../v1-14-end-to-end-mvp/index.md#definition-of-done), `.ai-factory/RULES.md`, and current persisted/API contracts constrain behavior. Neither planning status nor historical test results certify a new build.

| Decision / supported combination | Source anchor | Verification evidence |
|---|---|---|
| Cold planning with providers disabled reports the existing fixed error; the public fixture smoke seeds via the existing fixture provider and replays pinned IDs through the actual installed console script without dispatch. Default workflows and machine-readable payloads stay stable. | Audit P1-1/P2-5; `tests/mvp_support.py::plan_fixture`, `transport/mvp_planning.py::plan_chapter` | Task 4 negative operation plus clean wheel journey on `tests/fixtures/mvp-v1/chapter.md`, all build/export IDs and member hashes. |
| Optional runtime extras vs full release-tooling environment. Only the version- and hash-locked installation is used for suite acceptance. | Audit P1-3/P2-4; `[project.optional-dependencies]`; CI | Clean 3.12/3.13 installs, wheel recipe and extras closure, exact strict mypy, socket-disabled tests and real loopback through the installed wheel. |
| Read-only by default; authenticated commands require explicit opt-in/reviewer. Artifact detail receives binary ORA/SVG; collection remains JSON. Exact completed review replay returns prior result, changed identity/body conflicts; at most one acceptance across CLI/API. | V2 preflight; `LocalApiApp`, `RevisionReviewService`, `journal_decision` | Binary digest/spec tests, a same-ID changed actor/body regression and concurrent entry-point acceptance test. |
| Working `.kra` is native artist-owned. Sync requires a valid binding and deliberate save. After restart, distinguish a missing receipt, reserved/running work and terminal outcomes; any retry uses the same validated identity. Add a draft hidden, once, without replacing prior layers. | Audit P1-2; V1-14 editor phase; `docs/krita-smoke.md` sections 0 and 4–7 | Actual Krita 6.0.5 installed plugin: host probe, page import, save/reopen, additive draft and sync planning/pending. Rerender/concept/export and interactive GUI legs are separately tracked. |
| Real ComfyUI first dispatch publishes one pinned PNG; exact published replay is local and changed input conflicts. Ambiguous dispatch uses the same prompt UUID and never resubmits. | Audit §§6, 8; `docs/comfyui-rendering.md`; `render_runtime.py` | One counted real submit and immutable replay, plus separately identified simulated uncertainty coverage. |
| DeepSeek without current authorization/budget has no dispatch; approved smoke uses one fixed capped attempt with no automatic resend. | Original Request; audit §§6, 10; `DeepSeekProvider.generate_structured` | No-authorization and budget tests, then optional live result with attempt count/usage or explicit NOT TESTED. |

## Architecture and Decisions

- Keep CLI thin, assembly in `transport/`, domain IO-free, persistence and artifact verification in repositories, and providers behind existing adapters. No new API major, workflow scheduler, schemas, project migrations or V2 work.
- Use one tracked candidate SHA on `main`. Verification archives that SHA into ordinary files for clean builds; no worktrees or checkouts on another branch. Commit the final evidence separately so it can refer to the immutable candidate.
- Treat current native Krita 6.0.5 and real ComfyUI publish/replay as full-release gates. DeepSeek is optional and independently reported. Missing host/service/authorization is an execution gate for that row, not assumed evidence or permission. The 6.0.5 target was set after planning and recorded in the evidence file.

## Phase Index

1. [Phase 1: Audit and static gates](phase-01-audit-and-static-gates.md) — Tasks 1–2
2. [Phase 2: Clean install and installed CLI](phase-02-clean-install-and-cli.md) — Tasks 3–4
3. [Phase 3: Krita and API](phase-03-krita-and-api.md) — Tasks 5–6
4. [Phase 4: Live smokes](phase-04-live-smokes.md) — Tasks 7–8
5. [Phase 5: Release verdict](phase-05-release-verdict.md) — Tasks 9–10

## Cross-Phase Dependencies

- Task 3 depends on Tasks 1–2 for the audited dependency/static baseline. Task 2 closes on the existing environment; Tasks 3 and 10 own fresh-environment reruns. Task 4 consumes the Task 3 wheel and fixture dependencies.
- Task 5 uses Task 1's preflight disposition; Task 6 needs the Task 4 workspace fixture and repaired shipping path from Task 5.
- Tasks 7–8 use Task 1's evidence classification and Task 3's clean environment. Task 7 owns its existing panel fixture and does not need the installed-CLI workspace from Task 4.
- Task 9 depends on Tasks 1–8 for reconciled contracts, install instructions and runnable smoke procedures. Task 10 depends on Task 9's immutable candidate and executes the strict gates and host/service procedures defined earlier.

## Tasks

### Phase 1: Audit and static gates

- [x] Task 1: Reconcile audit and preflight ([details](phase-01-audit-and-static-gates.md#task-1-reconcile-audit-and-preflight))
- [x] Task 2: Restore exact strict mypy gate ([details](phase-01-audit-and-static-gates.md#task-2-restore-exact-strict-mypy-gate)) (depends on 1)

### Phase 2: Clean install and installed CLI

- [x] Task 3: Reproduce clean installation ([details](phase-02-clean-install-and-cli.md#task-3-reproduce-clean-installation)) (depends on 1, 2)
- [x] Task 4: Exercise the installed `nemu` entry point ([details](phase-02-clean-install-and-cli.md#task-4-exercise-the-installed-nemu-entry-point)) (depends on 3)

### Phase 3: Krita and API

- [x] Task 5: Repair shipped Docker and API contracts ([details](phase-03-krita-and-api.md#task-5-repair-shipped-docker-and-api-contracts)) (depends on 1)
- [x] Task 6: Prepare real Krita 6.0.5 acceptance ([details](phase-03-krita-and-api.md#task-6-prepare-real-krita-605-acceptance)) (depends on 4, 5)

### Phase 4: Live smokes

- [x] Task 7: Prepare live ComfyUI dispatch and replay ([details](phase-04-live-smokes.md#task-7-prepare-live-comfyui-dispatch-and-replay)) (depends on 1, 3)
- [x] Task 8: Prepare authorized budgeted DeepSeek smoke ([details](phase-04-live-smokes.md#task-8-prepare-authorized-budgeted-deepseek-smoke)) (depends on 1, 3)

### Phase 5: Release verdict

- [x] Task 9: Reconcile docs and freeze candidate ([details](phase-05-release-verdict.md#task-9-reconcile-docs-and-freeze-candidate)) (depends on 1, 2, 3, 4, 5, 6, 7, 8)
- [x] Task 10: Verify frozen SHA and record release verdict ([details](phase-05-release-verdict.md#task-10-verify-frozen-sha-and-record-release-verdict)) (depends on 9)

## Commit Plan

- **Commit 1** (after Tasks 1–4): `fix(v1): restore strict gates and verify the installed CLI`
- **Commit 2** (after Tasks 5–9): `fix(v1): stabilize editor integration and release checks` — candidate freeze after all code, smoke tooling and documentation.
- **Evidence-only follow-up** (Task 10): `docs(v1): record exact-sha release acceptance` — attests to Commit 2 or a subsequent explicitly re-frozen candidate.

All checkpoints stay on `main`. Stage only V1 deliverables.

## Definition of Done

- Audit and V2 preflight observations have a documented disposition, including the exact no-cache mypy result and confirmed regression evidence.
- The documented environment installs in clean Linux 3.12/3.13 runs; full offline suite, strict mypy, Ruff lint/format and isolated loopback pass.
- The installed wheel's `nemu` drives the fixture-backed project journey, including persistence and byte verification. Cold fixture setup is separately identified.
- Real Krita 6.0.5 preserves artist corrections across save, sync, rerender, attach and reopen; real ComfyUI publishes once and replays safely. Both providers have explicit PASS, FAIL or NOT TESTED results.
- Release docs, roadmap and API spec match verified behavior. `docs/v1-release-evidence.md` binds all claims to the exact tested SHA and derives the V1 verdict from the required gates.

## Follow-up

When implementation is requested, use `/aif-implement @.ai-factory/plans/v1-15-release-stabilization/index.md` on `main`; other plans coexist.
