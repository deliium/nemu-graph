<!-- aif:plan-mode:ultra -->
# Ultra Implementation Plan: v1-12-review-incremental-revision

Mode: ultra  
Artifact ID: `v1-12-review-incremental-revision`  
Milestone ID: `v1-12`  
Branch: `main`  
Created: 2026-12-02

## Original Request
v1-12-review-incremental-revision


MANDATORY PLAN ID AND GIT POLICY:
- Exact canonical plan slug/stem: v1-12-review-incremental-revision
- Required plan output: .ai-factory/plans/v1-12-review-incremental-revision/index.md
- Use this exact slug as the plan artifact name. It must begin with v1-12-; do not prepend feature-, fix-, a branch name, sequential digits, or any other prefix.
- Read and honor `.ai-factory/config.yaml`: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`. If those values do not match, report the blocker rather than creating a differently named artifact.
- Stay on the existing `main` branch for planning, code changes, verification and commits. Never create or switch to a feature branch or worktree; do not propose a PR/merge workflow. Do not use `--parallel`. Do not implicitly push.
- Preserve the exact slug in the plan heading, artifact ID, phase references, acceptance criteria and follow-up instructions.
- This invocation creates a PLAN only: no application code changes yet.

Plan human-in-the-loop review and incremental revisions in NemuGraph. Preserve ID v1-12. Depends on v1-03 and v1-06 through v1-11, including concept approval in v1-07.

Support approve/reject/revise at concept/visual-bible entry and panel/page/scene levels with explicit LangGraph interrupts, persisted thread IDs and CLI resume. Introduce a dependency graph covering narrative, approved concept design, continuity, direction, geometry, generation assets, composition and export. Invalidate only affected downstream artifacts; use revision IDs and cache keys to prevent stale writes.

Separate edit kinds: dialogue placement (no LLM/render), layout (no image generation unless crop invalidates), panel prompt/image regeneration, story beat change (invalidate affected scene and dependents), and artist paint edits (never overwritten by machine output). Keep manual drafts as the authoritative overlay; offer preview/accept for AI replacements.

Record review decisions, versions, requester intent, failure/retry budgets and stage-level token savings. Acceptance: targeted changes only recompute necessary nodes, restart/resume works, approved work and `.kra`/artist layers are not overwritten, and offline tests verify dependency invalidation.

## Settings

- Testing: yes; fixture providers/backends, real persistence and verified artifacts, blocked network sockets.
- Logging: verbose, with fixed events and existing safe-field allowlist.
- Docs: yes; mandatory `/aif-docs` implementation checkpoint.
- Verification: normal, with all definition-of-done gates below.
- Git: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`, `git.skip_push_after_commit: true`. Stay on the existing `main`, stop on branch or mandatory config drift, and use only authorized local commits.

## Roadmap Linkage

Milestone: "none"  
Rationale: `.ai-factory/ROADMAP.md` lists review under `v1-09 Multi-Chapter Orchestration and Review` and assigns different IDs to several predecessor topics. The request and named bundles fix the exact `v1-12` identity and chapter-level scope; there is no matching roadmap entry to link or mark complete.

## Requirements Reconciliation

Authority: the Original Request fixes identity, scope and acceptance. The verified predecessor plans and project docs govern existing contracts, and `.ai-factory/RULES.md` governs dependency, persistence and CLI boundaries. Its `transport.workflow_runtime` facade rule is narrower than `.ai-factory/ARCHITECTURE.md` and `tests/test_boundaries.py`; new CLI wiring follows the narrower rule. The explicit v1-10 renderer remains outside LangGraph. v1-07 owns canonical concept approval; v1-12 reuses it and owns downstream derived review, without equating a render or export receipt with approval.

| Case | Accepted inputs, persisted result and side effects | Source | Verification |
|---|---|---|---|
| R1 — Approve panel/page/scene | Exact human interrupt, matching head/accepted parent/artist save, candidate ID and digest; journal decision and CAS accepted derived pointer. Prior versions and artist artifacts remain immutable. | Original Request; `docs/project-format.md` — Editor map and artist ownership | Tasks 3, 4, 7, 9: subprocess resume and compare manifests, author refs and working files. |
| R2 — Reject or revise panel/page/scene | Reject closes the run without updating the accepted pointer. Revise needs one scoped typed edit, produces an immutable new candidate and a new interrupt; rounds 0–2, no automatic acceptance. | Original Request; `docs/workflow-runtime.md` — failure and retry model; v1-07 bounded concept review as precedent | Tasks 1, 4, 9: distinct interrupts, stale prior decision rejected, replay safe and exact scope respected. |
| R3 — Stale, duplicate or wrong interrupt | Reject wrong thread/candidate/head/parent/save or different digest under same decision ID before effects or acceptance. An identical committed replay returns the recorded outcome. Unanswered human gates cannot be continued. | Rules, Original Request; `docs/krita-contract.md` — v1-07 decision/replay | Tasks 3, 4, 9: crash and competing creative/derived writers. |
| R4 — Concept/Visual Bible entry | Native v1-07 decide on exact review/candidate/entry. Approve publishes a new approved entry where applicable; reject/revise leaves active entry intact. Verified changed/previously absent slots stale only actual consumers; later incremental preview still requires explicit approval. | Original Request; v1-07 plan; `docs/krita-contract.md` — Future concept-board exchange | Tasks 4, 5, 9: existing costume/slot fixtures, watched absence vs unrelated slot, native restart and follow-on targeted reuse. |
| R5 — First vs later candidate | First candidate pins the selected published baseline or accepted manifest. Every revise applies to the immediately reviewed candidate and preserves earlier edits; only approve advances the accepted chapter pointer. | Original Request; v1-03 durability and v1-11 immutable export contracts | Tasks 1, 3, 7, 9: seed a v1-11 export, make two edits across a restart, accept both together. |
| E1 — Dialogue placement, panel/page | Move exact existing reservation, preserve source text and panel bounds. Reflow affected lettering, recompose and re-export affected page only; zero LLM and render. | Original Request; `docs/structural-nemu.md` — geometry/text contracts | Tasks 2, 6, 9: reservation shift on real Japanese dialogue with unchanged siblings and zero provider calls. |
| E2 — Layout, page | Validate the selected template against layout invariants and verify any crop. Update geometry, affected lettering and page outputs; reuse media when it satisfies the new crop, otherwise require explicit selected panel generation. No LLM for a layout edit. | Original Request; v1-09 geometry, v1-10 draft binding | Tasks 2, 6, 9: translation/compatible fit vs incompatible crop. |
| E3 — Prompt/image regeneration, panel | Apply exact typed overrides/seed. Reuse exact compatible content or request one panel render; recompose and export affected page; no paid direction rerun for a prompt override. Keep previous selection until explicit approval. | Original Request; `docs/comfyui-rendering.md` — explicit render and publication | Tasks 2, 6, 7, 9: one panel requirement, no sibling work, old image remains selected after reject. |
| E4 — Story beat, scene | Verify authored beat change and existing event coverage; evaluate only changed scene/consumers, with forward continuity to convergence, page direction when local decisions change and per-panel downstream projection checks. | Original Request; `docs/workflow-runtime.md` — narrative, continuity and direction | Tasks 2, 5, 9: changed emphasis/partition, carried fact, unchanged projection and affected pages. |
| E5 — Artist paint, panel/page | Verify explicit artist PNG snapshot/save/tag, stage immutable author overlay and necessary page outputs; never generate over paint, replace a protected tag or open/write `.kra`. Later AI candidates inherit manual overlays. | Original Request; `docs/page-export.md` — author overlays; `docs/project-format.md` — editor ownership | Tasks 2, 7, 9: PNG source removal, changed save, overlapping paint and sentinel `.kra` preservation. |
| C1 — Reuse and stale writes | Verify consumed projections and output digests, preserve producing provenance; do not treat an old approved manifest as current when a referenced input changes. Only an exact ready candidate may become accepted. | Original Request; Rules; v1-03 effect receipts and v1-11 manifest-last publication | Tasks 2, 3, 5, 7: immutable verified reuse vs stale or corrupted member. |
| C2 — Failure/retry | One persisted finite run budget, typed retry of known-safe failures only; unknown deliveries reconcile with existing identity, never resend from the graph. | Original Request; `docs/workflow-runtime.md`, `docs/comfyui-rendering.md` | Tasks 6, 8, 9: retry exhaustion, restart, stale result and uncertain submission. |
| C3 — Usage/savings | Audit stage calls, known and unknown observed usage, verified avoided units and separately labeled estimated input-token savings. | Original Request; `docs/workflow-runtime.md` — usage and replay | Tasks 8, 9: reconcile durable attempts and zero calls with fixture counters. |

Representative acceptance: use `tests/fixtures/chapter-story-plan-sfx.md` and `tests/fixtures/example-project-v2/`, publish through the existing fixture workflow and real verifiers, and reuse the v1-07 costume/decision assets from `tests/fixtures/visual_bible/v1/`. Compare parsed coverage, stage call sets, verified preview artifacts and exact retained refs, not just final status.

## Architecture and Decisions

- Use an opt-in chapter review graph with the official SQLite saver, explicit human interrupts and separately typed external-generation waiting. A dependency DAG describes exact inputs and dirty/reused nodes. LangGraph executes the transitions; explicit renderer CLI work stays outside it.
- Keep three distinct identities: run/round execution receipt, verified stage-content key for reuse, and immutable candidate/accepted revision provenance. Candidate selection compares expected creative head and accepted incremental parent in the creative project's SQLite transaction. Existing creative revision formats and heads remain authoritative for v1-07 and editor metadata.
- Keep manual drafts authoritative as a separate ordered author overlay. Selecting a machine result only changes the generated selection under protected author layers; the Core never modifies `.kra` files or working bindings. Historical approved revisions and reusable unaffected outputs remain addressable.
- First activation is explicit and requires a verified baseline. A single generic review targets a panel, page or scene, and can propagate only to verified dependents. No change to legacy graph checkpoints, existing CLI contracts, baseline docs during planning, or future API/editor ownership.

## External Dependencies

| ID | Exact predecessor plan | Consumed contract |
|---|---|---|
| `v1-03` | [LangGraph Workflow Runtime](../v1-03-langgraph-workflow-runtime/index.md) | Project gate, durable threads, bounded checkpoints and effects. |
| `v1-06` | [Visual Continuity](../v1-06-visual-continuity/index.md) | Narrative-pinned continuity evidence and scene/panel captures. |
| `v1-07` | [Concept Art and Visual Development](../v1-07-concept-art-visual-development/index.md) | Native concept decisions, exact approval versions and watched slots. |
| `v1-08` | [Panel Direction and Visual Language](../v1-08-panel-direction-visual-language/index.md) | Page-scoped direction decisions, verified references and panel identity. |
| `v1-09` | [Structural Nemu Layout](../v1-09-structural-nemu-layout/index.md) | Validated page geometry, source text reserves, RTL and stable page IDs. |
| `v1-10` | [ComfyUI Render Backend](../v1-10-comfyui-render-backend/index.md) | Explicit render coordination, dispatch journal, verified media and reconciliation. |
| `v1-11` | [Layered Page Composition and Export](../v1-11-layered-page-composition-export/index.md) | Immutable layered previews, author overlays and verified per-page exports. |

## Phase Index

1. [v1-12-review-incremental-revision — Phase 1: Review contracts and dependency invalidation](phase-01-contracts-and-invalidation.md) — Tasks 1–2
2. [v1-12-review-incremental-revision — Phase 2: Durable review state and LangGraph resume](phase-02-storage-and-resume.md) — Tasks 3–4
3. [v1-12-review-incremental-revision — Phase 3: Targeted materialization and immutable previews](phase-03-targeted-materialization.md) — Tasks 5–7
4. [v1-12-review-incremental-revision — Phase 4: CLI, retry accounting and offline acceptance](phase-04-cli-and-verification.md) — Tasks 8–9

## Cross-Phase Dependencies

- Task 3 depends on Tasks 1 and 2 for versioned records and cache identities.
- Task 5 depends on Tasks 2, 3 and 4 for scoped dependencies, generation registration/retry reservation and graph routing.
- Task 7 depends on Tasks 3, 5 and 6 for guarded immutable publication and scoped inputs.
- Task 8 depends on Tasks 3, 4, 5, 6 and 7 for atomic retry reservation and decision, provider, render and preview receipts.
- Task 9 depends on Tasks 7 and 8 for complete acceptance and durable audit/usage.

## Tasks

### Phase 1: Review contracts and dependency invalidation

- [x] Task 1: Define review and edit contracts ([details](phase-01-contracts-and-invalidation.md#task-1-define-review-and-edit-contracts))
- [x] Task 2: Build scoped invalidation and content keys ([details](phase-01-contracts-and-invalidation.md#task-2-build-scoped-invalidation-and-content-keys)) (depends on 1)

### Phase 2: Durable review state and LangGraph resume

- [x] Task 3: Persist review records and guard acceptance ([details](phase-02-storage-and-resume.md#task-3-persist-review-records-and-guard-acceptance)) (depends on 1, 2)
- [x] Task 4: Implement resumable review threads ([details](phase-02-storage-and-resume.md#task-4-implement-resumable-review-threads)) (depends on 3)

### Phase 3: Targeted materialization and immutable previews

- [x] Task 5: Materialize scoped narrative and direction ([details](phase-03-targeted-materialization.md#task-5-materialize-scoped-narrative-and-direction)) (depends on 2, 3, 4)
- [x] Task 6: Isolate lettering layout and render effects ([details](phase-03-targeted-materialization.md#task-6-isolate-lettering-layout-and-render-effects)) (depends on 5)
- [x] Task 7: Protect artist overlays through preview and acceptance ([details](phase-03-targeted-materialization.md#task-7-protect-artist-overlays-through-preview-and-acceptance)) (depends on 3, 5, 6)

### Phase 4: CLI, retry accounting and offline acceptance

- [x] Task 8: Persist retry and token accounting ([details](phase-04-cli-and-verification.md#task-8-persist-retry-and-token-accounting)) (depends on 3, 4, 5, 6, 7)
- [x] Task 9: Expose review CLI and verify offline ([details](phase-04-cli-and-verification.md#task-9-expose-review-cli-and-verify-offline)) (depends on 7, 8)

## Commit Plan

- **Commit 1** (after Tasks 1–3): `feat(review): define scoped dependencies and durable review records`
- **Commit 2** (after Tasks 4–6): `feat(workflow): resume reviews and materialize targeted revisions`
- **Commit 3** (after Tasks 7–9): `feat(review): expose protected preview acceptance and usage in the CLI`

Commit checkpoints are for authorized local commits on the existing `main`.

## Definition of Done

- `v1-12-review-incremental-revision` supports explicit, version-bound approve/reject/revise at native concept/Visual Bible entry and generic panel/page/scene review; separate CLI processes resume the persisted threads without duplicate decisions or external effects.
- `v1-12-review-incremental-revision` recomputes only the necessary scoped nodes. Offline tests prove exact execution and retained sibling ref sets for each edit kind, zero LLM/render for dialogue placement, and no image regeneration for compatible layout crop changes.
- `v1-12-review-incremental-revision` guards accepted selection against stale versions, duplicate commands and competing writers. Preview and reject leave accepted output unchanged; accepting a machine result retains authoritative manual overlays, prior approved bytes, `.kra` and protected working bindings.
- `v1-12-review-incremental-revision` durably records requester intent, decisions, versioned inputs/outcomes and retries, and distinguishes measured usage from estimated token savings by stage. The offline suite, Ruff, mypy and documentation checkpoint pass.

## Follow-up

When implementation is requested, use `/aif-implement @.ai-factory/plans/v1-12-review-incremental-revision/index.md` on the existing `main`. Read the linked `v1-12-review-incremental-revision` phases in order; update progress only in this index and verify against its definition of done.
