<!-- aif:plan-mode:ultra -->
# Ultra Implementation Plan: v1-14-end-to-end-mvp

Artifact ID: `v1-14-end-to-end-mvp`  
Mode: ultra  
Branch: main  
Created: 2026-12-03  
Status: implementation complete; V1 release sign-off tracked in v1-15. Historical task ledger preserved.

## Original Request

v1-14-end-to-end-mvp


MANDATORY PLAN ID AND GIT POLICY:
- Exact canonical plan slug/stem: v1-14-end-to-end-mvp
- Required plan output: .ai-factory/plans/v1-14-end-to-end-mvp/index.md
- Use this exact slug as the plan artifact name. It must begin with v1-14-; do not prepend feature-, fix-, a branch name, sequential digits, or any other prefix.
- Read and honor `.ai-factory/config.yaml`: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`. If those values do not match, report the blocker rather than creating a differently named artifact.
- Stay on the existing `main` branch for planning, code changes, verification and commits. Never create or switch to a feature branch or worktree; do not propose a PR/merge workflow. Do not use `--parallel`. Do not implicitly push.
- Preserve the exact slug in the plan heading, artifact ID, phase references, acceptance criteria and follow-up instructions.
- This invocation creates a PLAN only: no application code changes yet.

Create an ULTRA implementation plan to finish and validate NemuGraph V1. Preserve ID v1-14. Depends on v1-01 through v1-13, including Visual Development. Treat preceding plans as existing contracts and reconcile any interface drift; do not redesign subsystems without evidence.

Deliver a complete workflow:
- `nemu init` to create a project;
- `nemu plan` to turn Markdown script into structured scenes, pages and panels; optional Visual Bible candidate generation/review before visual rendering;
- `nemu build --mode structural` to create deterministic RTL SVG pages;
- `nemu build --mode visual` to render optional ComfyUI draft panels;
- `nemu revise` and resume/review to target panel revisions;
- `nemu export` to write PNG, PDF and layered ORA;
- Krita docker to open/edit `.kra` pages and concept sheets, approve Visual Bible references, request panel regeneration and explicitly sync approved changes.

Specify exact final CLI flags and local API schema, project configuration, sample chapter fixture, startup/stop/health semantics, migration rules and error handling. Check LangGraph resume, checkpoint persistence and idempotency under process crashes. Run a no-API/no-GPU test suite using fake LLM/ComfyUI, snapshot/layout tests, API contract tests, and optional real DeepSeek/ComfyUI/Krita smoke tests. Add token/cost/cache metrics and performance baselines without inventing target numbers. Document installation, troubleshooting, security defaults, data ownership, manual artist-edit preservation and known V1 limitations.

Do not add web editor, LoRA training, full VLM reviewer, autonomous agent swarm or cloud infrastructure. Definition of done: a multi-page chapter can be planned, supported by optional approved concept art, built, optionally visualized, imported/editable in Krita, revised at one panel without chapter-wide reprocessing, and exported; offline CI passes, opt-in live tests are documented, and no manual art is silently destroyed.

## Settings

- Testing: yes
- Logging: verbose
- Docs: yes; mandatory `/aif-docs` checkpoint
- Git: `enabled: true`, `base_branch: main`, `create_branches: false`, `skip_push_after_commit: true`; stay on the existing `main` for the entire workflow.
- Plan ID format: `slug`; verification mode: `normal`.

## Roadmap Linkage

Milestone: "none"  
Rationale: `.ai-factory/ROADMAP.md` uses older numbering and has no v1-14 delivery milestone; linking to its first unchecked entry would misstate this plan. Use the predecessor bundle IDs below. No roadmap change is necessary to execute this plan.

## Requirements Reconciliation

Authority: the Original Request defines scope, delivery and Git constraints. `.ai-factory/RULES.md` and `.ai-factory/ARCHITECTURE.md` govern dependency boundaries; where the architecture describes a broader CLI import allowance, follow the rule to use the existing `transport.workflow_runtime` façade. The v1-01 through v1-13 plans define prior intended behavior; existing codecs and consumed public interfaces govern compatibility. The cases of implementation drift below have explicit corrective tasks.

| Required predecessor contract | Reconciliation and verification |
|---|---|
| [v1-01 foundation](../v1-01-project-foundation-architecture/index.md), [v1-02 persistence](../v1-02-domain-models-project-persistence/index.md) | Preserve owned paths, architecture test, v1 read-through and v2 sidecars. Verify new seed and first catalog via public commands plus existing v1/v2 data through real readers. |
| [v1-03 LangGraph](../v1-03-langgraph-workflow-runtime/index.md), [v1-04 LLM gateway](../v1-04-llm-gateway-token-efficiency/index.md) | Use existing official SQLite saver, durable effect/attempt ledgers and bounded generation. Extend crash and historical migration coverage, retain no-redispatch on possible send. |
| [v1-05 narrative](../v1-05-script-narrative-planning/index.md), [v1-06 continuity](../v1-06-visual-continuity/index.md), [v1-08 direction](../v1-08-panel-direction-visual-language/index.md) | StoryPlan has scenes, beats and page allocations; only direction gives stable panels; preserve original source and exact evidence. Verify cold vs replay, options and digest changes, and new chapter projection for editor. |
| [v1-07 Visual Development](../v1-07-concept-art-visual-development/index.md) | Candidates, artist media, approval and freshness are separate. Verify no approval and rejected/pending cases remain structural-only capable, exact approved version reaches visual pin, and post-projection sheet submission repins StoryPlan and preset without relaxing ancestry. |
| [v1-09 RTL layout](../v1-09-structural-nemu-layout/index.md), [v1-10 ComfyUI](../v1-10-comfyui-render-backend/index.md), [v1-11 export](../v1-11-layered-page-composition-export/index.md) | Structural build is pure/offline; visual build is single-target and optional. One immutable per-page ORA/PNG/PDF set and protected overlays; use stable IDs, deterministic snapshots and actual verified artifact reads. |
| [v1-12 incremental review](../v1-12-review-incremental-revision/index.md) | Current CLI loses deferred policy on reopen; scoped executor and edited render pins are incomplete; approval advances a pointer but does not export. Pin/replay the policy, preserve receipt-backed draft selection across successive approvals, and bridge sealed approval to export without recomputing siblings. |
| [v1-13 editor API](../v1-13-krita-plugin-local-api/index.md) | Existing `LocalApiApp` routes and DTOs refine the early read-only design; the checked-in OpenAPI and shipping host actions lag. Verify read-only and opt-in command surfaces, exact approvals, separate Core/host operation and additive refresh. |

| Supported workflow combination | Accepted inputs, state, effects and verification |
|---|---|
| New or existing project | Init on a new root publishes the initial head; exact repeat is a no-op. Existing published data is read via its native codec and not rewritten. Invalid destination, future version or corrupt history produces a fixed error; test actual legacy bytes and a real v2 authoring fixture. |
| Plain plan or optional concept | Exact script/base pins produce story/continuity/direction. Story-only allows a human gate before direction; pending and rejected concepts leave canonical catalog untouched. Approval-only descendant adds new direction pins without rerunning story/continuity. Test v1-07 fixture-media and explicit artist PNG. |
| Structural or visual | Verified direction yields content-addressed RTL SVG pages without services. A verified manifest and exact page/panel/recipe pins select one draft with explicit render backend; pending is resumable, ambiguous is not resubmitted. Compare source/layout snapshots and fake backend dispatch count. |
| Published vs accepted review | Exact baseline/head + scope enter a human gate. Exact revise decision may require approved renderer dispatch before the next gate; reject leaves pointer unchanged, approve moves it once. Accepted export keeps original artist overlay/untouched pages. Verify restart/replay and stale candidate rejection. |
| Read-only or commands + host | Authenticated read-only by default; explicit actor and extension enable writes. Validate SHA-256 and explicit identities before import, attach or sync. Test delayed callbacks, reopened sync, durable sheet registration, and real loopback startup/stop separately from socket-disabled tests. |

## Architecture and Decisions

- Thin CLI façades in the existing composition root; no second scheduler, render or checkpoint engine. Keep immutable artifacts, creative head and accepted review pointer separate.
- Initial output is one project/one chapter journey with per-page exports. Visual references are optional and version-bound; a draft is never an approval. Only opt-in `editor prepare` projects empty-seed creative pages for Krita and binds exact IDs; no automatic rewrite of authored chapters.
- Do not add a web editor, LoRA training, full VLM reviewer, autonomous swarm or cloud infrastructure. Per-page flattened PDF and raster lettering remain V1 limits. Real provider/GPU/host smoke is separate from the offline gate.
- Plan-time evidence is source and contract inspection; release gates and live runs are implementation tasks. No latency or spending target is assumed.

## Phase Index

1. [Phase 1: v1-14-end-to-end-mvp project and planning](phase-01-project-and-planning.md) — Tasks 1–3
2. [Phase 2: v1-14-end-to-end-mvp build, revise and export](phase-02-build-revise-export.md) — Tasks 4–6
3. [Phase 3: v1-14-end-to-end-mvp editor integration](phase-03-editor-integration.md) — Tasks 7–9
4. [Phase 4: v1-14-end-to-end-mvp release validation](phase-04-release-validation.md) — Tasks 10–12

## Cross-Phase Dependencies

- Task 3 uses Task 1's public catalog bootstrap before Task 2's story-only planning and supplies the concept rebind inputs exercised in Tasks 7 and 9.
- Task 4 depends on Task 2 for manifest-ready direction and Task 3 for exact optional concept fixtures.
- Task 7 depends on Task 3 for concept scope and Tasks 4 and 6 for structural and export lineage.
- Task 9 depends on Tasks 3, 7 and 8 for versioned concept review, exact bindings and durable API jobs.
- Task 10 depends on Tasks 2, 5, 6 and 8 for the actual restartable entry points. Task 5 owns implementation of persisted render policy; Task 10 owns its compatibility and process-crash proof. Task 11 uses those replay/attempt semantics.
- Task 12 depends on Tasks 3, 6, 9, 10 and 11 for the fixture, full workflow, crash gate and recorded observations.

## Tasks

### Phase 1: Project and planning

- [x] Task 1: Initialize one chapter safely ([details](phase-01-project-and-planning.md#task-1-initialize-one-chapter-safely))
- [x] Task 2: Plan with existing durable stages ([details](phase-01-project-and-planning.md#task-2-plan-with-existing-durable-stages)) (depends on 1)
- [x] Task 3: Pin the sample and Visual Bible handoff ([details](phase-01-project-and-planning.md#task-3-pin-the-sample-and-visual-bible-handoff)) (depends on 1, 2)

### Phase 2: Build, revise and export

- [x] Task 4: Build structural pages and optional visual drafts ([details](phase-02-build-revise-export.md#task-4-build-structural-pages-and-optional-visual-drafts)) (depends on 2, 3)
- [x] Task 5: Expose exact panel review and resume ([details](phase-02-build-revise-export.md#task-5-expose-exact-panel-review-and-resume)) (depends on 4)
- [x] Task 6: Export base and accepted panel deliveries ([details](phase-02-build-revise-export.md#task-6-export-base-and-accepted-panel-deliveries)) (depends on 4, 5)

### Phase 3: Editor integration

- [x] Task 7: Publish exact editor bindings ([details](phase-03-editor-integration.md#task-7-publish-exact-editor-bindings)) (depends on 3, 4, 6)
- [x] Task 8: Freeze the loopback API and recovery semantics ([details](phase-03-editor-integration.md#task-8-freeze-the-loopback-api-and-recovery-semantics)) (depends on 7)
- [x] Task 9: Finish the Krita docker actions ([details](phase-03-editor-integration.md#task-9-finish-the-krita-docker-actions)) (depends on 3, 7, 8)

### Phase 4: Release validation

- [x] Task 10: Close resume and migration gaps ([details](phase-04-release-validation.md#task-10-close-resume-and-migration-gaps)) (depends on 2, 5, 6, 8)
- [x] Task 11: Measure real work and reuse ([details](phase-04-release-validation.md#task-11-measure-real-work-and-reuse)) (depends on 10)
- [x] Task 12: Gate and document the complete release journey ([details](phase-04-release-validation.md#task-12-gate-and-document-the-complete-release-journey)) (depends on 3, 6, 9, 10, 11)

## Commit Plan

- **Commit 1** (after Tasks 1–3): `feat: initialize workspaces and plan chapters`
- **Commit 2** (after Tasks 4–6): `feat: build pages and export reviewed panel revisions`
- **Commit 3** (after Tasks 7–9): `feat: complete the Krita editor journey`
- **Commit 4** (after Tasks 10–12): `test: validate the offline v1 delivery journey`

Use local checkpoints on `main`; no implicit push.

## Definition of Done

- `v1-14-end-to-end-mvp`: a fresh project produces a multi-page RTL chapter from Markdown; the explicit no-concept and approved-concept paths both work and never implicitly render.
- `v1-14-end-to-end-mvp`: optional ComfyUI draft, one-panel accepted revision with no chapter-wide reprocessing, and verified layered ORA, PNG and PDF outputs.
- `v1-14-end-to-end-mvp`: editable Krita pages and concept sheets, exact human approval, regeneration and explicit sync; manual paint, prior drafts and artist-owned files survive.
- `v1-14-end-to-end-mvp`: migration and cross-process recovery tests pass, API/OpenAPI parity holds, socket-disabled CI and its isolated loopback process check pass, observed metrics are recorded, and independent live smoke instructions are documented.

## Follow-up

When authorized, run `/aif-implement @.ai-factory/plans/v1-14-end-to-end-mvp/index.md` on `main`. Use the explicit `v1-14-end-to-end-mvp` artifact because predecessor plans coexist. After implementation and the docs checkpoint, run `/aif-verify` on `main` against `.ai-factory/plans/v1-14-end-to-end-mvp/index.md`.
