<!-- aif:plan-mode:ultra -->
# Ultra Implementation Plan: v1-10-comfyui-render-backend

Mode: ultra  
Artifact ID: `v1-10-comfyui-render-backend`  
Milestone ID: `v1-10`  
Branch: `main`  
Created: 2026-12-01

## Original Request
v1-10-comfyui-render-backend


MANDATORY PLAN ID AND GIT POLICY:
- Exact canonical plan slug/stem: v1-10-comfyui-render-backend
- Required plan output: .ai-factory/plans/v1-10-comfyui-render-backend/index.md
- Use this exact slug as the plan artifact name. It must begin with v1-10-; do not prepend feature-, fix-, a branch name, sequential digits, or any other prefix.
- Read and honor `.ai-factory/config.yaml`: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`. If those values do not match, report the blocker rather than creating a differently named artifact.
- Stay on the existing `main` branch for planning, code changes, verification and commits. Never create or switch to a feature branch or worktree; do not propose a PR/merge workflow. Do not use `--parallel`. Do not implicitly push.
- Preserve the exact slug in the plan heading, artifact ID, phase references, acceptance criteria and follow-up instructions.
- This invocation creates a PLAN only: no application code changes yet.

Plan optional local ComfyUI rendering for NemuGraph. Preserve ID v1-10. Depends on v1-03, v1-06, v1-07, v1-08, v1-09.

Add a RenderBackend adapter for both concept-art drafts and manga panel drafts using ComfyUI API-format workflows and supported HTTP/WebSocket endpoints for queue, progress, history and output retrieval. Build panel prompts from PanelDirection, approved Visual Bible references and continuity snapshots; build concept-art prompts from approved or draft ConceptBrief objects; map stable character/reference assets into configurable workflow inputs. Support seed, dimensions, model/workflow version, optional LoRA/ControlNet/IP-Adapter when installed; baseline must not require custom nodes.

Provide render manifests, output hashes, traceable prompt IDs, timeouts, retries, cancellation and idempotent resume. Never overwrite a user's existing art or modify dialogue. New generations are new draft versions. Keep ComfyUI optional and provide a fake backend for tests.

Acceptance: mock server tests, one opt-in live workflow, stable artifact references, safe retry/resume, structural-only fallback and per-panel or per-concept regeneration without replaying unrelated work.

## Settings

- Testing: yes
- Logging: verbose (allowlisted events and safe fields)
- Docs: yes (mandatory `/aif-docs` checkpoint during implementation)
- Verification: normal; run offline, static and opt-in live gates from Phase 3.
- Git: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`, `git.skip_push_after_commit: true`. Stay on existing `main`; stop on branch or mandatory config drift. No feature branches, worktrees, `--parallel`, PR/merge workflow, or implicit push.

## Roadmap Linkage

Milestone: "none"  
Rationale: `.ai-factory/ROADMAP.md` labels rendering `v1-05 Visual Generation` and assigns different meanings to v1-06 through v1-09. The exact milestone and dependencies are explicit in the request and predecessor bundles; `docs/project-format.md` also reserves renderer integration for `v1-10`. Do not edit or mark the roadmap's differently numbered milestones from this bundle.

## Requirements Reconciliation

Authority: the original request governs feature scope, identity and Git policy; named predecessor bundles and current verified APIs govern input contracts; `.ai-factory/RULES.md` and project architecture govern boundaries and persistence. ComfyUI behavior is based on [its route documentation](https://docs.comfy.org/development/comfyui-server/comms_routes) and the [pinned upstream source](https://github.com/Comfy-Org/ComfyUI/blob/2d06125c9fa2706ce468ec85c30485fec8b9a691/server.py), which Phase 3 must exercise live before claiming verified compatibility.

| Case | Supported input, persisted state and side effects | Source and relationship | Verification |
|---|---|---|---|
| A — Panel with or without approved references | Exact completed direction, structural manifest/page and panel UUID. Use the confirmed facts from the exact selected capture and the pinned visual revision. Missing approval allows baseline. Screen all panel prompt fragments for source lettering; source geometry and text stay unchanged. | Original Request; v1-06 through v1-09 refine provenance; `docs/project-format.md` — Panel Direction and Structural Nemu. | Real Japanese dialogue/SFX copied into creative fields; v2 sibling/disputed facts and legacy v1 without a capture. |
| B — Draft or approved concept | Exact planned brief identified by read-only CLI lookup, or exact version from the published catalog. Sheet validates against brief; approval controls reference eligibility. No review or creative revision write. | Original Request; v1-07 Concept Brief and Approval; `docs/project-format.md` — Visual Bible. | Real CLI planned brief render, candidate-ID rejection, approved/legacy briefs, absent/corrupt blob. |
| C — Baseline vs. configured conditioning | Reserved stock recipe or explicitly trusted operator recipe. Only one stock SaveImage output with a Core-generated prefix; validate supported server version and node/model metadata before upload or queue. | Original Request; `.ai-factory/RULES.md`; ComfyUI route docs. | Socket-free stock and optional mock-server cases, version mismatch, extra output, missing nodes/models and incompatible bindings. |
| D — Explicit start vs. duplicate | User draft UUID, pinned input/recipe/options/head and reserved prompt UUID. Claim and commit the final bound workflow digest before `POST /prompt`; same selectors resume/read the same draft and changed selectors conflict. | Original Request idempotence; v1-03; `docs/workflow-runtime.md` — External side effects. | Concurrent claims, duplicate start, terminal offline replay, configuration mismatch and digest reload. |
| E — Known pending, disconnect, timeout or ambiguous acceptance | Keep the exact prompt UUID and last confirmed phase across misses. Bound HTTP/WS with one total deadline; retry reads/preflight only and never resend an ambiguous prompt. | Original Request retries/resume; v1-03 and supported ComfyUI routes refine uncertainty semantics. | Lost ACK, crash before send, blocked/trickling streams, WebSocket disconnect and history loss. |
| F — Ready output, interruption or head drift | Validate one PNG and verify the candidate's bound workflow and media digests before publication at unchanged head. Recover a complete candidate locally; a PNG alone cannot be adopted. | Original Request hashes/recovery; `docs/architecture.md` — Publication protocol; v1-03 external-effect rules. | Crash after PNG only, after manifest, after link; wrong workflow digest and head race. |
| G — Local, pending or running cancellation | Local cancellation before claim; afterward persist no-publication intent and merge any late acceptance evidence. Acknowledge only targeted cancellation, keeping unconfirmed remote termination distinct. A published draft stays readable. | Original Request cancellation; pinned ComfyUI targeted cancel route and `.ai-factory/RULES.md`. | Cancel during dispatch, late ACK/queue appearance, lost cancel ACK, unrelated job protection and both publication race orderings. |
| H — One-target regeneration | Explicit new draft and prompt UUID with optional checked parent. Previous draft and unrelated targets remain addressable; no replay of directions, layout, concept planning or sibling generation. | Original Request; v1-08 selective direction and v1-09 export identities. | Fake backend records exactly one new submit per selected panel/brief; untouched source, earlier media and siblings. |
| I — Structural or completed read without ComfyUI | Existing `nemu structural-nemu`, fixture and legacy offline workflows remain usable. Published reads and complete-candidate recovery resolve locally before live settings or imports. | Original Request fallback; v1-09 Structural Nemu; `docs/workflow-runtime.md` — Mode and approval matrix. | Real offline CLI with invalid live settings, optional imports blocked and fail-on-network guards. |

## Architecture and Decisions

- Add explicit, single-target render CLI operations over already published artifacts. Keep legacy `--mode comfyui` as the offline stub. LangGraph remains the only workflow scheduler; render commands run synchronously with a bounded wait and use an independent project-side draft ledger, no new graph, background worker or graph checkpoint payload.
- Reuse the pure panel prompt assembler and existing source verifiers. Pin the structural panel art frame for placement; request the raster width/height explicitly. Never look up a mutable “latest” approval, replace artist art, or pass the source lettering ledger to the renderer.
- The existing immediate `RenderBackend` contract continues to serve fixtures; the ComfyUI render adapter implements a job-aware capability for durable submission and reconciliation. Network access is opt-in, loopback only and assembled by `transport/`.
- Use a versioned, additive SQLite journal and immutable render-only overlay. A local `published` link is the visibility point. New generations are new drafts even when content-addressed image bytes are shared. No new creative revision, sidecar write, or automatic application to the editor.
- Stock baseline requires an installed model, not custom nodes. Optional LoRA/ControlNet/IP-Adapter workflows are selected explicitly and validated before queueing.

## External Dependencies

| ID | Plan artifact | Consumed contract |
|---|---|---|
| `v1-03` | [LangGraph Workflow Runtime](../v1-03-langgraph-workflow-runtime/index.md) | Pinned identities, durable local transitions, restart and external-effect safety. |
| `v1-06` | [Visual Continuity](../v1-06-visual-continuity/index.md) | Confirmed snapshot state, segment evidence and approved asset pins. |
| `v1-07` | [Concept Art and Visual Development](../v1-07-concept-art-visual-development/index.md) | Immutable planned/published briefs, versioned approval and exact blob verification. |
| `v1-08` | [Panel Direction and Visual Language](../v1-08-panel-direction-visual-language/index.md) | Receipt-backed direction, stable panel UUIDs, seeded segments and pure panel prompt projection. |
| `v1-09` | [Structural Nemu Layout](../v1-09-structural-nemu-layout/index.md) | Verified manifest, page digests, stable panel frame and offline fallback. |

The handoffs were inspected in the checkout; prerequisite and live tests were not run during planning. The live gate additionally needs a compatible local ComfyUI instance and installed checkpoint.

## Phase Index

1. [v1-10-comfyui-render-backend — Phase 1: Inputs and API workflow recipes](phase-01-inputs-and-recipes.md) — Tasks 1–2
2. [v1-10-comfyui-render-backend — Phase 2: Dispatch and recovery](phase-02-dispatch-and-recovery.md) — Tasks 3–4
3. [v1-10-comfyui-render-backend — Phase 3: Publication and acceptance](phase-03-publication-and-acceptance.md) — Tasks 5–6

## Cross-Phase Dependencies

- Task 2 depends on Task 1 for typed inputs and stable references.
- Task 3 depends on Tasks 1 and 2 for fingerprint and safe provenance contracts.
- Task 4 depends on Tasks 2 and 3 for bound workflows, prompt UUIDs and job observation contracts.
- Task 5 depends on Tasks 1, 3 and 4 for pinned identity, publication CAS and sanitized ingestion of the selected result.
- Task 6 depends on Tasks 1–5 for verified input, onboarding, cancellation/recovery, and stable draft readback.

## Tasks

### Phase 1: Inputs and API workflow recipes

- [x] Task 1: Project exact panel and concept requests ([details](phase-01-inputs-and-recipes.md#task-1-project-exact-panel-and-concept-requests))
- [x] Task 2: Bind versioned ComfyUI API workflows ([details](phase-01-inputs-and-recipes.md#task-2-bind-versioned-comfyui-api-workflows)) (depends on 1)

### Phase 2: Dispatch and recovery

- [x] Task 3: Add the durable render journal ([details](phase-02-dispatch-and-recovery.md#task-3-add-the-durable-render-journal)) (depends on 1, 2)
- [x] Task 4: Implement the ComfyUI HTTP and WebSocket adapter ([details](phase-02-dispatch-and-recovery.md#task-4-implement-the-comfyui-http-and-websocket-adapter)) (depends on 2, 3)

### Phase 3: Publication and acceptance

- [x] Task 5: Publish immutable render drafts ([details](phase-03-publication-and-acceptance.md#task-5-publish-immutable-render-drafts)) (depends on 1, 3, 4)
- [x] Task 6: Wire explicit rendering and prove acceptance ([details](phase-03-publication-and-acceptance.md#task-6-wire-explicit-rendering-and-prove-acceptance)) (depends on 1, 2, 3, 4, 5)

## Commit Plan

- **Commit 1** (after Tasks 1–3): `feat(render): verify visual inputs and reserve durable drafts`
- **Commit 2** (after Tasks 4–6): `feat(render): add optional local ComfyUI draft rendering`

Both checkpoints are for authorized local commits on the existing `main`.

## Definition of Done

- `v1-10-comfyui-render-backend` renders an exact panel and an exact concept brief through the optional stock-node workflow path; configured references and optional conditioning are verified before prompt submission.
- `v1-10-comfyui-render-backend` yields stable, verified draft manifests, output hashes and prompt UUIDs, and proves bounded retries, targeted cancellation, no ambiguous resend and resumable publication in socket-free mock-server tests.
- `v1-10-comfyui-render-backend` keeps structural-only rendering operational and proves single-panel and single-concept regeneration without touching sibling work, old drafts, artist files or dialogue.
- `v1-10-comfyui-render-backend` passes the offline and static gates, completes the docs checkpoint, and records the result of the single opt-in live workflow. If local infrastructure is unavailable, the live criterion remains outstanding.

## Follow-up

When implementation is requested, run `/aif-implement @.ai-factory/plans/v1-10-comfyui-render-backend/index.md` on the existing `main`. Read the linked `v1-10-comfyui-render-backend` phases in order and update task progress only in this index. Use Phase 3's verification commands before any authorized local commit.
