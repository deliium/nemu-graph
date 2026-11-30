<!-- aif:plan-mode:ultra -->
# Ultra Implementation Plan: v1-06-visual-continuity

Artifact ID: `v1-06-visual-continuity`

Milestone ID: `v1-06`

Mode: ultra

Branch: `main`

Created: 2026-11-30

The renderer-independent continuity engine tracks sourced state across scenes and mapped panels, reports contradictions without inventing canonical changes, and exposes compact panel context and optional approved asset pins. This index is the plan entrypoint and sole progress ledger.

Artifact layout clarification: the follow-up removed the single-file landing page named in the historical Original Request. This Ultra bundle is the only active artifact.

Depends on: [v1-02 domain models and project persistence](../v1-02-domain-models-project-persistence/index.md) and [v1-05 script and narrative planning](../v1-05-script-narrative-planning/index.md).

Integrates with: [v1-03 LangGraph workflow runtime](../v1-03-langgraph-workflow-runtime/index.md) and [v1-04 LLM gateway and context projection](../v1-04-llm-gateway-token-efficiency/index.md). Approved v1-07 Visual Bible data is optional.

## Original Request
v1-06-visual-continuity

MANDATORY PLAN ID AND GIT POLICY:
- Exact canonical plan slug/stem: v1-06-visual-continuity
- Required plan output: .ai-factory/plans/v1-06-visual-continuity.md
- Use this exact slug as the plan artifact name. It must begin with v1-06-; do not prepend feature-, fix-, a branch name, sequential digits, or any other prefix.
- Read and honor `.ai-factory/config.yaml`: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`. If those values do not match, report the blocker rather than creating a differently named artifact.
- Stay on the existing `main` branch for planning, code changes, verification and commits. Never create or switch to a feature branch or worktree; do not propose a PR/merge workflow. Do not use `--parallel`. Do not implicitly push.
- Preserve the exact slug in the plan heading, artifact ID, phase references, acceptance criteria and follow-up instructions.
- This invocation creates a PLAN only: no application code changes yet.

Plan NemuGraph's renderer-independent continuity engine. Preserve ID v1-06. Depends on v1-02 and v1-05; integrates with v1-03 and v1-04.

Model immutable appearance traits, named costume variants, recurring locations, props, character presence, relative position, facing direction, environmental changes and explicit event-driven transitions. Emit compact continuity snapshots scoped to each scene/panel and reference assets by stable ID. Detect contradictions across consecutive scenes and provide actionable diagnostics.

Distinguish author-provided facts from inferred or missing information; never fabricate a canonical change without source evidence or an explicit decision. Resolve optional approved Visual Bible references from v1-07 when available. Make snapshots useful to panel direction and optional ComfyUI reference injection but do not require image models, training or image recognition.

Acceptance: character/prop tracking across several scenes, explicit clothing changes retained, contradictory state detected, compact prompt context and offline deterministic tests. Include schema dependencies, revision invalidation and error recovery.

## Settings

- Testing: yes; deterministic socket-disabled tests, with any v1-05 LLM calls mocked.
- Logging: verbose; fixed event names and allowlisted metadata only.
- Docs: yes; mandatory `/aif-docs` checkpoint.
- `workflow.plan_id_format: slug`, `workflow.verify_mode: normal`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`, `git.skip_push_after_commit: true`.

## Roadmap Linkage

Milestone: "none"

Rationale: `.ai-factory/ROADMAP.md` assigns v1-05 to Visual Generation, v1-06 to Composition and Export, and v1-07 to the Read-Only Local API; the Original Request and existing v1-05 plan identify the distinct story-planning → visual-continuity → optional Visual Bible sequence. Preserve the requested IDs and leave roadmap checkboxes untouched.

## Requirements Reconciliation

Authority: The Original Request determines feature scope, IDs and Git constraints; `.ai-factory/RULES.md` and `.ai-factory/ARCHITECTURE.md` govern boundaries; `docs/project-format.md`, `docs/workflow-runtime.md` and the linked prerequisite plan describe the existing contracts. The legacy v1-04 advisory report and source-anchored v1-05 StoryPlan have different semantics and remain independent. The existing in-progress v1-05 work is a prerequisite, not part of this implementation.

| Case | Accepted input, outcome and invariant | Source and verification |
| --- | --- | --- |
| A | Exact published StoryPlan plus author facts/explicit decision: compile ordered state, apply the supported transition and produce immutable scene snapshots. No Markdown reparse, provider, renderer or head advancement. | Original Request; runtime § Artifact and visual handoff. Three-scene costume/custody/environment fixture. |
| B | Only matching `UUID@version` StoryPlan hints are inferred. An unexplained difference or bad precondition yields an anchored finding; disputed state cannot become canonical across a scene cut. | Original Request; rules on sanitized failures; `services/story_planning.py`. Compare carried disputes, exact/wrong-version hints, and anchored resolution. |
| C | A correctly bound v2 panel gets scene state at its event, with no evidence from later events. Unbound panels get panel-ID findings and no invented event anchor. Off-panel custody does not establish visibility. | Original Request; project format §§ Explicit Japanese reading order, V1 migration. Test checked-in v2 project, before/after bindings, and absent holder cases. |
| D | Exact approved catalog records enrich matching confirmed subjects. An inapplicable approval yields text-only or identity-only context, a disputed costume suppresses its character's pins, and corrupt linkage fails closed. Render pins are opt-in. | Original Request; project format §§ Visual bible and Markdown sources, Assets and immutable paths. Verify version selection, disputed fallback, UTF-8 budget and opt-in fake renderer. |
| E | A new revision, plan, authored input or recipe version recomputes the timeline; reusing the same run with changed pins fails. Historical artifacts remain readable without migration on read. Bad inputs never publish. | Original Request; rules on idempotency. Verify real v5 read-only and v5→v6 paths, invalid bindings and effect-key mismatch. |
| F | Pending analysis needs matching authored input. A committed publication replays without source; corrupt or mismatched storage fails. A missing checkpoint with durable progress fails status/resume while a valid artifact remains independently readable. | Runtime § Restart and recovery policy. Fault-inject publication→receipt and receipt→checkpoint boundaries and remove the checkpoint after publication. |
| G | Existing offline, structured and story-plan recipes and creative v1/v2 reads stay compatible; continuity is opt-in on the v1-03 graph. | Architecture; runtime §§ Mode and approval matrix, Structured generation, Story planning. Run legacy workflow, CLI, fixture and boundary tests. |

## Architecture and Decisions

- Use an explicit, versioned JSON evidence document under `scripts/` with exact StoryPlan event anchors and optional panel bindings. StoryPlan v1 provides scene/beat order and provenance; existing prose and free-form staging do not reliably encode state transitions. Keep author decisions and relevant inferred hints distinct; no LLM decisions enter canon implicitly.
- Keep continuity as an independently versioned workflow artifact in the effects database. Do not add defaulted fields to existing canonical creative/catalog/StoryPlan models. Publish content and run linkage transactionally; checkpoints and stage receipts contain safe selectors and pointers.
- Use the existing LangGraph `continuity` node in an opt-in `visual-continuity` recipe after a verified `load`, supplied with an already published StoryPlan; preserve all current recipes. The stage performs no external effects and pins the StoryPlan, authored input, storyboard, catalog and recipe version. Treat a committed publication as progress even before its receipt exists.
- Use complete deterministic rebuild on changed pins, including approval or revision changes. Do not use local scene cache reuse across adjacent or recurring-state boundaries. A published artifact remains inspectable even when a later run uses different inputs.
- Keep panel-direction text and optional reference metadata separate. Use the existing asset IDs and exact versions; scope excludes implementing ComfyUI dispatch or v1-07 approvals.

## Prerequisite Check

- The current v1-05 implementation checks for a committed plan before reading Markdown in `_StoryPlanNarrativeProducer.__call__`. The refinement baseline passed all 26 tests from `tests/test_story_plan_workflow.py` and `tests/test_workflow_restart.py`, including publication-to-receipt recovery after source deletion. Re-run those suites before integrating if the prerequisite checkout changes; this recipe consumes only already-published StoryPlans.

## Phase Index

1. [v1-06-visual-continuity Phase 1: Evidence and deterministic state](phase-01-evidence-and-engine.md) — Tasks 1–2
2. [v1-06-visual-continuity Phase 2: Approved references and consumer context](phase-02-approved-references-and-context.md) — Task 3
3. [v1-06-visual-continuity Phase 3: Durable publication and workflow handoff](phase-03-publication-and-workflow.md) — Tasks 4–6

## Cross-Phase Dependencies

- Task 2 depends on Task 1 for validated, anchored state inputs.
- Task 3 depends on Tasks 1–2 for scoped confirmed snapshots and the evidence contract.
- Task 4 depends on Tasks 1–3 for the final canonical artifact schema.
- Task 5 depends on Tasks 1–4 for binding, projection, effect identity and verified backing storage.
- Task 6 depends on Task 5 for the integrated route and recovery APIs.

## Tasks

### Phase 1: Evidence and deterministic state

- [x] Task 1: Define versioned facts and evidence ([details](phase-01-evidence-and-engine.md#task-1-define-versioned-facts-and-evidence))
- [x] Task 2: Reduce scene timelines and report contradictions ([details](phase-01-evidence-and-engine.md#task-2-reduce-scene-timelines-and-report-contradictions)) (depends on 1)

### Phase 2: Approved references and consumer context

- [x] Task 3: Project compact context and approved references ([details](phase-02-approved-references-and-context.md#task-3-project-compact-context-and-approved-references)) (depends on 1, 2)

### Phase 3: Durable publication and workflow handoff

- [x] Task 4: Add immutable publication and invalidation ([details](phase-03-publication-and-workflow.md#task-4-add-immutable-publication-and-invalidation)) (depends on 1, 2, 3)
- [x] Task 5: Run and recover continuity in LangGraph ([details](phase-03-publication-and-workflow.md#task-5-run-and-recover-continuity-in-langgraph)) (depends on 1, 2, 3, 4)
- [x] Task 6: Expose CLI entrypoints and verify the shipped fixture ([details](phase-03-publication-and-workflow.md#task-6-expose-cli-entrypoints-and-verify-the-shipped-fixture)) (depends on 5)

## Commit Plan

- **Commit 1** (after Tasks 1–3): `feat(continuity): reduce source-anchored state and project panel context`
- **Commit 2** (after Tasks 4–6): `feat(workflow): persist and recover visual continuity runs`
- Future commits stay local on the existing `main`; keep prerequisite/user changes out of these checkpoints.

## Definition of Done

- `v1-06-visual-continuity` tracks recurring characters, locations and props across consecutive scenes; an explicit costume change or prop transfer persists and an unsupported change reports the current and previous evidence with a corrective action.
- `v1-06-visual-continuity` emits deterministic scene/panel snapshots and compact context, distinguishes authored facts, decisions, inference and missing state, and returns exact approved asset pins only when applicable.
- `v1-06-visual-continuity` is offline and renderer-independent. Checked-in project and chapter fixtures exercise normal entrypoints, versioned publication, revision invalidation, error recovery and legacy compatibility.

## Follow-up

When authorized, implement `v1-06-visual-continuity` on `main` with `/aif-implement @.ai-factory/plans/v1-06-visual-continuity/index.md`. Select the same bundle for verification and update only this index’s task checkboxes after verification. Keep future commits local on `main`.
