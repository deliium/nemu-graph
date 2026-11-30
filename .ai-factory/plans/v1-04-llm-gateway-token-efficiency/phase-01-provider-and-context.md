# Phase 1: Structured provider and stage inputs

Plan: [v1-04-llm-gateway-token-efficiency](index.md)

Tasks: 1–2

Depends on: [`v1-02`](../v1-02-domain-models-project-persistence/index.md) for revision inputs.

## Objective

Provide one bounded structured attempt and deterministic, stage-specific inputs and validators, with no change to plain-text callers.

## Current-Code Evidence

| Path | Symbols | Why it matters |
| --- | --- | --- |
| `src/nemu_graph/integrations/deepseek.py` | `DeepSeekProvider.generate_structured`, `_stream_once`, `_decode_response` | Single-attempt JSON-object mode; response and cancellation boundary. |
| `src/nemu_graph/services/generation_context.py` | `select_catalog`, `_constraints`, `_fit_stage_input` | Existing projection and reduction ladder; version resolution and required reference retention need work. |
| `src/nemu_graph/generation/stages.py` | `StageSpec`, `StageInput`, `build_stage_input`, `_normalize_*` | Shared framing, budgeting and request-relative validation. |
| `src/nemu_graph/domain/assets.py` | `_validate_creative_refs`, `_latest_by_id` | In-revision resolution policy to preserve. |

## Files to Change

| Path | Action | Required change |
| --- | --- | --- |
| `src/nemu_graph/generation/models.py`, `src/nemu_graph/services/ports.py`, `src/nemu_graph/integrations/deepseek.py`, `src/nemu_graph/integrations/providers.py`, `src/nemu_graph/integrations/fixtures.py`, `src/nemu_graph/settings.py`, `src/nemu_graph/errors.py` | Modify as specified below | Preserve transport-neutral contracts; enforce wire invariants and safe failure classes. |
| `src/nemu_graph/generation/stage_outputs.py`, `src/nemu_graph/generation/stages.py`, `src/nemu_graph/services/generation_context.py`, `src/nemu_graph/repositories/script_inputs.py` | Modify | Project and validate typed stage input and output. |
| `tests/test_providers.py`, `tests/test_settings.py`, `tests/test_generation_context.py`, `tests/test_generation_gateway.py` | Extend | Offline wire, settings, prompt and validation regressions. |

## Task 1: Bound the single provider attempt

### Intent

Only a complete, trustworthy response may authorize another paid call.

### Implementation Steps

1. Retain `LLMProvider.generate`; use `StructuredLLMProvider.generate_structured(request, execution)` for single attempts. Keep deterministic `FixtureLLMProvider` call recording and exercise real HTTP framing with HTTPX `MockTransport`.
2. Restrict `StructuredLLMRequest.options` to explicitly supported scalar generation settings; keep `model`, `messages`, `max_tokens`, `stream: false`, JSON-object response format and the absence of tools under adapter control. Cap request and response at 64 KiB; reject unexpected response encodings before loading the body.
3. Under no redirects, no environment proxy inheritance and no implicit retries, read response bytes incrementally, close on overflow or interruption, and bound all HTTP phases by the remaining stage deadline. Use caller-owned clients as supplied and close invocation-owned clients. Normalize `finish_reason` before requiring text: a complete `length` envelope without text is truncated output; tool or filtered results are terminal and cannot be accepted as successful structured text.
4. Authorize throttle credit only on a complete bounded 429, never on headers alone. Respect valid seconds or HTTP dates, including waits beyond the stage budget; use the bounded fallback only when absent or invalid. This ordering and post-send timeout classification were corrected during conversion; keep them covered at the wire boundary.

### Required Interfaces and Contracts

- `StructuredLLMRequest` carries role/content messages, model, effective options and output ceiling; `StructuredLLMResult` carries bounded text, normalized finish reason, nullable usage and latency. `ExecutionControl` carries monotonic deadline and shared cancellation independently.
- Preserve `prompt_tokens`, `completion_tokens` and `total_tokens` independently, including explicit zero; do not derive a missing total. Retain settings precedence and explicit DeepSeek opt-in; prices are optional.

### Requirement Evidence

Original Request and `docs/workflow-runtime.md` → Structured generation, Failure, repair, and accounting. Exercise enabled/disabled backend, complete rejection versus incomplete response, and cancellation before versus after possible send.

### Error Handling and Logging

Use fixed `NemuError` codes for config/auth, definitive rejection, deadline before send and ambiguous possible send. DEBUG start/end with allowlisted backend, operation and duration; WARNING with safe outcome only. Suppress inherited HTTPX/HTTP Core request logging for structured calls; never emit prompts, bodies, endpoint URLs or credentials.

### Tests

Keep the plain-text exact-body regression and blocked-read cancellation in `tests/test_providers.py`. Add streaming cases for disconnected, oversized and incorrectly encoded 429, real blocked-read deadline, valid long/date and invalid `Retry-After`, null-content `length`, and options that attempt to override wire fields. Exercise absent and partial usage and settings precedence.

### Acceptance Criteria

One adapter call causes at most one transport attempt; an incomplete rejection cannot authorize another; valid structured replies retain independent usage fields.

### Verification

`python -m pytest -q tests/test_providers.py tests/test_settings.py` passes with sockets disabled.

## Task 2: Project and validate bounded stage inputs

### Intent

Each stage receives the minimum pinned facts it needs, with strict typed outputs that can be replayed and hashed.

### Implementation Steps

1. Use `load_script_source` for canonical, contained, non-symlink `.txt` or `.md` under `scripts/`; no discovery or writes. Read at most 64 KiB plus a sentinel byte, hash the exact valid UTF-8 bytes, require nonempty content, and assign ordered deterministic span IDs. With no script, project locale, scene/beat intents and necessary dialogue from the pinned chapter.
2. Resolve typed location, placement and dialogue speaker references via exact `VersionRef` or the revision's UUID-only resolution. Include only exact and unambiguous catalog mentions from the explicit script. Prioritize required IDs over optional facts; use deterministic deduplication. Carry relevant references from the actual typed upstream stage into downstream context. Filter authored structural constraints and review targets/decisions to the selected chapter before applying limits. Exclude reviewer identities, review prose, raw sidecars, unrelated catalog data and prior chapter prose.
3. Render versioned compact stage templates with structured JSON input and a schema tied to the draft model. Drop optional descriptive fields deterministically; retain required references or reject before dispatch. Estimate one token per UTF-8 byte of rendered message JSON plus 64 framing tokens. Default input 4,096 and output 1,024 per attempt; include schema, roles and fixed repair hint and recheck wire size on every attempt.
4. Reject duplicate keys, non-finite/overflowing numbers, wrong types, extra fields, oversized fields, duplicate and reordered references and cross-kind catalog IDs. Keep server drafts separate from normalized outputs; assign local IDs from source/scene/candidate identity and ordinal. If existing versioned artifact schemas need new fields, continue reading the old bodies and version the new contract/cache namespace before emitting changed bytes.

### Required Interfaces and Contracts

| Stage | Input | Normalized output |
| --- | --- | --- |
| `script_parse` | Ordered UTF-8 spans or compact pinned chapter; locale and relevant facts | `ParsedScriptV1`: ordered covered span references, scene intents, beat candidates and resolved cast/location refs; unknown names remain bounded labels. |
| `narrative_plan` | Ordered parsed candidates and goals, relevant facts and revision constraints; no raw script/dialogue | `NarrativePlanV1`: stable local beat keys, candidate refs, objectives, typed catalog refs and before/after state. Omit unknown state. |
| `continuity` | Ordered beat keys, state facts and matching constraints; no original script or parse artifact | `ContinuityReportV1`: bounded advisory issues with valid beat refs, severity, kind and correction. Empty issues are valid and trigger no stage. |

### Requirement Evidence

Original Request; `docs/project-format.md` → version axes; `docs/architecture.md` → workspace ownership; roadmap v1-04. Exercise both explicit script and checked-in Japanese v2 project inputs and preserve legacy reads.

### Error Handling and Logging

Report fixed input errors for path, decode, missing spans and irreducible budget; reduce before failing a large render. Use safe validation classes only in repair hints and warnings; DEBUG stage and bounded counts, never prompt or script contents.

### Tests

Use `tests/fixtures/example-project-v2` and the checked-in explicit UTF-8 script through the actual primary/repair renderer for all three stages with default budgets. Cover file growth, symlinks, missing/changed source, typed and ambiguous catalog matches, wrong kind, duplicate/reordered refs, strict schema version, required fact retention, chapter-filtered reviews and oversized render.

### Acceptance Criteria

The typed output records only selected and valid references. Both real fixture routes fit defaults for primary and repair attempts; irreducible inputs fail before a provider call.

### Verification

`python -m pytest -q tests/test_generation_context.py tests/test_generation_gateway.py` passes.

## Phase Risks and Mitigations

- Schema changes can invalidate cached output or break old receipts; preserve old decoder and namespace identities and enable new writes only under the new contract.
- No provider tokenizer is assumed. Treat the estimate as admission only; report usage exclusively from the provider.

## Phase Completion Checklist

- Both tasks meet their acceptance criteria with the provider and projection suites passing.
- Update Task 1 and Task 2 only in `index.md`.
