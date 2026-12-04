# Phase 4: Prepare independent, bounded live smokes

Plan: [index.md](index.md)  
Tasks: 7–8  
Depends on: Tasks 1 and 3

## Objective

Make one real ComfyUI dispatch/replay measurable and replace the uncapped DeepSeek connectivity check with an explicitly authorized, bounded smoke.

## Current-Code Evidence

| Path | Anchors |
|---|---|
| `tests/test_comfyui_live.py`, `src/nemu_graph/transport/render_runtime.py` | Existing stock `baseline-v1` opt-in renders once, then repeats with the backend disabled; published replay is local. |
| `src/nemu_graph/integrations/comfyui.py`, `tests/test_comfyui_backend.py`, `tests/test_render_cli.py` | Real version/slot preflight, `submit`, prompt UUID, bounded reconciliation; separate offline lost-ACK/no-resubmit cases. |
| `tests/test_deepseek_live.py`, `src/nemu_graph/integrations/deepseek.py` | Existing legacy `generate` omits `max_tokens`; `generate_structured` performs one bounded attempt and returns `TokenUsage`. |
| `src/nemu_graph/domain/execution.py`, `generation/models.py`, `settings.py` (under `src/nemu_graph/`) | `ExecutionControl`, `StructuredLLMRequest`, model/key configuration and separate input/output price settings. |

## Files to Change

| Path | Action |
|---|---|
| `tests/test_comfyui_live.py` | Extend real opt-in test with submit accounting and deterministic published replay. |
| `tests/deepseek_smoke_support.py` (new), `tests/test_deepseek_live.py`, `tests/test_providers.py` | Share the smoke preflight with always-collected offline tests; replace the legacy opt-in request. |
| `docs/comfyui-rendering.md`, `docs/v1-mvp.md` | Document isolated commands, prerequisites and safe evidence fields. |

## Task 7: Prepare live ComfyUI dispatch and replay

### Intent and requirement evidence

Independent audit §§6, 8, 10: no live server result; mocks for unavailable and ambiguous outcomes. The user requests one real dispatch and safe replay. Keep the currently supported endpoint, recipe and reconciliation semantics.

### Implementation steps and contracts

1. Extend `test_live_baseline_workflow_publishes_a_traceable_png` for an operator-started isolated loopback ComfyUI **0.47.0** with a known local checkpoint, compatible stock nodes and a fresh disposable draft workspace. Use the existing verified panel fixture, `baseline-v1`, seed `4242`, 512×512 and fixed draft ID. Verify version/checkpoint via the existing preflight and record backend version, recipe digest, model label, draft/prompt IDs, output digest and image dimensions.
2. Observe outbound requests through a forwarding HTTPX request event hook on the real client constructed by `RenderCommandService`, with no fake responses or retries. Count one actual `POST /prompt` attempt and record the prompt ID from the response/journal; do not log request bytes. Completed server history for that ID corroborates execution/output but does not count attempts. Verify published PNG via the normal media reader. Repeat exact options with backend disabled; assert the same manifest/PNG hash and zero network activity with a fail-on-use client/backend seam. Repeat with a changed seed on the same draft ID; assert conflict and zero network activity. If the first attempt becomes ambiguous, retain its journal and prompt ID; only existing status/resume recognition may reconcile it. Never submit again to replace that observation.
3. Document the isolated command: `NEMU_COMFYUI_LIVE=1 NEMU_RENDER_BACKEND=comfyui NEMU_COMFYUI_LIVE_MODEL=<checkpoint> .venv/bin/python -m pytest -o addopts= --allow-hosts=127.0.0.1 -q tests/test_comfyui_live.py`. Set a matching numeric loopback base URL explicitly for a nondefault port. Task 10 runs it once on the final candidate when the compatible local server, model and operator permission are available.

### Errors and logging

Publish safe versions, counts, prompt/draft IDs and digests. Missing prerequisites before an authorized run are NOT TESTED; a selected run unable to publish or replay safely is FAIL. Preserve uncertain journal state; no retry after unknown submission.

### Tests, verification and acceptance

- Run `python -m pytest -q tests/test_comfyui_backend.py tests/test_render_cli.py tests/test_comfyui_live.py` with live flags unset. Offline reconciliation cases run; live case skips. Keep ambiguous-ACK simulation separate from the one real published replay.
- Prepared check proves verified published PNG, one real submission and zero on replay when Task 10 records PASS. No production rendering architecture changes.

## Task 8: Prepare authorized budgeted DeepSeek smoke

### Intent and requirement evidence

Audit §6 suggests a minimal request but its legacy `generate` uses only a post-response length assertion. Inspecting the adapter refines that evidence: a real budget requires pre-dispatch limits. The user explicitly forbids paid execution without authorization.

### Implementation steps and contracts

1. Replace the legacy live test with exactly one `DeepSeekProvider.generate_structured` attempt. Use one fixed synthetic message requesting `{"ready":true}`, explicit `deepseek-chat`, `max_output_tokens=64`, and `ExecutionControl(deadline=monotonic()+30)`. Require the normalized base URL `https://api.deepseek.com`; use the adapter's owned async client with proxies/redirects disabled and no workflow/gateway repair or resend. Validate JSON shape, `stop` and elapsed time. PASS requires provider input/output counts within their allowances and conservative calculated cost within the approved ceiling. Never print answer text or token.
2. Before client construction require the existing live/provider flags and an explicitly operator-supplied `NEMU_DEEPSEEK_SMOKE_AUTHORIZED=1` for this one run, plus injected key, approved USD ceiling and current model-specific input/output rates supplied using the existing price settings. Add a smoke-only `NEMU_DEEPSEEK_SMOKE_MAX_USD` with finite positive `Decimal` validation. Pre-authorize only the fixed request: use a conservative 512-token input allowance and 64-token output maximum, both priced at the higher applicable published rate for their direction (do not assume caching). Compare `(512 * input_rate + 64 * output_rate) / 1_000_000` to the approved ceiling; refuse before dispatch for missing/invalid prices, wrong model/authority or over-budget estimate. Verify observed usage against limits and report observed or unknown estimated cost; the preflight estimate is not a provider-enforced billing cap. If the authorization requires a hard USD cap, use an independently capped operator account/key or do not run.
3. Document the approval preconditions in `docs/v1-mvp.md`. Give the command `NEMU_DEEPSEEK_LIVE=1 NEMU_LLM_PROVIDER=deepseek NEMU_DEEPSEEK_SMOKE_AUTHORIZED=1 .venv/bin/python -m pytest -o addopts= -q tests/test_deepseek_live.py` only in that section, with approved budget/rates/key already injected. The flag is evidence of operator opt-in during execution; the plan, a present key or an inherited flag is not authorization for an agent to submit a paid call. Task 10 requires explicit approval for this run before invoking it.

### Errors and logging

Without authorization record NOT TESTED. A dispatched timeout, unknown outcome, invalid reply or budget violation is FAIL with a safe reason and no resend. A valid response without complete metering is FAIL for the **budgeted smoke**, with connectivity observed and cost unverified; record the missing data without retrying. Record model, request count, latency, caps, rates and usage/cost or unknown; omit request/response bodies, account identifiers and credentials.

### Tests, verification and acceptance

- Put the smoke-only guard in `tests/deepseek_smoke_support.py`; keep opt-in skips local to `tests/test_deepseek_live.py`. In `tests/test_providers.py` run always-collected socket-disabled cases for missing authorization/key, bad endpoint/model, invalid/missing rates, over-budget estimate, eligible preflight and incomplete metering. Inject an HTTPX async mock through the adapter seam and assert `max_tokens=64`, one request on success/429/timeout and no request to a redirect target. Keep mock results distinct from live PASS.
- Run `python -m pytest -q tests/test_providers.py tests/test_deepseek_live.py` with opt-ins absent. The regular suite cannot submit a paid request. Task 10 independently records the authorized live verdict.

## Phase Risks and Mitigations

Submitting twice to improve evidence invalidates the replay/cost gate. Count and retain the first outcome; report missing services or approval as untested.

## Phase Completion Checklist

Both bounded opt-in procedures and socket-disabled regressions are ready. Task 10 owns live result collection.
