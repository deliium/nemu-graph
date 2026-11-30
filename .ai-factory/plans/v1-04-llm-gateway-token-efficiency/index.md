<!-- aif:plan-mode:ultra -->
# Ultra Implementation Plan: v1-04-llm-gateway-token-efficiency

Artifact ID: `v1-04-llm-gateway-token-efficiency`

Milestone ID: `v1-04`

Mode: ultra

Branch: `main`

Created: 2026-11-30

Depends on: [`v1-01`](../v1-01-project-foundation-architecture/index.md), [`v1-02`](../v1-02-domain-models-project-persistence/index.md), and [`v1-03`](../v1-03-langgraph-workflow-runtime/index.md).

## Original Request
v1-04-llm-gateway-token-efficiency

MANDATORY PLAN ID AND GIT POLICY:
- Exact canonical plan slug/stem: v1-04-llm-gateway-token-efficiency
- Required plan output: .ai-factory/plans/v1-04-llm-gateway-token-efficiency.md
- Use this exact slug as the plan artifact name. It must begin with v1-04-; do not prepend feature-, fix-, a branch name, sequential digits, or any other prefix.
- Read and honor `.ai-factory/config.yaml`: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`. If those values do not match, report the blocker rather than creating a differently named artifact.
- Stay on the existing `main` branch for planning, code changes, verification and commits. Never create or switch to a feature branch or worktree; do not propose a PR/merge workflow. Do not use `--parallel`. Do not implicitly push.
- Preserve the exact slug in the plan heading, artifact ID, phase references, acceptance criteria and follow-up instructions.
- This invocation creates a PLAN only: no application code changes yet.

Plan the LLM gateway and token-economical structured generation for NemuGraph. Preserve ID v1-04. Depends on v1-01, v1-02, v1-03.

Implement an LLMProvider boundary with DeepSeek as initial configurable backend and deterministic fixture/mock backend for offline tests. Support typed Pydantic output validation, bounded parse/repair retries, timeouts, cancellation, rate limits and actionable error classification.

Provide per-stage prompt templates and minimal context selection: only relevant character/location facts, narrative beats and revision constraints. Cache outputs by stable hashes including prompt/schema/model settings and relevant source revisions. Record provider-supplied usage when available, latency, cache hits, token ceilings, and estimated cost with configurable prices; mark missing token fields as unknown instead of inventing usage.

Connect the gateway through LangGraph dependency injection; do not use open-ended agent loops or transmit complete chapter history on each call. Protect secrets in logs. Acceptance: typed structured outputs, cache reuse, bounded failure behavior, per-stage usage report and no-cost unit tests. Specify concrete contracts, tests and CLI diagnostics.

## Settings

- Testing: yes, offline with sockets disabled.
- Logging: verbose, fixed messages and bounded allowlisted fields.
- Docs: yes, mandatory checkpoint through `/aif-docs`.
- `workflow.plan_id_format: slug`; `workflow.verify_mode: normal`; `git.enabled: true`; `git.base_branch: main`; `git.create_branches: false`; `git.skip_push_after_commit: true`.
- The conversion request supersedes the historical output path and plan-only instruction above. The active entrypoint is `.ai-factory/plans/v1-04-llm-gateway-token-efficiency/index.md`, and the conversion includes implementation corrections found during verification. Other original requirements remain in force.

## Roadmap Linkage

Milestone: "v1-04 Script Ingestion and Narrative Planning"

Rationale: The completed roadmap milestone introduced the structured path for the three named stages. This bundle records additional work against its detailed contracts and preserves the default offline graph.

## Requirements Reconciliation

Authority: The Original Request supplies scope and requirements, with the conversion supersession noted above. `.ai-factory/RULES.md` and `.ai-factory/ARCHITECTURE.md` define boundaries. The roadmap supplies scope; `docs/workflow-runtime.md`, `docs/project-format.md`, and `docs/adr/0001-standalone-core.md` supply runtime, persistence and provider opt-in constraints. The pre-commit recomputation rule applies to local stubs; a potentially dispatched external effect cannot be resent even after explicit `--continue`. The original effect key applies to legacy runs; new structured runs use a versioned structured key (Task 5). Typed outputs can persist as workflow artifacts; raw source, prompts, provider replies, secrets and exceptions stay out of the ledger and checkpoints.

| Supported combination | Source | Durable result and verification |
| --- | --- | --- |
| Default offline or historical registration | ADR → explicit opt-in; runtime → CLI and restart | Keep legacy recipe and receipt identities. Verify a pending independently seeded v1 run, with no provider or script access. |
| Structured pinned revision or explicit script; DeepSeek configured, disabled or fixture injected | Original Request; project format → version axes; architecture → workspace ownership | Pin revision and source bytes; reject invalid, oversized or changed sources and disabled/changed backend before send. Verify both published v2 fixture routes, credential-free committed replay, and offline wire classification. |
| Cache miss, verified hit or committed result before receipt | Original Request; runtime → Cache, receipts, and restart | Miss reserves before dispatch; hit attaches a new receipt without a paid attempt; replay restores exact bytes and original usage. Verify atomic finalization, version/digest corruption, and input mutations. |
| Invalid reply, complete rate rejection, definitive failure or uncertainty | Rules → no ambiguous resend; runtime → Failure, repair, and accounting | Only the first two can consume bounded retry credits under the original deadline. Verify replay after each ledger outcome and after an incomplete 429. |
| Missing checkpoint with registration only, or with durable stage progress | Runtime → Restart and recovery policy | Only the former can bootstrap. Verify missing shared saver and missing per-run thread; unrelated cache-only data is not progress. |
| Interrupt before send, after possible send, or after durable commit | Original Request; runtime → Exit codes and cancellation | Pre-send cancellation records no send, uncertainty blocks replay, committed results survive. Verify graph SIGINT, cleanup and read-only usage afterward. |
| Complete, partial, absent or cached usage | Original Request; runtime → `workflow usage` output | Record independent provider fields, historical prices and actual timing. Verify null/zero, known subtotals and complete-field totals, cache hits and same-run reporting. |

## Architecture and Decisions

- `transport/` is the composition root. `services/` owns ports and orchestration, `repositories/` owns persistence and paths, `generation/` owns stage contracts, and the graph continues to consume injected dependencies.
- Leave v1 effect bytes and checkpoint identities intact. New versioned storage/contract writes must preserve older readers' data through explicit compatibility paths. Keep a project-local cache identity separate from the effect identity.
- Ledger first, transport second, success accounting and result together, receipt last. An uncertain durable dispatch is a terminal replay decision. No separate scheduler, provider background worker or implicit retry.

## Phase Index

1. [Phase 1: Structured provider and stage inputs](phase-01-provider-and-context.md) — Tasks 1–2
2. [Phase 2: Durable generation and bounded retries](phase-02-durable-gateway.md) — Tasks 3–4
3. [Phase 3: Workflow integration, diagnostics and compatibility](phase-03-workflow-and-diagnostics.md) — Tasks 5–7

## Cross-Phase Dependencies

- Task 2 uses Task 1's request and budget contracts.
- Task 3 uses Tasks 1–2 to store safe attempt metadata and cache typed output.
- Task 4 consumes Tasks 1–3: one attempt, valid stage input, and a durable reservation.
- Task 5 injects Task 4 and uses Task 3's progress and binding contracts.
- Task 6 uses Task 3's measurements and Task 5's workflow and cancellation semantics.
- Task 7 verifies Tasks 5–6 through the public entry points.

## Tasks

All seven capabilities have an existing implementation. The conversion audit found remaining requirements or missing evidence in each task; checkboxes reflect full acceptance, not whether baseline code exists. The phase files distinguish corrections made during conversion from remaining work.

| Phase | Corrected in this conversion | Still required for acceptance |
| --- | --- | --- |
| 1 | Bounded script reads, strict JSON number/version checks, stage-relative ordering and reference kinds, narrower catalog and review selection, complete-429 gating, and protected wire options. | Versioned parse outputs with resolved IDs and field bounds, required facts across every budget-reduction path, inherited transport-log isolation, and the full fixture/repair matrix. |
| 2 | Atomic registration and success accounting, durable pre-dispatch expiry, cancellable waits, missing-saver guard, terminal replay, and exact cache-hit recovery. | Enforce quota check inside the reservation transaction, finish corrupt-layout and clock edge checks, and prove compatibility and failure windows with real SQLite. |
| 3 | Versioned structured effect identity, cold-dispatch policy drift guard, prerequisite receipt checks, and independent usage totals. | Persist lookup and elapsed metrics, distinguish fresh offline diagnostics, complete sanitized guidance/privacy checks, and prove real CLI and prior-layout restart combinations. |

### Phase 1: Structured provider and stage inputs

- [x] Task 1: Bound the single provider attempt ([details](phase-01-provider-and-context.md#task-1-bound-the-single-provider-attempt))
- [x] Task 2: Project and validate bounded stage inputs ([details](phase-01-provider-and-context.md#task-2-project-and-validate-bounded-stage-inputs)) (depends on 1)

### Phase 2: Durable generation and bounded retries

- [x] Task 3: Make registration, stage progress and reservations durable ([details](phase-02-durable-gateway.md#task-3-make-registration-stage-progress-and-reservations-durable)) (depends on 1, 2)
- [x] Task 4: Enforce cache identity, original deadlines and replay policy ([details](phase-02-durable-gateway.md#task-4-enforce-cache-identity-original-deadlines-and-replay-policy)) (depends on 1, 2, 3)

### Phase 3: Workflow integration, diagnostics and compatibility

- [x] Task 5: Bind structured stages to pinned durable workflow identities ([details](phase-03-workflow-and-diagnostics.md#task-5-bind-structured-stages-to-pinned-durable-workflow-identities)) (depends on 3, 4)
- [x] Task 6: Expose read-only usage and actionable CLI outcomes ([details](phase-03-workflow-and-diagnostics.md#task-6-expose-read-only-usage-and-actionable-cli-outcomes)) (depends on 3, 5)
- [x] Task 7: Verify real fixture routes and document operations ([details](phase-03-workflow-and-diagnostics.md#task-7-verify-real-fixture-routes-and-document-operations)) (depends on 5, 6)

## Commit Plan

- Tasks 1–3 baseline: `673d321` (`feat(generation): define structured provider and durable generation storage`). After completing their remaining work, use `fix(generation): enforce structured input and durable admission contracts`.
- Tasks 4–7 baseline: `9584ed6` (`feat(workflow): run bounded structured stages and report usage`). After completing their remaining work, use `fix(workflow): enforce structured replay and diagnostics contracts`.
- Keep commits local on the existing `main` unless explicitly asked to push.

## Definition of Done

- `v1-04-llm-gateway-token-efficiency` produces typed results for all three stages via the normal graph, with versioned minimal inputs and no business payload in checkpoints.
- Verified identical inputs can reuse a cache entry; relevant source/model/prompt/schema changes cannot. Same-run recovery reproduces receipt bytes with no dispatch or repeated accounting. No unresolved or terminal effect is sent again; missing checkpoint history with durable progress fails closed.
- Retry, wait, cancellation and deadline behavior is bounded. Provider-free diagnostics distinguish complete, unknown, recovered, and cache-hit measurements and provide fixed actionable messages.
- Legacy revisions and registered runs read and resume; published head and artist data are preserved. Offline tests and docs cover ordinary entry points.

## Follow-up

Use `/aif-implement @.ai-factory/plans/v1-04-llm-gateway-token-efficiency/index.md` and explicitly select that same entrypoint when verifying on `main`. Update only the index task checkboxes when each task meets acceptance.
