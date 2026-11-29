<!-- aif:plan-mode:ultra -->
# Ultra Implementation Plan: v1-03-langgraph-workflow-runtime

Artifact ID: `v1-03-langgraph-workflow-runtime`  
Milestone ID: `v1-03`  
Mode: ultra  
Branch: `main`  
Created: 2026-11-29  
Depends on: [`v1-01`](../v1-01-project-foundation-architecture/index.md) and [`v1-02`](../v1-02-domain-models-project-persistence/index.md)

## Original Request
v1-03-langgraph-workflow-runtime


MANDATORY PLAN ID AND GIT POLICY:
- Exact canonical plan slug/stem: v1-03-langgraph-workflow-runtime
- Required plan output: .ai-factory/plans/v1-03-langgraph-workflow-runtime/index.md
- Use this exact slug as the plan artifact name. It must begin with v1-03-; do not prepend feature-, fix-, a branch name, sequential digits, or any other prefix.
- Read and honor `.ai-factory/config.yaml`: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`. If those values do not match, report the blocker rather than creating a differently named artifact.
- Stay on the existing `main` branch for planning, code changes, verification and commits. Never create or switch to a feature branch or worktree; do not propose a PR/merge workflow. Do not use `--parallel`. Do not implicitly push.
- Preserve the exact slug in the plan heading, artifact ID, phase references, acceptance criteria and follow-up instructions.
- This invocation creates a PLAN only: no application code changes yet.

Create an ULTRA implementation plan for the LangGraph orchestration runtime of NemuGraph. Preserve ID v1-03. Depends on v1-01 and v1-02.

Use LangGraph StateGraph as the authoritative workflow execution engine. Define typed minimal state containing project/chapter/revision IDs, artifact references, stage statuses, selected mode, warnings and bounded retry budget. Plan nodes and guarded transitions for load, script parse, narrative plan, continuity, optional concept development and concept approval, direction, layout, optional render, compose, review and export. Early phases can use deterministic stub nodes.

Requirements:
1. SQLite-backed checkpointer chosen from the actual installed LangGraph ecosystem, with persistent threads and explicit resume commands.
2. Conditional routes for structural-only mode, optional concept development and ComfyUI visual mode; bounded error and retry paths.
3. Use `interrupt()` and explicit resume semantics for optional human approval. Avoid side effects being repeated by node replay.
4. Keep business artifacts outside graph checkpoint state, referenced via stable IDs and revisions.
5. Define task/idempotency keys, external side-effect guards and crash recovery policies before wiring image-generation nodes.
6. Register nodes through dependency injection, not imports of concrete providers in graph definitions.
7. Expose workflow status and resume through a service API usable by CLI and later Krita plugin.
8. Provide transition diagrams, inspection/trace logging and deterministic offline integration tests, including process restart.

Do not implement autonomous multi-agent loops or duplicate LangGraph's checkpoint engine. Acceptance: complete stub graph, resumable interrupted execution, deterministic conditional branching, idempotent stubs and tests validating that restart does not repeat committed effects. Resolve exact package/API versions against repository dependencies.

## Settings

- Testing: yes
- Logging: verbose
- Docs: yes
- Language: English for UI and artifacts; keep technical terms.
- `.ai-factory/config.yaml`: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`, `git.skip_push_after_commit: true`, and `workflow.verify_mode: normal`. The current branch was verified as `main`. No automatic milestone linking applies because there is no configured roadmap file on disk.

## Requirements Reconciliation

Authority: the Original Request defines v1-03 behavior and Git policy. The completed v1-01/v1-02 plans, checked-in code and project docs define compatibility constraints. `docs/architecture.md` → Process model and `docs/adr/0001-standalone-core.md` describe the older checkpoint-free baseline; v1-03 adds durable chapter runs and preserves synchronous in-process execution and the ephemeral project-status graph. `docs/krita-contract.md` → API v1 surface remains read-only; a reusable in-process service serves the CLI now and is callable from a future adapter, with no new HTTP route in this milestone.

| Supported combination or decision | Source | Persisted behavior and verification |
|---|---|---|
| `structural`, concept off, approval off | Original Request §2 | Mark concept, approval and render skipped. Compose from layout only; no concept or render receipt. Test exact edges and artifacts. |
| `structural`, concept on, approval off | Original Request §§2–3 | Emit one text-only concept marker; skip approval and render. Verify no interrupt or render receipt. |
| `structural`, concept on, approval on | Original Request §§2–3 | Commit the concept receipt then interrupt. Approve proceeds without render; reject is terminal with no direction or export. Test both. |
| `comfyui`, concept off, approval off | Original Request §§2, 5–6 and Acceptance | Skip concept/approval, invoke only the injected offline render stub after layout, and compose with its receipt. No live backend. |
| `comfyui`, concept on, approval off | Original Request §§2, 5–6 and Acceptance | One concept and one render stub receipt. No approval checkpoint or provider call. |
| `comfyui`, concept on, approval on | Original Request §§2–3, 5–6 | Pause after concept and before direction/render. Approve creates one local render receipt; reject creates none. Verify across process restart. |
| Either mode, approval on without concept | Original Request §3 | Validation rejects the combination before registration or effects. Test both modes. |
| Known safe retry, fatal failure, or unexpected process stop | Original Request §§1–2, 5, 8 | Decrement persisted budget only on safe retry; fatal/exhaustion terminates; interruption with pending work requires explicit continue. Test pre-commit and post-commit process death. |
| Approval decision returned to the node, then process dies before the node finishes | Original Request §§3, 8; verified SQLite saver behavior | If the original interrupt is still active, reject `--continue` and require a new explicit decision for the same ID. Verify no concept or downstream effect repeats. |
| Unfinished bootstrap versus missing run progress | Original Request §§1, 4–5; `docs/architecture.md` → Publication protocol | Start may finish a provably empty bootstrap. If committed receipts survive without a checkpoint for the registered run, start/status/resume fail closed. |
| Offline trace and error storage | Original Request §§4, 8; `docs/architecture.md` → Error mapping | Keep local trace events; suppress inherited remote tracing. Verify private error text is absent from saver writes as well as service output and logs. |
| Pinned revision, externalized artifacts | Original Request §§4–5; `docs/project-format.md`; v1-02 | Publish a copy of `tests/fixtures/example-project-v2` with the existing real verifier, then run it. Check pinned IDs, reference-only graph state, no change to revision/head/artist bytes, and in-memory legacy reads. |
| Installed APIs and guard boundary | `pyproject.toml`; `docs/architecture.md` → Package boundaries; Original Request §§1, 5–6 | Verify LangGraph 1.2.24 plus official synchronous SQLite saver 3.1.3. The effect receipt is separate from the checkpoint, stage registration is injected, and ambiguous external sends are never blindly retried. |

## Architecture and Decisions

- `StateGraph` exclusively decides execution and next-node scheduling. `SqliteSaver` persists threads and interrupt state in `.nemu/workflow-checkpoints.sqlite3`; callers reuse a project-scoped run UUID as `thread_id`. Immutable request binding and effect receipts are in `.nemu/workflow-effects.sqlite3`. A separate SQLite write lock serializes runtime operations per project; it stores no progress.
- State pins project/chapter/revision IDs and carries only selectors, stage status, stable artifact pointers, bounded warnings/retry budget, and a safe terminal outcome. Project revision publication remains independently authoritative in `.nemu/state.sqlite3`. The runtime reads published snapshots through the existing v2/legacy reader.
- Approval uses an interrupt-ID-targeted `Command`. A saved pending node without an interrupt resumes explicitly with `invoke(None, ...)`; an active interrupt still requires a fresh explicit decision. No implicit resubmission, automated creative loop, or custom checkpoint implementation.
- The `comfyui` selector exercises the visual branch against an offline stub. Actual image generation, a ComfyUI client, script parsing, render/compose/export media and a Krita transport are later work. Local stub receipts commit atomically; future external dispatch requires its own persisted intent and reconciliation contract before enablement.
- No blocking design question remains for the stub scope. The real provider idempotency capability is deliberately a prerequisite of later provider integration.

## Phase Index

1. [Phase 1: Runtime foundation](phase-01-runtime-foundation.md) — Tasks 1–2
2. [Phase 2: Effect safety and StateGraph](phase-02-effects-and-stategraph.md) — Tasks 3–4
3. [Phase 3: Service, CLI and restart verification](phase-03-service-and-restart.md) — Tasks 5–6

## Cross-Phase Dependencies

- Task 2 uses the verified APIs from Task 1.
- Task 3 uses the saver boundary and initialized request/state contracts from Tasks 1–2.
- Task 4 uses Task 2's schema and Task 3's verified receipts, so replay guards exist before the visual branch is registered.
- Task 5 uses the project-scoped repository session from Task 3 and compiled graph from Task 4.
- Task 6 exercises the normal service and CLI entry points from Task 5 against the actual effect storage from Task 3.

## Tasks

### Phase 1: Runtime foundation

- [x] Task 1: Select and verify the SQLite saver ([details](phase-01-runtime-foundation.md#task-1-select-and-verify-the-sqlite-saver))
- [x] Task 2: Define checkpoint state and service contracts ([details](phase-01-runtime-foundation.md#task-2-define-checkpoint-state-and-service-contracts)) (depends on 1)

### Phase 2: Effect safety and StateGraph

- [x] Task 3: Guard local effects and specify external recovery ([details](phase-02-effects-and-stategraph.md#task-3-guard-local-effects-and-specify-external-recovery)) (depends on 1, 2)
- [x] Task 4: Build the guarded injected stub graph ([details](phase-02-effects-and-stategraph.md#task-4-build-the-guarded-injected-stub-graph)) (depends on 2, 3)

### Phase 3: Service, CLI and restart verification

- [x] Task 5: Expose start, status and explicit resume ([details](phase-03-service-and-restart.md#task-5-expose-start-status-and-explicit-resume)) (depends on 3, 4)
- [x] Task 6: Prove process restart and document the runtime ([details](phase-03-service-and-restart.md#task-6-prove-process-restart-and-document-the-runtime)) (depends on 3, 5)

## Commit Plan

- **Commit 1** (after Tasks 1–3): `feat(workflow): add durable workflow contracts and effect storage`
- **Commit 2** (after Tasks 4–6): `feat(workflow): add resumable chapter orchestration and CLI`
- Future implementation commits are local on the existing `main` branch. No automatic push.

## Definition of Done

- `v1-03-langgraph-workflow-runtime` acceptance: the full injected stub `StateGraph` exposes deterministic structural and visual routes, explicit optional approval, terminal outcomes, and a bounded retry budget.
- The official SQLite saver resumes a waiting thread after process restart; unapproved, stale and terminal resume attempts cannot advance it.
- A process killed immediately after effect commit resumes without rerunning that producer or duplicating its artifact; a kill before commit leaves no completed effect and permits safe stub recomputation.
- The CLI and in-process service expose status and explicit resume, including bounded trace inspection; checkpoint values carry no business payloads. Revision publication and artist-owned files are unchanged.
- Missing checkpoints with surviving receipts fail closed. Unexpected node failures persist only a sanitized error, and chapter runs attach no remote tracer even when the environment enables one.
- Verification is offline and covers published v2 fixture data and a legacy read. Document actual package/API versions and run the checks in Phase 3.

## Follow-up

When approved, implement `v1-03-langgraph-workflow-runtime` on the existing `main` branch by explicitly targeting `@.ai-factory/plans/v1-03-langgraph-workflow-runtime/index.md` with `/aif-implement`. Use the same explicit artifact for verification because multiple plans share `main`. Leave progress in this index, and keep any later commits local unless the user explicitly requests a push.
