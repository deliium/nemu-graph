<!-- aif:plan-mode:ultra -->
# Ultra Implementation Plan: v1-05-script-narrative-planning

Artifact ID: `v1-05-script-narrative-planning`

Milestone ID: `v1-05`

Mode: ultra

Branch: `main`

Created: 2026-11-30

Depends on: [v1-02 domain models and persistence](../v1-02-domain-models-project-persistence/index.md), [v1-03 LangGraph runtime](../v1-03-langgraph-workflow-runtime/index.md), [v1-04 structured LLM gateway](../v1-04-llm-gateway-token-efficiency/index.md).

## Original Request
v1-05-script-narrative-planning

MANDATORY PLAN ID AND GIT POLICY:
- Exact canonical plan slug/stem: v1-05-script-narrative-planning
- Required plan output: .ai-factory/plans/v1-05-script-narrative-planning.md
- Use this exact slug as the plan artifact name. It must begin with v1-05-; do not prepend feature-, fix-, a branch name, sequential digits, or any other prefix.
- Read and honor `.ai-factory/config.yaml`: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`. If those values do not match, report the blocker rather than creating a differently named artifact.
- Stay on the existing `main` branch for planning, code changes, verification and commits. Never create or switch to a feature branch or worktree; do not propose a PR/merge workflow. Do not use `--parallel`. Do not implicitly push.
- Preserve the exact slug in the plan heading, artifact ID, phase references, acceptance criteria and follow-up instructions.
- This invocation creates a PLAN only: no application code changes yet.

Plan Markdown chapter ingestion and scene/beat/page planning in NemuGraph. Preserve ID v1-05. Depends on v1-02, v1-03, v1-04.

Use deterministic Markdown parsing for explicit syntax and LLM assistance for ambiguous narrative segmentation, pacing and page allocation. Produce validated StoryPlan objects with scene IDs, narrative beats, source spans, event ordering, dialogue fidelity, character/location mentions, emotional emphasis, page-turn reveals and estimated page count.

Allow configurable page budgets, scene boundaries and planning at scene-sized batches. All source events must have traceable coverage; highlight dropped dialogue or unsupported assumptions. Store story plan as a versioned artifact independently of panel generation. Expose character, location, prop and stylistic requirements as input to later Visual Development (v1-07), without generating concept art here. LangGraph nodes must cache unchanged scene outputs.

Do not decide final geometry, generate images, or silently rewrite original dialogue. Acceptance: fixture script produces a multi-page story plan, no untraced omitted beats, error reports for ambiguous or invalid inputs, and offline tests with mocked LLM.

## Settings

- Testing: yes; mocked LLM and socket-disabled tests.
- Logging: verbose; fixed messages and bounded allowlisted metadata.
- Docs: yes; mandatory checkpoint through `/aif-docs`.
- `workflow.plan_id_format: slug`; `workflow.verify_mode: normal`; `git.enabled: true`; `git.base_branch: main`; `git.create_branches: false`; `git.skip_push_after_commit: true`.
- The layout update supersedes the historical output path in the Original Request. This `index.md` is the sole progress ledger; the three phase files sit alongside it.

## Roadmap Linkage

Milestone: "none"

Rationale: `.ai-factory/ROADMAP.md` labels v1-05 “Visual Generation” and v1-07 “Read-Only Local API,” and labels the narrower v1-04 baseline “Script Ingestion and Narrative Planning.” The Original Request explicitly supplies this plan's v1-05 scope and v1-07 visual-development handoff. Keep those identifiers in this plan; no existing roadmap checkbox represents this scope.

## Requirements Reconciliation

Authority: The Original Request sets feature scope, IDs and Git policy. `.ai-factory/RULES.md` and `.ai-factory/ARCHITECTURE.md` set architecture and persistence boundaries; `docs/workflow-runtime.md` and `docs/project-format.md` describe existing contracts and compatibility. The roadmap is scope context; the identifier mismatch above does not change the requested behavior. The v1-04 gateway and its typed outputs are prerequisites, not the new artifact contract. Reuse its bounded dispatch and recovery semantics. Keep raw source documents, prompts and provider responses out of durable runtime metadata; a typed StoryPlan carries exact explicit dialogue as a first-class artifact field plus source anchors and digests for the rest.

| Case | Accepted input and transition | Source and verification |
| --- | --- | --- |
| A | Owned valid `.md`, `explicit` boundaries: deterministic ranges and scene calls only; one versioned plan, no segmentation dispatch or visual work. | Original Request; runtime § Structured generation. Verify explicit fixture route and call counts. |
| B | `hybrid` with mixed headed and unheaded content: headings and overrides start hard scenes; only the unmarked prefix (or entire unmarked chapter) with multiple events can dispatch segmentation. | Original Request. Verify mocked segmentation cannot cross hard cuts and reports unresolved ambiguity. |
| C | Same source with page cap 1, default, or larger cap: reallocate ordered beats; cap is pinned per run but excluded from unit cache. | Original Request. Verify deterministic allocation, reveal placement and unchanged gateway call count across budgets. |
| D | Edit, insert or reorder a scene: new run and source identity; unchanged exact local inputs hit cache, changed facts/input miss, rebased IDs still cover all events in current order. | Original Request; runtime § Cache, receipts, and restart. Verify edited and duplicate-scene routes with real SQLite. |
| E | Invalid complete model reply: only bounded repair can retry, with no raw request/reply persisted. Blocking ambiguity, missing/rewritten dialogue or coverage gaps produce safe findings and no plan on exhaustion. Unsupported optional assumptions are omitted and flagged with anchors that survive cache reuse. | Original Request; rules on sanitized failures; runtime § Failure, repair, and accounting. Verify repair, exhaustion, cached advisories and CLI diagnostics. |
| F | Missing/wrong owned path, unsafe Markdown, conflicting boundary line, invalid budget or an oversized unit: fail with safe diagnostics, without dispatching the invalid unit or publishing a partial plan. | Original Request; runtime §§ CLI, Stages, context, and budgets. Verify invalid UTF-8, CRLF, path ownership, explicit syntax and unit-size cases. |
| G | Registration-only may bootstrap with matching inputs; pending planning requires pinned source when needed. Recover committed units; stop on uncertainty or missing checkpoint with durable progress. Replay committed publication without script/provider, and validate the artifact on completed checkpoint reads. | Rules; runtime §§ Restart and recovery policy, Cache, receipts, and restart. Verify process-loss points, missing or changed source, and corrupted completed publication. |
| H | Offline or prior structured workflows, plus independent reads of valid/new, missing or corrupt StoryPlans: preserve old routes, state and CLI formats. Read-only plan lookup needs no provider or saver; creative revision and artist data stay unchanged. | Runtime § Version matrix; project format §§ Version axes, Publication and reads. Verify v1–v4 effects-store read/upgrade, the legacy `.txt` route, and new Markdown against `tests/fixtures/example-project-v2/`. |

## Architecture and Decisions

- The Markdown scanner defines source event identity and authoritative dialogue; provider replies supply only bounded local decisions. The validator checks scene and beat partitions, then a deterministic allocator creates pages from scene pacing suggestions and the run's cap. Pages contain beat references, with no panel geometry.
- Opt-in `story-plan` mode pins an owned Markdown source and options. Reuse the existing graph stage set and official SQLite checkpointer; stop after `narrative_plan`. Keep absolute offsets and user content out of checkpoint state. `transport/` is the composition root, `services/` owns ports, and `repositories/` owns storage and owned paths.
- Keep cross-run cache identity local to the actual scene inputs; keep dispatch effect identity pinned and run-specific. The existing v1-04 gateway owns repair limits, throttling, cancellation, accounting and replay.
- Publish canonical StoryPlan v1 in a separate effects-store table keyed by its content digest, with a transactional run association. Its schema is independent of the storyboard, project revision, runtime DB, and panel generation. Expose source-anchored visual requirements to later consumers without invoking visual development.

## Phase Index

1. [Phase 1: Lossless source and StoryPlan contract](phase-01-source-and-contract.md) — Tasks 1–2
2. [Phase 2: Scene decisions, allocation and durable reuse](phase-02-scene-generation.md) — Tasks 3–4
3. [Phase 3: Planning workflow and independent artifact publication](phase-03-runtime-and-publication.md) — Tasks 5–6

## Cross-Phase Dependencies

- Task 2 depends on Task 1's source ledger invariants; shared types can be introduced in Task 1 and extended in Task 2.
- Task 3 depends on Tasks 1–2 for strict local inputs, source anchors and plan validation.
- Task 4 depends on Task 3's unit schemas and scene-local input identity.
- Task 5 depends on Tasks 1–4 to integrate providers, repository ports and artifact publication. Task 4 creates the complete v5 schema, including the tables specified in Task 5; Task 5 uses those tables without a second v5 migration.
- Task 6 depends on Task 5's integrated recipe, read service and diagnostics.

## Tasks

### Phase 1: Lossless source and StoryPlan contract

- [x] Task 1: Parse Markdown into a lossless event ledger ([details](phase-01-source-and-contract.md#task-1-parse-markdown-into-a-lossless-event-ledger))
- [x] Task 2: Define the versioned StoryPlan and invariants ([details](phase-01-source-and-contract.md#task-2-define-the-versioned-storyplan-and-invariants)) (depends on 1)

### Phase 2: Scene decisions, allocation and durable reuse

- [x] Task 3: Validate scene-sized decisions and allocate pages ([details](phase-02-scene-generation.md#task-3-validate-scene-sized-decisions-and-allocate-pages)) (depends on 1, 2)
- [x] Task 4: Persist generation units and reuse unchanged scenes ([details](phase-02-scene-generation.md#task-4-persist-generation-units-and-reuse-unchanged-scenes)) (depends on 3)

### Phase 3: Planning workflow and independent artifact publication

- [x] Task 5: Wire a planning-only recipe and publish immutable artifacts ([details](phase-03-runtime-and-publication.md#task-5-wire-a-planning-only-recipe-and-publish-immutable-artifacts)) (depends on 1, 2, 3, 4)
- [x] Task 6: Expose CLI inputs and verify the fixture workflow ([details](phase-03-runtime-and-publication.md#task-6-expose-cli-inputs-and-verify-the-fixture-workflow)) (depends on 5)

## Commit Plan

- **Commit 1** (after Tasks 1–3): `feat(planning): add source-anchored story plans and scene decisions`
- **Commit 2** (after Tasks 4–6): `feat(workflow): cache scenes and publish story plans independently`
- Keep future commits local on the existing `main`.

## Definition of Done

- `v1-05-script-narrative-planning` yields a validated multi-page StoryPlan from a Markdown fixture and the published v2 catalog through the normal workflow, with mocked LLM calls and sockets disabled.
- All source events resolve to exactly one ordered beat, explicit dialogue matches original byte slices, and unsupported assumptions and unplaced reveals are visible. Ambiguous or invalid input has a source-anchored report where anchors exist.
- A configurable page cap and boundary policy work end to end; editing an unrelated scene does not dispatch unchanged scene outputs. Restart does not resend uncertain units.
- A versioned StoryPlan remains independently readable with character, location, prop and style requirements. The graph produces no final geometry, images or concept assets and does not alter the creative head.
- Legacy CLI contracts, runs and published revisions pass regression checks; docs describe the new recipe, artifact and operational behavior.

## Follow-up

When authorized to implement, use `/aif-implement @.ai-factory/plans/v1-05-script-narrative-planning/index.md` on `main` and explicitly select that same entrypoint for verification. Update only the `index.md` task checkboxes as tasks meet acceptance.
