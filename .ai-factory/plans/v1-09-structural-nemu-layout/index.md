<!-- aif:plan-mode:ultra -->
# Ultra Implementation Plan: v1-09-structural-nemu-layout

Mode: ultra  
Artifact ID: `v1-09-structural-nemu-layout`  
Milestone ID: `v1-09`  
Branch: `main`  
Created: 2026-12-01

## Original Request
v1-09-structural-nemu-layout


MANDATORY PLAN ID AND GIT POLICY:
- Exact canonical plan slug/stem: v1-09-structural-nemu-layout
- Required plan output: .ai-factory/plans/v1-09-structural-nemu-layout/index.md
- Use this exact slug as the plan artifact name. It must begin with v1-09-; do not prepend feature-, fix-, a branch name, sequential digits, or any other prefix.
- Read and honor `.ai-factory/config.yaml`: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`. If those values do not match, report the blocker rather than creating a differently named artifact.
- Stay on the existing `main` branch for planning, code changes, verification and commits. Never create or switch to a feature branch or worktree; do not propose a PR/merge workflow. Do not use `--parallel`. Do not implicitly push.
- Preserve the exact slug in the plan heading, artifact ID, phase references, acceptance criteria and follow-up instructions.
- This invocation creates a PLAN only: no application code changes yet.

Create an ULTRA implementation plan for the deterministic Structural Nemu and manga page layout engine. Preserve ID v1-09. Depends on v1-02, v1-05, v1-08. Visual Bible concept approval is optional and must not block Structural Nemu.

Requirements:
1. Normalize coordinates for pages and panels and define page size, bleed/margin/gutter, RTL order and layout presets.
2. Implement deterministic template selection based on panel count, emphasis, shot type and dialogue needs.
3. Validate page geometry, reading order, overlap, clipping, minimum legibility, text reservation and overfull pages; never silently delete panels or dialogue.
4. Render SVG structural pages with panel boundaries, simple character/placeholders, direction arrows, shot notes, balloons and SFX placeholders; work fully offline after fixture planning.
5. Keep geometry independent of Krita and ComfyUI; stable panel bounding boxes/IDs are reusable in later layered export and `.kra` mapping.
6. Produce layout manifests and exports with deterministic input fingerprints to support selective updates.
7. Provide test fixtures for 1-, 2-, 4-, and irregular multi-panel pages; snapshot/golden tests with reviewable tolerances.
8. Plan diagnostics for invalid layout and safe fallback templates; no need to solve a general optimization problem in V1.

Acceptance: sample multi-page structural nemu in SVG, correct Japanese reading direction, no overlap or silent text loss, stable same-input output, and no GPU/Krita/ComfyUI dependency. Include exact geometry contracts and ordered implementation phases.

## Settings

- Testing: yes
- Logging: verbose (allowlisted events and safe fields; CLI default `WARNING`)
- Docs: yes (mandatory `/aif-docs` checkpoint during implementation)
- Verification: normal; run the offline and static gates in Phase 3.
- Git: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`, `git.skip_push_after_commit: true`. Stay on existing `main` for all work; stop on branch or mandatory config drift. No feature branches, worktrees, `--parallel`, PR/merge workflow, or implicit push.

## Roadmap Linkage

Milestone: "none"  
Rationale: `.ai-factory/ROADMAP.md` uses `v1-09` for Multi-Chapter Orchestration and Review and mentions layout under Composition and Export. The explicit Structural Nemu request and predecessor plan IDs control this bundle. Do not update or mark the unrelated roadmap entry complete.

## Requirements Reconciliation

Authority: the original request governs feature scope and the exact ID. The named predecessor plan artifacts and their shipped contracts govern existing inputs. Project rules and architecture govern boundaries and persistence. The roadmap numbering does not change the requested scope or dependencies.

| Case | Decision and supported combination | Source | Verification |
|---|---|---|---|
| A — Receipt-backed chapter; approval absent, present, or mixed | Exact completed direction ID, pinned chapter and StoryPlan, exact canonical seed bytes and independent beat-to-event/text joins. Ignore approvals as layout inputs; no provider or approval gate. Unready or mismatched inputs return a fixed error before any output write. | Original Request; v1-02 revision and v1-08 receipt/input contracts. | Tasks 1, 6: real projects with no approval and mixed evidence; missing receipt/seed, rewritten seed bytes, and mismatched beat evidence. |
| B — Same page, selected preset | Preserve v1-05 chapter pagination and v1-08 ordered panel UUIDs and lettering ledger. Pixel rects refine the existing top-left, explicit-RTL contract with exact normalized edges, margins, bleed, gutters and minimums. Either supported preset runs the same bounded catalog. | Original Request reqs. 1–3; v1-05 pagination; v1-08 direction/regions; `docs/project-format.md` §Explicit Japanese reading order; `docs/architecture.md` §Reserved deterministic composition invariants. | Tasks 1–3: 1–8 catalog/geometry checks, scores, exact RTL and per-event accounting. |
| C — Valid geometry, with or without lettering or subjects | Render modelled marks and reserved lettering into a self-contained SVG; textless panels are valid. Page, panel and text IDs remain referencable for downstream use. Japanese inline text uses horizontal source order independently of RTL panel order. No depictions or references from approved media. | Original Request reqs. 3–5, 7; v1-08 typed direction and ledger; `docs/architecture.md` §Reserved deterministic composition invariants. | Tasks 3–4, 6: golden chapter and real Japanese dialogue/caption/SFX fixture; visible line spans and verbatim readback checked independently. |
| D — Ranked fit vs. fallback | First valid ranked template wins. If no ranked candidate fits, try the distinct fixed safe template; passing fallback produces a bounded advisory. No general optimizer or repagination. | Original Request reqs. 2–3, 8. | Tasks 2–3: score/tie tests, safe fallback forced by width, unchanged panel/lettering order. |
| E — Malformed or overfull | Report invalid text, order, geometry or lack of capacity through safe diagnostics. Keep every source panel and line; never publish a partial chapter or shrink past minimums. | Original Request reqs. 3, 8; `.ai-factory/RULES.md`; `docs/architecture.md` §Error mapping. | Tasks 3, 5–6: overfull, clipped/overlap, missing text and malformed data; no new manifest or objects for a validation failure. |
| F — Replay, redirected page, or changed preset | Reuse validated page members by projected page fingerprint. Render only misses; publish a separate immutable manifest for changed provenance or inputs. Verify manifests directly by member digests, including the layout-to-SVG binding and resolved frames. Earlier exports and source/editor data remain addressable. | Original Request reqs. 5–6; v1-08 redirection; `docs/architecture.md` §Publication protocol. | Tasks 5–6: precise one-page SVG change, exact sibling reuse, different preset, detached or corrupt cache index, swapped SVG, concurrent and interrupted writes. |
| G — Existing workflow vs. new export entry point | Standalone offline CLI consumes completed direction. Existing opt-in approval and stub workflow routes keep their established semantics; they cannot block this command. Creative revisions and editor maps remain immutable. | Original Request; `docs/workflow-runtime.md` §Mode and approval matrix; `.ai-factory/RULES.md`. | Task 6: real CLI with provider/renderer fail-on-use guards, full offline regression suite. |

## Architecture and Decisions

- Use `nemu structural-nemu` with an exact completed direction artifact selector. Direction is the required panelization input: a StoryPlan alone supplies narrative pages but no panel choices, and a creative revision is a different source of geometry. No creative document rewrite, new workflow stage, database migration, provider dispatch, or application of new panel IDs to existing editor mappings.
- Pure domain contracts feed `layout/` for candidate generation and validation, then `composition/` for deterministic SVG bytes. `transport/workflow_runtime.py` assembles dependencies and `repositories/structural_exports.py` owns all export I/O. Keep SVG preview and `.kra` ownership separate.
- Trim/page/panel/frame contracts, integer split math, preset table and scoring are normative in [v1-09-structural-nemu-layout Phase 1](phase-01-input-and-geometry.md). Reservations, minimums, fallback, diagnostics and SVG order are normative in [v1-09-structural-nemu-layout Phase 2](phase-02-validation-and-svg.md). Digests, path derivation, publication and CLI are normative in [v1-09-structural-nemu-layout Phase 3](phase-03-publication-and-acceptance.md).
- Preserve the panel UUID provided by direction and publish its exact bbox. A redirection can change the intended geometry of the affected page; unchanged page inputs retain exact geometry. Later export/mapping should pin the manifest ID alongside panel IDs and not assume a bbox is invariant across edits.

## External Dependencies

| ID | Plan artifact | Consumed contract |
|---|---|---|
| `v1-02` | [v1-02-domain-models-project-persistence](../v1-02-domain-models-project-persistence/index.md) | Verified published revision, owned workspace, integer top-left layout convention and stable IDs. |
| `v1-05` | [v1-05-script-narrative-planning](../v1-05-script-narrative-planning/index.md) | Digest-addressed StoryPlan, ordered page/beat evidence and exact dialogue. |
| `v1-08` | [v1-08-panel-direction-visual-language](../v1-08-panel-direction-visual-language/index.md) | Receipt-backed immutable direction manifest, ordered panels and seeds, per-page redirection, semantic text reservations. |

These handoffs exist in the inspected code; prerequisite tests were not rerun during this plan-only invocation. Visual Bible concept approval is optional and no v1-07 runtime gate is introduced.

## Phase Index

1. [v1-09-structural-nemu-layout — Phase 1: Verified inputs and integer geometry](phase-01-input-and-geometry.md) — Tasks 1–2
2. [v1-09-structural-nemu-layout — Phase 2: Validate reservations and render structural SVG](phase-02-validation-and-svg.md) — Tasks 3–4
3. [v1-09-structural-nemu-layout — Phase 3: Selective publication and offline acceptance](phase-03-publication-and-acceptance.md) — Tasks 5–6

## Cross-Phase Dependencies

- Task 2 depends on Task 1 for immutable inputs and geometry types.
- Task 3 depends on Tasks 1 and 2 for text identity and ranked exact slots.
- Task 4 depends on Task 3 for validated geometry and letter boxes.
- Task 5 depends on Tasks 1, 3 and 4 for fingerprints, valid layouts and SVG bytes.
- Task 6 depends on Tasks 1 and 5 for the shared published-direction fixtures, public transport operation and publication contract.

## Tasks

### Phase 1: Verified inputs and integer geometry

- [x] Task 1: Verify and project published direction inputs ([details](phase-01-input-and-geometry.md#task-1-verify-and-project-published-direction-inputs))
- [x] Task 2: Define presets and deterministic RTL candidates ([details](phase-01-input-and-geometry.md#task-2-define-presets-and-deterministic-rtl-candidates)) (depends on 1)

### Phase 2: Validate reservations and render structural SVG

- [x] Task 3: Reserve letter space and validate candidates ([details](phase-02-validation-and-svg.md#task-3-reserve-letter-space-and-validate-candidates)) (depends on 1, 2)
- [x] Task 4: Render deterministic offline structural SVG ([details](phase-02-validation-and-svg.md#task-4-render-deterministic-offline-structural-svg)) (depends on 3)

### Phase 3: Selective publication and offline acceptance

- [x] Task 5: Publish content-addressed layouts and manifests ([details](phase-03-publication-and-acceptance.md#task-5-publish-content-addressed-layouts-and-manifests)) (depends on 1, 3, 4)
- [x] Task 6: Wire offline CLI and prove sample acceptance ([details](phase-03-publication-and-acceptance.md#task-6-wire-offline-cli-and-prove-sample-acceptance)) (depends on 1, 5)

## Commit Plan

- **Commit 1** (after Tasks 1–3): `feat(layout): validate deterministic RTL structural page geometry`
- **Commit 2** (after Tasks 4–6): `feat(export): publish offline structural nemu SVG bundles`

Both checkpoints are for authorized local commits on existing `main`.

## Definition of Done

- `v1-09-structural-nemu-layout` produces a reviewable multi-page SVG sample: top-down rows, right-first panels, stable panel IDs and pixel/normalized boxes, no overlap or clipping, no missing or replaced source text.
- `v1-09-structural-nemu-layout` produces byte-identical layout, SVG and manifest outputs for the same verified input. One redirected page can change without rerendering unchanged siblings. Failed pages get diagnostics and prevent chapter publication.
- `v1-09-structural-nemu-layout` passes the socket-disabled real fixture pipeline without GPU, Krita, ComfyUI, provider calls after fixture planning, or a concept approval requirement. All fixture goldens, docs and full static/test gates pass.

## Follow-up

When implementation is requested, run `/aif-implement @.ai-factory/plans/v1-09-structural-nemu-layout/index.md` on the existing `main`. Read each linked phase in order; update progress only here. Review this exact `v1-09-structural-nemu-layout` bundle and run its Phase 3 gates before any authorized local commit.
