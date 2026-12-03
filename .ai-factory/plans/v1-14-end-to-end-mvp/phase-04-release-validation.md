# Phase 4: Release validation — v1-14-end-to-end-mvp

Plan: [v1-14-end-to-end-mvp](index.md)  
Tasks: 10–12  
Depends on: Phases 1–3 / Tasks 2, 5, 6, 8, 9

## Objective

Prove offline end-to-end behavior with real stores and graph resumes, publish comparable measurements, and document operator and artist procedures.

## Current-Code Evidence

| Path | Symbols / contract |
|---|---|
| `src/nemu_graph/workflows/{checkpoints,workflow_runtime,incremental_review}.py` | Official SQLite saver, synchronous chapter durability, separate review thread. |
| `src/nemu_graph/repositories/{workflow_sqlite,revision_reviews,render_jobs}.py` | Versioned effects, decision/attempt ledger, render admission/reconciliation. |
| `src/nemu_graph/transport/{workflow_runtime,review_stage_context}.py`, `src/nemu_graph/services/{incremental_stages,revision_review_runs,generation_gateway}.py` | Review render policy lost on reopen; scoped provider path and render override handoff need production wiring; gateway conservatively blocks unresolved replay. |
| `src/nemu_graph/services/generation_report.py`, `pyproject.toml` | Existing tiered usage fields, socket-disabled pytest, pinned LangGraph/SQLite saver. |
| `tests/test_workflow_restart.py`, `tests/test_incremental_review_resume.py`, `tests/test_comfyui_live.py`, `docs/krita-smoke.md` | Existing process fault harness; missing-saver and opt-in host coverage to extend. |

## Files to Change

| Path | Action |
|---|---|
| `src/nemu_graph/transport/{workflow_runtime,review_stage_context}.py`, `src/nemu_graph/services/{incremental_stages,revision_review_runs,generation_report}.py`, `src/nemu_graph/repositories/{revision_reviews,workflow_sqlite}.py`, `src/nemu_graph/workflows/incremental_review.py` | Harden shared gate, exact review replay/render selection and usage accounting; touch migrations only for proven compatibility needs. |
| `tests/test_workflow_restart.py`, `tests/test_incremental_review_resume.py`, `tests/test_incremental_revision_render.py`, `tests/test_mvp_restart.py`, `tests/test_mvp_e2e.py`, `tests/test_mvp_loopback.py`, `tests/test_mvp_baseline.py`, `tests/test_deepseek_live.py` | Process crash cases, offline journey, isolated loopback lifecycle test, measurement harness and opt-in DeepSeek smoke. |
| `.github/workflows/ci.yml`, `README.md`, `docs/v1-mvp.md`, `docs/{workflow-runtime,project-format,krita-contract,krita-install,krita-smoke,page-export,comfyui-rendering}.md`, `.env.example` | Add offline CI; document exact operator flow, configuration/recovery/metrics, and link focused existing guides. |

## Task 10: Close resume and migration gaps

### Intent
Keep the existing durability model viable across fresh processes, including interrupted writes and legacy data.

### Implementation Steps
1. Apply the existing cross-process chapter gate to review mutations with a documented lock order and no nested reacquisition. Open an existing registered review's saver without creation; missing saver, wrong thread, unsupported version or corrupt history reports `storage_error`, leaves files/pointers untouched, and never creates a replacement. Use read-only ledger inspection for status (including HTTP) and committed artifacts. Retain the official LangGraph `SqliteSaver` and `durability="sync"`; persist only bounded selectors/IDs/statuses, never business payloads in checkpoints.
2. Prove migration and crash recovery of Task 5's policy/requirement records. For older rows without policy, an exactly bound native requirement establishes deferred recovery; otherwise retain historical fixture reads/replay and refuse a new ambiguous live effect, directing the operator to start a new pinned review. Exercise interruption before and after requirement admission with varied effective seeds/overrides and verify the original pins survive. For existing non-MVP scene edits with multiple requirements, keep unfinished units pending and never report a partial candidate as complete.
3. Compare canonical decision identity (including run, interrupt, actor, candidate and bytes) before any replay return. Load sealed overlay bytes by verified reference for artist-paint continuation. For scoped provider work in the existing v1-12 contract route the production `story_beat` affected-page direction through the existing durable gateway rather than direct calls or digest stand-ins: select the scoped executor based on pinned baseline binding; reserve atomically once per eligible attempt, replay a committed result, and refuse an unresolved/ambiguous send. A committed attempt cannot be overwritten. Keep retries to existing budgets/codes. Do not expose scene edit as a new MVP workflow.
4. Preserve creative v1→v2 read-through with `state.sqlite3` at existing `user_version=1`; only an explicit v2 child writes new creative bytes. Effects DB migrations and official saver versioning are independent. Cover supported older effect schemas with existing migration tests and one legacy checkpoint produced independently of the current writer; migrate only in a mutation under the project gate and preserve exact pinned resume identity. Version any new companion tables additively, with transactional initialization and refusal for unknown newer versions. Preserve old artifacts, head and `.kra`; do not infer lost old external effects by generating replacements.
5. Use spawned children with sockets disabled inside each child, bounded timeouts and test-only injectable crash boundaries. Assert recovery with separate processes after: checkpoint/intent before dispatch; possible provider/ComfyUI send before receipt; cache/result/publication before checkpoint receipt; human decision journal before graph resume; candidate acceptance/native command publication before outer receipt; manifest members before visibility; and missing/corrupt history. Expected effects: committed work reused; ambiguous external work not resent; render reconciliation by original prompt ID; answered decision applied once; unanswered decision stays interrupted; partial publication not visible. Compare independent counter, receipts, digests, head/accepted pointer and unaffected outputs, not just exit codes.

### Required Interfaces and Contracts
- Review policy and attempt ledger migrations may add storage only; keep existing DTOs and JSON readers compatible. Same canonical idempotency keys and duplicate-read semantics before and after migration.
- Read-only opens do not migrate/create. Cross-process contention returns `workflow_busy`; an unresolved external attempt is actionable, never counted as a safe retry.

### Requirement Evidence
v1-02/03/04/07/10/12/13; actual `tests/test_workflow_restart.py` and `tests/test_project_fixture.py`. Extend existing crash fixtures instead of replacing the scheduler or checkpoint engine.

### Error Handling and Logging
DEBUG checkpoint/receipt/effect state, INFO successful reconcile, WARN ambiguous or conflict, ERROR corrupt/incompatible. Safe keys include command, stage, operation, status, stable codes, opaque IDs; exclude URLs, model payloads, prompts, paths, secrets and raw exceptions.

### Tests
Include separate-process deferred revise/decide/render/resume and prove the edited parameters reached fake ComfyUI. Include approval CAS, altered replay identity, independent historical fixture migration, lost child and concurrent writer assertions.

### Acceptance Criteria
`v1-14-end-to-end-mvp`: normal restart, crash, supported migration and duplicate requests preserve the same pinned state and no ambiguous external effect is resent.

### Verification
`python -m pytest -q tests/test_mvp_restart.py tests/test_workflow_restart.py tests/test_workflow_checkpoints.py tests/test_workflow_effects.py tests/test_incremental_review_resume.py tests/test_incremental_revision_render.py tests/test_project_fixture.py`

## Task 11: Measure real work and reuse

### Intent
Give operators comparable token/cost/cache metrics and performance baselines without invented thresholds.

### Implementation Steps
1. Extend existing `nemu workflow usage --project-root PATH --run-id UUID` and `nemu review usage --project-root PATH --run-id UUID` (legacy `workflow review-usage RUN_ID` stays) additively. Per stage and aggregate, emit `dispatch_attempts`, `provider_attempts_completed`, `input_tokens_known`, `output_tokens_known`, `usage_missing_attempts`, `tokens_complete`, `estimated_cost_usd`, `cache_hits`, `cache_misses`, `cache_hit_rate`, `replayed_units`, `reused_units`, and `timing_ms` with `stage`, `provider`, `cache_lookup` known samples. Preserve existing fields and comparability rules. Provider cache counters, if available, stay separate from NemuGraph cache statistics.
2. Sum only observed provider tokens, include attempt-only failures, and distinguish zero work from unknown metering. Estimate cost using pinned configured input/output USD per million only when required prices and metering are known; known zero dispatch costs `0`, unknown otherwise JSON `null`; existing partial known subtotals stay marked partial. Cache denominator is hits + misses (null if zero); same-run replay is neither a new hit nor a new call/cost. Review reuse and avoided-work metrics deduplicate `(stage,scope,content_key)` across rounds and estimate avoided tokens only from comparable observed attempts; deterministic work claims no LLM saving.
3. Add `NEMU_MVP_BASELINE=1 python -m pytest -q -s tests/test_mvp_baseline.py`. Measure cold plan, equivalent fresh-run warm cache, replay, structural build, fake one-panel render, accepted panel revision/export and full export. Run one untimed setup and five measured iterations with equivalent fresh roots where needed; print one versioned JSON with raw elapsed milliseconds and median per scenario, Python/platform/dependency versions, fixture digest/revision, preset, backend type, page/panel counts, dispatch counts/usage, and output digests. Publication hashes are correctness checks; report latency as observed, no absolute timing gate. Record the first measured run in `docs/v1-mvp.md` with reproducible command and environment.

### Required Interfaces and Contracts
- Timing uses monotonic clocks, numeric ms; report null when unavailable. Cost is estimated, not invoiced; use existing exact decimal serialization. Duration, hit and attempt counts are measurements, not changes to workflow identity.

### Requirement Evidence
v1-04 generation ledger and v1-12 usage; `generation_report.py`, `tests/test_generation_report.py`, `tests/test_revision_review_usage.py`.

### Error Handling and Logging
DEBUG only stage/timing/counts; incomplete provider metering is data, not a failed command. Source, secret or path never enters metrics/logs.

### Tests
Assert cold/warm/replay/miss accounting, partial usage, absent prices, attempt-only failures, duplicate rounds, stable persisted report after restart and unknown vs known-zero distinctions.

### Acceptance Criteria
`v1-14-end-to-end-mvp`: usage commands explain observed spend and scoped savings; a reproducible measured baseline exists with no invented performance target.

### Verification
`python -m pytest -q tests/test_generation_report.py tests/test_story_plan_cache.py tests/test_revision_review_usage.py` and the opt-in baseline command above.

## Task 12: Gate and document the complete release journey

### Intent
Make the full workflow repeatable without API keys, GPU, or Krita in CI and make optional real services easy to validate independently.

### Implementation Steps
1. Add `tests/test_mvp_e2e.py`: from empty root through actual façade parser/transport and stores, execute init → plan → SVG → base export → editor prepare → HTTP DTO negotiation and fake-host editable import → optional draft → explicit single-panel revise/interruption/resume/approval → accepted ORA/PNG/PDF → confirmed metadata sync. Run both no-concept/no-provider-on-build and Visual Bible fake planner/artist-media approval variants; use the public catalog bootstrap and test the post-projection edited-sheet rebind. Use the existing `chapter-story-plan-sfx.md` fixture in a companion run and actual v2 authoring fixture verification. Use injected fake structured LLM and fake ComfyUI through production ports, no synthetic SQLite rows in the journey. Include wrong scope, stale head and lost reply cases plus manually edited layer/`.kra` sentinel checks before/after.
2. Add minimal CI on Python 3.12 and 3.13: `python -m pip install -e '.[dev,page-export,comfyui]'`, then `python -m pytest -q`, `python -m ruff check .`, `python -m ruff format --check .`, `python -m mypy src/nemu_graph`. Keep default pytest socket blocking and socket-free API/host tests. In a separate required step run `NEMU_MVP_LOOPBACK=1 python -m pytest -o addopts= --allow-hosts=127.0.0.1 -q tests/test_mvp_loopback.py`. Only that marked file may start a real foreground local Core; use bind `127.0.0.1`, ephemeral ports, a bounded readiness deadline, providers disabled in a scrubbed child environment, and bounded cleanup on every exit. Verify authenticated health, read-only/commands negotiation, fixed collision behavior, SIGINT/SIGTERM, token rotation and rejection of the old token. Neither CI step provisions credentials, service containers, GPU or Krita. Local timing and live provider/host smoke remain explicit opt-ins.
3. Add exact CLI templates, settings precedence, error/remediation table, security defaults, storage ownership/backup, reset-free recovery and manual-edit preservation to `docs/v1-mvp.md` with a README entry. Update existing workflow/API/host docs through the mandatory docs checkpoint. Document that a head change requires reload and explicit re-confirmation; Core never opens `.kra` bytes; exported raster lettering isn't native text; ComfyUI drafts are not canonical art; selected overlays must be explicit PNGs; page exports are per-page; artist working files/backups stay authoritative. Keep real host test evidence separate from fake-host tests.
4. Document opt-ins: `NEMU_DEEPSEEK_LIVE=1 NEMU_LLM_PROVIDER=deepseek python -m pytest -o addopts= -q tests/test_deepseek_live.py` with operator-injected API key, one bounded fixture chapter, no prompt/response logs; `NEMU_COMFYUI_LIVE=1 NEMU_RENDER_BACKEND=comfyui NEMU_COMFYUI_LIVE_MODEL=CHECKPOINT python -m pytest -o addopts= --allow-hosts=127.0.0.1 -q tests/test_comfyui_live.py` with supported local ComfyUI and trusted recipe; Krita package via `python plugins/krita/package_plugin.py --help` and the exact install command from `docs/krita-install.md`, followed by target-host checklist in `docs/krita-smoke.md` (actual build, Open/Save As/reopen, approved concept, regeneration, sync, export, preservation). Live results are opt-in evidence, not required CI.

### Required Interfaces and Contracts
- Project descriptor and sidecars, project-owned `scripts/` inputs and `visual_bible/` media, trusted recipe/bindings and `krita/` remain distinct. Configuration: explicit flags select project/run; process `NEMU_*` environment overrides explicit `--env-file`; no implicit dotenv search. Server uses process environment. Defaults `NEMU_LLM_PROVIDER=disabled`, `NEMU_RENDER_BACKEND=disabled`, `NEMU_WORKSPACE_ROOT=./workspaces`, `NEMU_LOG_LEVEL=INFO`. DeepSeek opt-in uses `NEMU_DEEPSEEK_API_KEY`, `NEMU_DEEPSEEK_BASE_URL=https://api.deepseek.com`, `NEMU_DEEPSEEK_MODEL=deepseek-chat`. ComfyUI URL default `http://127.0.0.1:8188`; render connect/request/poll/total seconds `3/15/1/120`. Copy exact existing `NEMU_GENERATION_*` keys, defaults and price omission semantics from `.env.example` and `settings.py`; preserve strict type and unknown dotenv handling. No new project-wide settings file.
- Record operation-specific exits/status, source/asset/digest limits and fresh-token behavior. Do not add web editor, LoRA training, VLM reviewer, agent swarm or cloud infrastructure.

### Requirement Evidence
Original acceptance request, v1-01 through v1-13; `pyproject.toml`, `.env.example`, existing samples and docs. Distinguish reproducible offline verification from optional live service behavior.

### Error Handling and Logging
Document actionable fixed codes and how to inspect/retry by original ID, without instructing to resend an ambiguous effect. Benchmark/smoke emits only safe run metadata and observed results; no keys, prompts or artist payloads in CI output.

### Tests
Release walkthrough must assert actual `nemu` entry point resolution and canonical stdout/status, snapshot exact layout, verified bytes, no unapproved visual selection, one-panel work counts, protected artist edit preservation and API contract for both modes.

### Acceptance Criteria
`v1-14-end-to-end-mvp`: complete multi-page journey passes socket-disabled CI, documented measurements are reproducible, and real DeepSeek/ComfyUI/Krita have independent opt-in instructions.

### Verification
`python -m pytest -q` · `NEMU_MVP_LOOPBACK=1 python -m pytest -o addopts= --allow-hosts=127.0.0.1 -q tests/test_mvp_loopback.py` · `python -m ruff check .` · `python -m ruff format --check .` · `python -m mypy src/nemu_graph`

## Phase Risks and Mitigations
- Current-writer fixtures can hide migration breaks. Use separately produced historic bytes and compare source artifacts and markers.
- Tests may accidentally use real services in child processes. Install socket blocking in child bootstrap; opt-ins are isolated from CI.

## Phase Completion Checklist
- Tasks 10–12 satisfy acceptance, documentation checkpoint and offline checks pass.
- Record true live opt-in status and the observed baseline; update progress only in [v1-14-end-to-end-mvp](index.md).
