# Phase 1: v2-01-v1-compatibility-foundation — V1 gate and evidence harness

Plan: [v2-01-v1-compatibility-foundation](index.md)  
Tasks: 1–2  
Depends on: none; Task 1 must pass before Task 2.

## Objective

Pin a reproducible V1 checkout and give subsequent tasks a socket-disabled compatibility oracle.

## Current-Code Evidence

| Path | Symbols / sections | Why it matters |
|---|---|---|
| `.ai-factory/plans/v1-14-end-to-end-mvp/index.md` | Tasks 1–12, Definition of Done | Required upstream delivery, not test evidence |
| `tests/mvp_support.py`, `tests/fixtures/mvp-v1/chapter.md` | `init_project`, `plan_fixture`, `export_base`, `prepare_editor`, `run_cli` | Real fixture input and public journey |
| `tests/test_providers.py`, `tests/test_comfyui_backend.py` | `httpx.MockTransport` | Exercise real adapters with synthetic HTTP replies |
| `tests/support.py`, `src/nemu_graph/integrations/fixtures.py` | `FakeRenderJobBackend`, `FixtureLLMProvider` | Test expensive ports without inference |
| `tests/test_mvp_baseline.py`, `docs/v1-mvp.md` | `test_mvp_baseline_is_reproducible`, Metrics and baselines | Five-sample fixture baseline; timing is observational |
| `pyproject.toml`, `tests/test_mvp_loopback.py` | pytest socket settings; opt-in isolated listener | Separate default tests from real listener evidence |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `docs/v2-compatibility.md` | create | Source revision, readiness/evidence table, fixture reproduction, measurement method |
| `tests/v1_compat_support.py` | create | Fixed-ID fixture builder and in-process protocol transport |
| `tests/fixtures/v1-compat/baseline.json` | create | Committed V1 oracle, captured before production changes |
| `tests/test_v1_compatibility.py` | create | Baseline comparisons and mock seam assertions |
| `tests/test_mvp_baseline.py` | modify | Label timed cold/replay scopes correctly; add metering and content evidence to a separately versioned report |

## Task 1: Prove v1-14 readiness

### Intent
Freeze the V1 behavior before extending it.

### Implementation Steps
1. On `main`, record `git rev-parse HEAD`, `git status --short --branch`, Python and installed package versions. Validate the `main`/no-branches config and the predecessor ledger. If required V1 paths still depend on local unpublished edits, record that, recheck on the eventual accepted V1 revision, and stop before capturing the canonical oracle; do not discard local work or fold V1 fixes into V2.
2. Run the existing full offline suite, lint, formatter, type pass and isolated loopback check below. Read the v1-14 requirements and verify tests exercise no-concept/approved-concept paths, structural build, pinned render, targeted review, accepted delivery, restart and editor commands. For the review race/replay preflight, require predecessor evidence that a finished decision ID with changed actor or body is refused and concurrent CLI/API decisions produce at most one acceptance. Use the `RevisionReviewService.decide` replay branch, `workflow_runtime.review_decide` gate and `LocalApiCommands._review_decision` as the entry-point anchors; a missing test or failing scenario goes back to the V1 owner. Record commands, revision, results and skips in `docs/v2-compatibility.md`. Cross-version tests belong to Task 5 after this V1-only gate.
3. Record DeepSeek, ComfyUI and Krita evidence independently. Reuse the dated 5.2.13 smoke evidence in `docs/krita-smoke.md` with its limitations, and label any unrun live rows `not measured` or `not verified`. The V1 owner must validate the installed packaged Docker construction and the exact actions flagged in the index on the supported host, with fake renderer/provider where possible. Never derive a live pass from fake host results. Offline V1 behavioral failures and the explicit prerequisite defects in the index block downstream tasks; unmeasured optional live provider performance does not.

### Required Interfaces and Contracts
Input is accepted V1 source on `main`; output is a documented revision-specific readiness decision and evidence. No production interface change.

### Requirement Evidence
Original Request dependency and readiness preflight; v1-14 ledger Definition of Done; `docs/v1-mvp.md` Install and verify, Opt-in live smoke. Offline pass + current accepted revision allows Task 2; a failing journey or ambiguous source revision blocks it.

### Error Handling and Logging
Record failing test names and stable codes; redact credentials, prompts, paths in runtime log excerpts, raw payloads and artist data. No added product logging.

### Tests
Run existing `test_mvp_e2e.py`, `test_mvp_restart.py`, `test_mvp_delivery.py`, `test_local_api_contract.py` and `test_krita_api_end_to_end.py` via full suite. Run fixed isolated loopback test separately.

### Acceptance Criteria
The documented V1 revision and test output support the required V1 surfaces, or the blocker is explicit and subsequent tasks stay unchecked.

### Verification
`python -m pytest -q`; `python -m ruff check .`; `python -m ruff format --check .`; `python -m mypy src/nemu_graph`; `NEMU_MVP_LOOPBACK=1 python -m pytest -o addopts= --allow-hosts=127.0.0.1 -q tests/test_mvp_loopback.py`. Expected: offline checks pass; loopback lifecycle passes without external backends.

## Task 2: Capture the V1 compatibility oracle

### Intent
Compare future flags-off behavior against bytes and contracts from the predecessor, rather than blessing new output as V1.

### Implementation Steps
1. Implement `build_v1_workspace(root: Path) -> V1FixtureSnapshot` in new `tests/v1_compat_support.py` by composing `mvp_support` helpers with fixed UUIDs from `tests/test_mvp_baseline.py`. Return root and pinned identities; hash published canonical members, SVG/ORA/PNG/PDF outputs and their manifests. Use stable dependency versions for the byte oracle; record them. Do not snapshot ephemeral DB bytes, tokens, timers or absolute paths as canonical output.
2. Add `capture_v1_contract(snapshot: V1FixtureSnapshot) -> dict[str, object]`: record stable content IDs, relative member digests, CLI help and exit/JSON shape for the MVP entry points, V1 version/capability and representative command/read shapes. Use distinct cold baseline and accepted-concept/accepted-panel scenarios; assert the approved IDs, pinned versions and exact canonical member bytes, rather than inferring approval from a draft. Normalize only enumerated volatile fields (temporary root, session token, timestamps and timings in response comparisons); never normalize an artifact before hashing it. Keep `tests/fixtures/mvp-v1/` untouched.
3. Use one test-only subprocess runner in `tests/v1_compat_support.py` for oracle capture, checkpoint generation and downgrade checks. Archive the accepted full SHA from existing `main` into a temporary directory; do not switch branches. Invoke the current interpreter in a subprocess with `PYTHONPATH=<archive>/src:<archive>/tests`, a temporary working directory and explicit fake settings, and assert `nemu_graph.__file__` and imported predecessor helper origins are under that archive before running. The new harness script stays in the candidate checkout and imports the archived code inside its worker, so there is no requirement to copy the script into V1. Check the archive came from the recorded object and fail rather than substituting current code if it is missing. Specify worker inputs (operation, workspace, source root) and JSON output; document reproduction in `docs/v2-compatibility.md`. Capture schema-version-1 `tests/fixtures/v1-compat/baseline.json` (`source_revision`, `fixture_sha256`, `dependencies`, `members`, `public_contract`) only from that worker, and compare the V2 candidate in a separate process. Record runtime/encoder/font inputs that affect byte parity (Python, Pillow, fontTools and selected fixture font digest); use the same environment for both writers.
4. Reuse port fakes for end to end, real `DeepSeekProvider` and `ComfyUIRenderBackend` with `httpx.MockTransport` for adapter contract tests, and the synchronous in-process request bridge used by `tests/test_krita_api_end_to_end.py` for real client/dispatcher tests. Reset each fake per test; count sends and reject unexpected calls. Use an in-memory placeholder credential only for mock HTTP if the real adapter requires one, and assert no configured external keys, GPU or GUI are required. Subprocesses must install their own socket guard via `pytest --disable-socket --allow-unix-socket` or `pytest_socket.disable_socket(allow_unix_socket=True)` at worker entry; the parent pytest plugin alone cannot guard them.
5. Extend the opt-in benchmark JSON as report schema 2: explicitly publish once outside each reuse timer, and measure first publication separately on distinct prepared fixture copies with that output absent. Keep five raw samples and medians, fixture/dependency/preset identity, page/panel counts, hashes, cache/replay counts, mock submit counts, per-stage attempts, token coverage and estimated cost when complete. Derive token/cost metadata from existing workflow/review usage, keep missing cost `null`; never present fixture cost or timings as live. Record environment and CPU/no-GPU basis without host identifiers. Keep metrics separate from the structural oracle.

### Required Interfaces and Contracts
Test-only helpers as above; baseline report is separate from project and API schema versions. Same-run replay adds zero provider dispatches; mock render submits exactly once per fresh draft. Timing is an observation, never an absolute CI gate.

### Requirement Evidence
Original Request 1, 2, 5, 8; `tests/mvp_support.py` fixture plumbing and `docs/v1-mvp.md` Metrics and baselines. Fixtures on real Core + fake ports prove deterministic contract; adapter mocks prove wire mapping only.

### Error Handling and Logging
Oracle mismatch reports changed member/contract key with hashes, not raw secret/body data. Benchmarks retain missing coverage rather than substituting zero. No added product logging.

### Tests
In `tests/test_v1_compatibility.py`, compare two fresh fixture runs and the recorded oracle, verify unchanged fixture hash, no provider work on replay, one fake submit and exact negotiated V1 shapes. Retain `tests/test_providers.py`, `tests/test_comfyui_backend.py`, `tests/test_krita_api_end_to_end.py` as adapter regressions.

### Acceptance Criteria
An implementer can reproduce fixture IDs/bytes and validate compatible behavior from the checked-in hash oracle. Mock and live evidence are distinguishable.

### Verification
`python -m pytest -q tests/test_v1_compatibility.py tests/test_providers.py tests/test_comfyui_backend.py tests/test_krita_api_end_to_end.py`; `NEMU_MVP_BASELINE=1 python -m pytest -q -s tests/test_mvp_baseline.py`. Expected: stable identities/bytes and one labeled benchmark document; no live calls.

## Phase Risks and Mitigations

- V1 changes can invalidate the oracle: require the accepted predecessor revision and record working-tree status before capture.
- Host-rendered font/ZIP output may differ across dependency versions: compare exact bytes in the pinned environment and explain environmental differences rather than updating the oracle silently.

## Phase Completion Checklist

- Both task criteria and their verification commands pass.
- Update progress only in [v2-01-v1-compatibility-foundation](index.md).
