<!-- aif:plan-mode:ultra -->
# Ultra Implementation Plan: v1-07-concept-art-visual-development

Artifact ID: `v1-07-concept-art-visual-development`

Milestone ID: `v1-07`

Mode: ultra

Branch: `main`

Created: 2026-11-30

**Goal:** turn worldbuilding and published StoryPlans into compact concept briefs and versioned, human-approved Visual Bible references. Concept review is opt-in and independent of Structural Nemu. This file is the sole progress ledger.

## Original Request

v1-07-concept-art-visual-development


MANDATORY PLAN ID AND GIT POLICY:
- Exact canonical plan slug/stem: v1-07-concept-art-visual-development
- Required plan output: .ai-factory/plans/v1-07-concept-art-visual-development/index.md
- Use this exact slug as the plan artifact name. It must begin with v1-07-; do not prepend feature-, fix-, a branch name, sequential digits, or any other prefix.
- Read and honor `.ai-factory/config.yaml`: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`. If those values do not match, report the blocker rather than creating a differently named artifact.
- Stay on the existing `main` branch for planning, code changes, verification and commits. Never create or switch to a feature branch or worktree; do not propose a PR/merge workflow. Do not use `--parallel`. Do not implicitly push.
- Preserve the exact slug in the plan heading, artifact ID, phase references, acceptance criteria and follow-up instructions.
- This invocation creates a PLAN only: no application code changes yet.

Create an implementation-ready ULTRA plan for NemuGraph's Visual Development and Concept Art preproduction subsystem. Preserve ID v1-07. Depends on v1-02, v1-03, v1-04, v1-05 and v1-06. The renderer adapter (v1-10) and native Krita integration (v1-13) are future dependencies: design their contracts now but do not implement them prematurely.

Goal: translate story/world/character descriptions into a versioned, human-approved Visual Bible that guides visual consistency without blocking the Structural Nemu workflow.

Plan requirements:
1. Define ConceptBrief, ConceptAsset, DesignCandidate, DesignVariant, VisualBibleEntry, StyleGuide, ApprovalDecision and ConceptDependency domain contracts. Reuse and extend v1-02 schemas rather than inventing a second source of truth.
2. Cover four design tracks: character turnarounds/expression sheets/costumes; location and environment sheets; props and important objects; manga ink/contrast/screentone/mood style guidance.
3. Generate compact structured concept briefs from worldbuilding and StoryPlan artifacts via the existing token-efficient LLM gateway, preserving source references, explicit facts, uncertainty and artist-authored constraints.
4. Model alternative concepts and statuses such as draft, candidate, approved, superseded. Only explicit human approval may replace the canonical Visual Bible reference.
5. Store images, input references, provenance, generation settings, stable IDs, versions, hashes and relative workspace paths outside LangGraph checkpoint state.
6. Add LangGraph concept-planning and review/approval nodes using persisted interrupts and bounded revision attempts. Provide CLI/fixture review where Krita is not yet available.
7. Define renderer-neutral concept generation requests and reference packages. Use mock assets and a dummy RenderBackend in this plan; actual ComfyUI concept generation is implemented by v1-10.
8. Define a future Krita concept-board editing and approval contract for v1-13, while guaranteeing that manual art remains artist-owned and is not silently overwritten.
9. Link approved designs to continuity snapshots, character variants, scenes and rendered panels. Track visual dependency invalidation on design updates without unnecessarily rerunning narrative planning.
10. Ensure Structural Nemu remains usable when no concepts have been generated or approved.
11. Provide versioned visual_bible/ sample assets, schema/repository migrations as needed, offline mock tests, approval/resume tests, and deterministic cache behavior.

Boundaries: do not train LoRA, require image recognition, build a custom editor, add autonomous agent swarms, or promise that a single reference guarantees character identity. Avoid using the concept generator before the later RenderBackend is implemented.

Acceptance: sample concepts can be described, versioned, compared and approved; an approved Visual Bible entry is referenced in downstream continuity/panel direction; updating one design marks only dependent visual artifacts stale; and structural-only tests pass without a GPU, Krita or ComfyUI. Specify exact phase contracts, data migrations, error handling, testing and verification.

## Settings

- Testing: yes; normal CLI and service acceptance with real SQLite and socket-disabled fixtures.
- Logging: verbose; fixed event names, allowlisted metadata and safe error codes.
- Docs: yes; mandatory `/aif-docs` checkpoint at implementation.
- `workflow.plan_id_format: slug`, `workflow.verify_mode: normal`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`, `git.skip_push_after_commit: true`.

## Roadmap Linkage

Milestone: "none"

Rationale: `.ai-factory/ROADMAP.md` still assigns v1-04 through v1-07 to a different sequence and names v1-07 “Read-Only Local API.” The exact IDs here follow the Original Request and the existing named prerequisite bundles; linking this plan to that roadmap checkbox would misreport completion. The roadmap remains unchanged.

## Requirements Reconciliation

Authority: the Original Request sets scope, milestone IDs and Git constraints. `.ai-factory/RULES.md` and `.ai-factory/ARCHITECTURE.md` govern code boundaries, with the architecture explicitly allowing the existing Pydantic domain schemas. `docs/project-format.md` and `docs/workflow-runtime.md` govern existing bytes, ownership and runtime contracts; `docs/krita-contract.md` keeps HTTP API v1 read-only. The current baseline still has `_direction` and `_render` stubs; the fixture path exercises downstream concepts without scheduling production dispatch. The v1-06 plan calls for optional approved references: the visual overlay preserves that behavior and historical digests while allowing explicit refreshed references after approval.

| Case | Accepted input, persisted state and outcome | Source and verification |
| --- | --- | --- |
| A | Existing structural mode, empty/legacy project, or no relevant approval: existing graph runs with no concept dependency. An explicit visual projection can use text only. | Request §§9–10; legacy recipes in runtime docs. Tasks 7–8, 10: run existing and v1/v2 structural fixtures. |
| B | Explicit concept run with exact published StoryPlan, target subject/track and authored evidence. The planner preserves explicit facts and uncertainty separately; artist mode binds snapshots to artist-authored keys regardless of provider order. Only fixture mode runs its dummy backend. | Request §§1–5, 7; v1-02 sidecars and v1-04 cache. Tasks 1–5 and 10: all tracks and the four planner/media pairs, failed keys, changed cache inputs, partial media and bounds. |
| C | Complete review with both review/interrupt IDs, exact candidate and explicit action: approve publishes a single child and new active entry; reject leaves canon unchanged; revise advances until cap. Draft, stale, capped revise or unregistered next artist round fails without consuming the review. | Request §§4, 6, 8; reviewer and CAS conventions. Tasks 2, 6–7, 9: binary preview, reapproval/reject/revise/cap and concurrency tests. |
| D | Replay verifies stored seed/round inputs and decision; identical commands acknowledge only their own interrupt or return their original result. Consumed review with a new decision conflicts. Absent checkpoint with post-registration progress fails status/resume while committed packages remain readable. | Request §§4–6, 11; v1-03 restart and idempotency. Tasks 5–7: source-free replay across gateway, package, intent, publication and checkpoint boundaries. |
| E | Artist import or future concept board update: immutable snapshots and explicit human command only; `.kra` remains artist-owned; read-only API v1 does not acquire write routes. | Request §8; `docs/krita-contract.md` §§ API v1 surface, Editor mapping sidecar. Tasks 4, 6, 9: unchanged source and ownership tests, exchange fixture. |
| F | Scope confirmed subjects against an exact base or an attested approval-only descendant. Use current applicable variant/asset IDs; no guessed identity, fallback across a dispute, or blending with historical pins. Render metadata is separately opt-in. | Request §§7, 9–10; v1-06 Task 3. Tasks 1, 6, 8 and 10: scoped prop/costume/style, missing ancestry proof, and replacement pin isolation. |
| G | New approval in a selected slot, unrelated slot or previously absent slot: compare exact fingerprints at chosen revision, report only relevant stale results; narrative and base continuity remain unchanged. | Request §§9–11; v1-05 and v1-06 publication contracts. Tasks 8, 10: disjoint and shared panel/scene cases, immutable history, deterministic offline render cache. |

## Architecture and Decisions

- **Prerequisites:** [v1-02 domain models and project persistence](../v1-02-domain-models-project-persistence/index.md), [v1-03 LangGraph runtime](../v1-03-langgraph-workflow-runtime/index.md), [v1-04 token-efficient LLM gateway](../v1-04-llm-gateway-token-efficiency/index.md), [v1-05 script/narrative planning](../v1-05-script-narrative-planning/index.md) and [v1-06 visual continuity](../v1-06-visual-continuity/index.md). Their integration points already exist in the checkout. Before implementation, run their persistence, gateway, story-plan and continuity suites against the current `main` dev environment; preserve existing unrelated local edits.
- **Canonical catalog:** `AssetManifest.visual_bible` remains the authority. Keep review packages immutable in effects storage, media in Core-owned immutable storage, and decisions append-only. Only an explicit human decision can promote or replace a v1-07 managed design. A superseded version remains readable.
- **Migration:** effects schema 6→7, concept registry request v5, concept/visual projection payloads v1; no creative DB migration, checkpoint format rewrite or historical re-encoding. Maintain absent-new-field encoding compatibility. Old applications need not read newly enhanced sidecars.
- **Control flow:** one opt-in LangGraph recipe, one persisted review interrupt per round, at most two explicit revisions after initial generation. Register normalized input snapshots and verify the persisted projection before recovering a paid result. Distinguish provider retries from human revisions, content cache from effect identity, and creative CAS publication from effects acknowledgment. Preserve the effects database with creative revisions to retain cross-revision approval attestation.
- **Consumers:** scene and panel overlays read published v1-06 continuity for structural facts and resolve approved designs once from the explicitly pinned catalog. Legacy pin readers retain their historical behavior. A projected artifact carries scoped dependencies; stale status is derived, and refresh re-projects scoped visual outputs.
- **Future-only integrations:** v1-10 receives renderer-neutral request/reference/dependency contracts with exact hashes; v1-13 receives explicit board exchange and ownership/approval contracts. No production concept generator, native plugin/editor, autonomous agent loop, image recognition, LoRA training, or identity guarantee.

## Phase Index

1. [v1-07-concept-art-visual-development Phase 1: Versioned Visual Bible](phase-01-domain.md) — Tasks 1–2
2. [v1-07-concept-art-visual-development Phase 2: Planning and media](phase-02-planning-and-media.md) — Tasks 3–4
3. [v1-07-concept-art-visual-development Phase 3: Workflow and approval](phase-03-workflow-and-approval.md) — Tasks 5–7
4. [v1-07-concept-art-visual-development Phase 4: Projection and handoff](phase-04-projection-and-handoff.md) — Tasks 8–10

## Cross-Phase Dependencies

- Task 2 depends on Task 1 for exact catalog types.
- Task 3 depends on Tasks 1–2 for versioned source/brief contracts and typed workflow selectors; it exercises the gateway through a fake store until Task 5.
- Task 4 depends on Tasks 1–3 for candidate/brief output and media linkage.
- Task 5 depends on Tasks 2–4 for canonical package/binding encodings; its migration specifies and installs the projection tables that Task 8 uses.
- Task 6 depends on Tasks 1, 4 and 5 for immutable media, decision intent and canonical CAS.
- Task 7 depends on Tasks 3–6 for producers, durable storage, recovery and approval.
- Task 8 depends on Tasks 1–2 and 4–7 for resolved approvals, persisted provenance, verified descendant reads and the CLI composition.
- Task 9 depends on Tasks 2 and 6–7 for the exact review command and ownership behavior.
- Task 10 depends on Tasks 7–9 for normal entrypoints, projection and integration contracts.

## Tasks

### Phase 1: Versioned Visual Bible

- [x] Task 1: Extend canonical catalog records ([details](phase-01-domain.md#task-1-extend-canonical-catalog-records))
- [x] Task 2: Define review packages and dependency identities ([details](phase-01-domain.md#task-2-define-review-packages-and-dependency-identities)) (depends on 1)

### Phase 2: Planning and media

- [x] Task 3: Project sourced briefs through the gateway ([details](phase-02-planning-and-media.md#task-3-project-sourced-briefs-through-the-gateway)) (depends on 1, 2)
- [x] Task 4: Stage artist and fixture alternatives ([details](phase-02-planning-and-media.md#task-4-stage-artist-and-fixture-alternatives)) (depends on 1, 2, 3)

### Phase 3: Workflow and approval

- [x] Task 5: Add immutable workflow storage and migration ([details](phase-03-workflow-and-approval.md#task-5-add-immutable-workflow-storage-and-migration)) (depends on 2, 3, 4)
- [x] Task 6: Publish a human decision with compare-and-swap ([details](phase-03-workflow-and-approval.md#task-6-publish-a-human-decision-with-compare-and-swap)) (depends on 1, 4, 5)
- [x] Task 7: Run and review via LangGraph and CLI ([details](phase-03-workflow-and-approval.md#task-7-run-and-review-via-langgraph-and-cli)) (depends on 3, 4, 5, 6)

### Phase 4: Projection and handoff

- [x] Task 8: Resolve scoped approved references and freshness ([details](phase-04-projection-and-handoff.md#task-8-resolve-scoped-approved-references-and-freshness)) (depends on 1, 2, 4, 5, 6, 7)
- [x] Task 9: Specify future editor exchange ([details](phase-04-projection-and-handoff.md#task-9-specify-future-editor-exchange)) (depends on 2, 6, 7)
- [x] Task 10: Ship versioned samples and verify normal entrypoints ([details](phase-04-projection-and-handoff.md#task-10-ship-versioned-samples-and-verify-normal-entrypoints)) (depends on 7, 8, 9)

## Commit Plan

- **Commit 1** (after Tasks 1–4): `feat(concepts): define sourced briefs and stage immutable alternatives`
- **Commit 2** (after Tasks 5–7): `feat(workflow): persist concept review and publish explicit approvals`
- **Commit 3** (after Tasks 8–10): `feat(visual): project scoped concept designs and verify offline handoff`
- Future implementation commits remain local on existing `main`; stage only related changes.

## Definition of Done

- `v1-07-concept-art-visual-development` describes, stages, versions and compares all four tracks; a checked-in example pauses, resumes and publishes an exact human-approved version without overwriting manual work.
- `v1-07-concept-art-visual-development` uses approved exact design versions in continuity overlays and panel direction; reapproval marks only dependent scene/panel direction and fixture render outputs stale while preserving narrative and base continuity artifacts.
- `v1-07-concept-art-visual-development` passes versioned migration/replay/cache and structural-only tests offline, with no GPU, Krita, ComfyUI or live provider, and documents the future v1-10 and v1-13 integration boundaries.

## Follow-up

When explicitly authorized, run `/aif-implement @.ai-factory/plans/v1-07-concept-art-visual-development/index.md` on the existing `main`. Select `v1-07-concept-art-visual-development` by the same explicit index path for verification and update only this index’s task checkboxes after verified completion.
