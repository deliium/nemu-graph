<!-- aif:plan-mode:ultra -->
# Ultra Implementation Plan: v1-08-panel-direction-visual-language

Mode: ultra  
Artifact ID: `v1-08-panel-direction-visual-language`  
Milestone ID: `v1-08`  
Branch: `main`  
Created: 2026-12-01

## Original Request
v1-08-panel-direction-visual-language


MANDATORY PLAN ID AND GIT POLICY:
- Exact canonical plan slug/stem: v1-08-panel-direction-visual-language
- Required plan output: .ai-factory/plans/v1-08-panel-direction-visual-language/index.md
- Use this exact slug as the plan artifact name. It must begin with v1-08-; do not prepend feature-, fix-, a branch name, sequential digits, or any other prefix.
- Read and honor `.ai-factory/config.yaml`: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`. If those values do not match, report the blocker rather than creating a differently named artifact.
- Stay on the existing `main` branch for planning, code changes, verification and commits. Never create or switch to a feature branch or worktree; do not propose a PR/merge workflow. Do not use `--parallel`. Do not implicitly push.
- Preserve the exact slug in the plan heading, artifact ID, phase references, acceptance criteria and follow-up instructions.
- This invocation creates a PLAN only: no application code changes yet.

Plan the panel direction subsystem for NemuGraph. Preserve ID v1-08. Depends on v1-04, v1-05, v1-06, v1-07.

Use the LLM only for creative panel decisions: shot scale, camera angle, subject blocking, eyelines, action clarity, emotional intent, panel emphasis, silent/reaction panels, manga-specific transitions and page-turn effects. Produce typed PanelDirection data, not renderer-specific prompt strings.

Support multiple beats per panel and deliberate variation in pacing. Preserve RTL storytelling order, source beat references, dialogue/SFX allocation and continuity snapshots. Incorporate approved Visual Bible styles/references when available, falling back to textual character/location descriptions otherwise. Reserve visual/text regions for later deterministic layout. Renderer-specific prompts are assembled in a separate deterministic adapter. Support page-scoped redirection without regenerating the full chapter.

Tests: known scripts lead to schema-valid panel plans; detect missing text regions, unsupported character references and contradictory eyelines; offline mocked LLM output and targeted revision behavior. No image generation or geometric optimization here.

## Settings

- Testing: yes
- Logging: verbose (allowlisted, content-free events)
- Docs: yes (mandatory `/aif-docs` checkpoint during implementation)
- Verification: normal; use the offline suite, lint, and type checks specified in Phases 3–4.
- Git: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`, `git.skip_push_after_commit: true`. Run planning, implementation, verification, and authorized local commits on the existing `main`. Stop on config or branch drift. Do not create or switch branches, create worktrees, use `--parallel`, or push implicitly.

## Roadmap Linkage

Milestone: "none"  
Rationale: `.ai-factory/ROADMAP.md` uses `v1-08` for Krita Plugin Integration and assigns other meanings to `v1-05`–`v1-07`. The explicit request and completed plan artifacts define the ID and dependencies of this panel-direction subsystem. Do not update or mark the unrelated roadmap entry complete.

## Requirements Reconciliation

Authority: the original request controls feature scope and the exact artifact ID. The predecessor bundles and their shipped contracts govern consumed data. Project rules and architecture govern storage, dependency, and workflow behavior. The roadmap ID mismatch does not alter any behavioral contract.

| Case | Decision and supported combination | Source | Verification evidence |
|---|---|---|---|
| A — Initial direction | Verify published StoryPlan, continuity, base/visual revision and source bytes. Run one creative unit for each existing narrative page; publish ordered content-addressed page references only after all pages validate. Preserve page boundaries, ordered beats, exact dialogue, captions/SFX, RTL, reveal anchors, and versioned evidence. | Original Request; v1-05 `StoryPlan` and v1-06 `ContinuityArtifactV1`; `docs/project-format.md` §Explicit Japanese reading order. | Tasks 1–3, 5: checked-in StoryPlan and continuity fixtures through real verifiers, mocked structured provider and real workflow. |
| B — Approved, mixed or textual context | Resolve only applicable approved style/design slots at the pinned visual revision. Store exact refs, dependency digests and beat snapshots. With no applicable approval for a slot, supply grounded character/location text for that slot; never promote disputed state. | Original Request; v1-06 continuity evidence contract; v1-07 projection-and-handoff. | Task 2: approved, mixed, no-approval and disputed fixtures plus early/late fact isolation. |
| C — Creative pacing or invalid reply | Group adjacent beats; echo source anchors in silent/reaction panels. Accept valid variation and axis resets. Reject unsupported references, contradictory eyelines and missing text regions, invalid reveal placements or broken text/beat coverage; gateway repair is bounded before any publication. | Original Request; v1-04 gateway; v1-05 source/reveal constraints. | Tasks 1, 3 and 5: paired positive/negative fixtures, fixed diagnostics, failed later page is not partially readable. |
| D — Targeted redirection | Use a completed parent direction ID, one valid page number and artist note. Recompute only that page against pinned seed and immutable constraints. Record lineage; inherit sibling bytes and leave the parent and creative head unchanged. An inherited page can be targeted in a subsequent redirect. | Original Request; `docs/architecture.md` §Workspace ownership and §Publication protocol; v1-07 exact revision selection. | Tasks 5–6: one cold target call, no siblings dispatched, immutable sibling digests/panel IDs, same-input replay, no provider for readback. |
| E — Invalid input, replay or ambiguous effect | Reject mismatched provenance, conflicting run IDs, unknown pages, over-budget input and corrupt artifacts; do not expose partial pages. Recover committed outputs on explicit continue; never resend ambiguous dispatch. | `.ai-factory/RULES.md` and v1-04 durable gateway. | Tasks 2, 3, 5–6: restart, corrupt data, missing ID, mismatch and retry cases. |
| F — Downstream handoff | Validated typed panel + pinned evidence → pure renderer-specific adapter output. Layout consumes semantic reservations later; no geometry, image generation, dispatch or editor writes here. | Original Request and `.ai-factory/ARCHITECTURE.md` §Dependency Rules. | Task 4: exact adapter output, deterministic fallback/approved refs, no text leakage or IO. |
| G — Compatibility | Existing offline/structured/continuity/concept recipes, `direction_stub` routes, revision bytes and read paths retain their behavior. Direction changes only opt-in workflow-effects storage. | `docs/workflow-runtime.md`, `docs/project-format.md`, `.ai-factory/RULES.md`. | Tasks 1 and 5–6: old codec and effects DB migration, existing routes and full offline suite. |
| H — Direction refinements | Preserve every covered beat snapshot; select one depicted segment for staging and renderer pins. Check axis across interruptions in visibility. Prove the actual CLI fits default and repair budgets. Verify receipt-backed reads, repeat commands and source-free resume. | Original Request; v1-04 gateway and v1-06/v1-07 evidence contracts; completed implementation reviewed in Phase 4. | Tasks 7–9: mixed-state pages, axis regressions, default CLI and receipt/registration failures. |

## Architecture and Decisions

- This is an opt-in `panel-direction` workflow recipe (`load → direction → END`), with a versioned, immutable chapter manifest and independently addressed `PageDirectionV1` artifacts. The creative `Panel` schema and the v1-07 `VisualProjectionV1(kind="panel_direction")` remain distinct.
- `StoryPlan` owns pagination and the source beat/text ledger. Direction owns shot and screen choices, panel pacing, and semantic space reservations. Exact beat/scene-endpoint continuity captures and approved design pins belong to the verified page context. Model output cannot update facts, approvals, text, layout or the original source.
- Launch reads exact owned Markdown/evidence paths and verifies them once. Canonical page seeds live in workflow-effects storage, allowing resume, read and redirection after the original files are gone. Keep only selector digests, state and artifact pointers in checkpoints.
- The gateway is the only paid LLM boundary. Initial generation is page-by-page, redirection is single-page, and deterministic adapter output is separate from both. No image generation, geometric optimization, re-pagination, or apply-to-storyboard workflow is in scope.

## External Dependencies

| ID | Plan artifact | Consumed contract |
|---|---|---|
| `v1-04` | [v1-04-llm-gateway-token-efficiency](../v1-04-llm-gateway-token-efficiency/index.md) | Structured gateway, budget, typed validation, cache and attempt ledger. |
| `v1-05` | [v1-05-script-narrative-planning](../v1-05-script-narrative-planning/index.md) | Digest-addressed StoryPlan, ordered beat/page and source text/reveal evidence. |
| `v1-06` | [v1-06-visual-continuity](../v1-06-visual-continuity/index.md) | Verified continuity publication and deterministic event reducer. |
| `v1-07` | [v1-07-concept-art-visual-development](../v1-07-concept-art-visual-development/index.md) | Approved Visual Bible slot/asset resolution and approval-only ancestry. |

All four plan ledgers mark their tasks complete. Their checked-in contracts, implementation and fixtures were inspected for planning; prerequisite tests were not rerun for this invocation.

## Phase Index

1. [v1-08-panel-direction-visual-language — Phase 1: Typed contract and evidence](phase-01-contract-and-context.md) — Tasks 1–2
2. [v1-08-panel-direction-visual-language — Phase 2: Creative decisions and renderer handoff](phase-02-generation-and-render-handoff.md) — Tasks 3–4
3. [v1-08-panel-direction-visual-language — Phase 3: Durable workflow and redirection](phase-03-workflow-and-redirection.md) — Tasks 5–6
4. [v1-08-panel-direction-visual-language — Phase 4: Grounding, budget and replay refinements](phase-04-refinement-and-regressions.md) — Tasks 7–9

## Cross-Phase Dependencies

- Task 2 depends on Task 1 for typed evidence and page contracts.
- Task 3 depends on Tasks 1–2 for authoritative page/beat/text/visual identity.
- Task 4 depends on Tasks 1 and 3 for the normalized page contract.
- Task 5 consumes Tasks 1–3 for canonical artifacts, validated inputs, and the page-unit spec. The completed ledger preserves the historical phase-order dependency on Task 4; the workflow does not consume the renderer adapter.
- Task 6 depends on Task 5 for registered seeds, receipt-backed reads, and page-unit execution.
- Task 7 follows completed Tasks 1–6 and refines the existing evidence, validator and adapter contracts.
- Task 8 depends on Task 7 for the final segment projection and reply shape.
- Task 9 depends on Task 7 for seed/page compatibility and on Task 8 for the final CLI regression matrix and docs checkpoint.

## Tasks

### Phase 1: Typed contract and evidence
- [x] Task 1: Define the typed plan contract ([details](phase-01-contract-and-context.md#task-1-define-the-typed-plan-contract))
- [x] Task 2: Bind narrative, continuity and visual evidence ([details](phase-01-contract-and-context.md#task-2-bind-narrative-continuity-and-visual-evidence)) (depends on 1)

### Phase 2: Creative decisions and renderer handoff
- [x] Task 3: Validate and materialize creative page decisions ([details](phase-02-generation-and-render-handoff.md#task-3-validate-and-materialize-creative-page-decisions)) (depends on 1, 2)
- [x] Task 4: Isolate deterministic renderer prompt assembly ([details](phase-02-generation-and-render-handoff.md#task-4-isolate-deterministic-renderer-prompt-assembly)) (depends on 1, 3)

### Phase 3: Durable workflow and redirection
- [x] Task 5: Add a durable page-unit workflow ([details](phase-03-workflow-and-redirection.md#task-5-add-a-durable-page-unit-workflow)) (depends on 1, 2, 3, 4)
- [x] Task 6: Expose page-scoped redirection and readback ([details](phase-03-workflow-and-redirection.md#task-6-expose-page-scoped-redirection-and-readback)) (depends on 5)

### Phase 4: Grounding, budget and replay refinements
- [x] Task 7: Ground staging in one depicted segment ([details](phase-04-refinement-and-regressions.md#task-7-ground-staging-in-one-depicted-segment)) (depends on 1, 2, 3, 4, 5, 6)
- [x] Task 8: Fit initial and redirected pages under the default generation policy ([details](phase-04-refinement-and-regressions.md#task-8-fit-initial-and-redirected-pages-under-the-default-generation-policy)) (depends on 7)
- [x] Task 9: Verify publication receipts and repeat-command identity ([details](phase-04-refinement-and-regressions.md#task-9-verify-publication-receipts-and-repeat-command-identity)) (depends on 7, 8)

## Commit Plan

Local checkpoints on `main` when commits are requested:

- **Commit 1** (after Tasks 1–3): `feat: define and validate typed panel direction`
- **Commit 2** (after Tasks 4–6 and the docs checkpoint): `feat: add durable panel direction and page redirection`
- **Commit 3** (after Tasks 7–9 and the docs checkpoint): `fix: ground panel staging and harden direction replay`

## Definition of Done

- `v1-08-panel-direction-visual-language` produces typed RTL panel plans from published fixtures using an offline mocked LLM, with multi-beat coverage, pacing, verbatim lettering, reserved semantic regions, and pinned continuity/Visual Bible evidence.
- `v1-08-panel-direction-visual-language` rejects unsupported characters, contradictory eyelines, and missing text regions without publishing invalid or partial output.
- `v1-08-panel-direction-visual-language` redirects a chosen page only, preserves sibling bytes and source constraints, and provides deterministic renderer handoff separately from creative generation.
- `v1-08-panel-direction-visual-language` grounds each panel's staging in one depicted segment, completes initial and redirect CLI flows under the default gateway policy, and exposes only verified receipt-backed publications.
- Verify old revisions/workflows, new restart/replay behavior, docs and offline tests on the existing `main`.

## Follow-up

When authorized to implement `v1-08-panel-direction-visual-language`, use `/aif-implement @.ai-factory/plans/v1-08-panel-direction-visual-language/index.md` on the existing `main`. Read each linked phase before working its tasks and track progress only here. Use this exact artifact for verification as well.
