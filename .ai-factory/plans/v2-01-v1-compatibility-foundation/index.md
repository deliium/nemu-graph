<!-- aif:plan-mode:ultra -->
# v2-01-v1-compatibility-foundation — V1 Compatibility, Baseline and V2 Foundation

Artifact ID: `v2-01-v1-compatibility-foundation`  
Mode: ultra  
Branch: main  
Created: 2026-12-03  
Status: blocked at V1 readiness preflight; implementation steps are specified below.  
Dependency: `v1-14-end-to-end-mvp` and its implemented prerequisites; no V2 dependency.

## Original Request

v2-01-v1-compatibility-foundation

MANDATORY PLAN IDENTIFIER AND MAIN-ONLY POLICY:
- Exact canonical slug/stem: v2-01-v1-compatibility-foundation
- Expected plan artifact: .ai-factory/plans/v2-01-v1-compatibility-foundation/index.md
- The artifact basename MUST begin with v2-01- exactly; NEVER prepend feature-, fix-, another branch name, or 0001_ numbering. Preserve this identifier in the plan title, internal references, stage names and follow-up command examples.
- Inspect `.ai-factory/config.yaml` and use `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`.
- Stay on the existing `main` branch for planning, implementation, verification, and local commits. Never create/switch to a feature branch or worktree. Do not use --parallel, PRs, merge-oriented work, or automatic pushes.
- If current branch is not main or configuration conflicts, STOP and report what must be corrected rather than creating another branch or a differently named artifact.
- This invocation creates an IMPLEMENTATION PLAN only. It must not perform implementation or modify production code.
- Read actual repository files and existing V1 contracts before proposing concrete new paths. Reuse the current architecture; do not hallucinate filenames, methods or test results.
- Resolve nonessential preferences using documented project defaults; ask only about truly blocking, irreversible decisions.

PROJECT AND GOAL:
NemuGraph V2 is an extension of the existing local-first Python 3.12+ LangGraph manga storyboard system. It uses DeepSeek through a replaceable LLM gateway, ComfyUI for optional image generation, canonical storyboard.json / Visual Bible / asset manifests, SVG and ORA interchange, and a separate Krita Python Docker plugin over an authenticated local API. Krita is the visual editor; Core remains headless and independently testable.

Plan: V1 Compatibility, Baseline and V2 Foundation.
Goal: Establish a measured V1 baseline, safe V2 schema/API migrations, feature flags and migration tests without rewriting V1.
Dependencies: V1 v1-14 and its implemented prerequisite contracts; no V2 dependencies.

IMPLEMENTATION REQUIREMENTS:
1. Audit the real repository and identify the implemented V1 endpoints, domain models, GraphState, artifact formats, ComfyUI workflows, and Krita plugin functions; explicitly distinguish working capabilities from plans or mocks.
2. Create a V1-to-V2 compatibility matrix: storyboard.json schema, Visual Bible, manifest IDs/hashes, graph checkpoints, local HTTP API, ORA/KRA mapping, CLI and export formats.
3. Define V2 extension schemas and migration strategy with explicit schema versions, read-old/write-new rules, rollback/backup procedures, and unchanged V1 project fixture.
4. Add scoped feature flags for V2 Creative Development, retrieval, visual QA, advanced rendering, and Krita sync. Disabled flags must preserve V1 behavior and CLI surface.
5. Design a reusable integration-test harness using fixture projects, mock DeepSeek, mock ComfyUI and mock Krita protocol clients; run without API keys, GPU or GUI.
6. Reconcile LangGraph persisted-state evolution, checkpoint namespace/thread IDs, interrupt/resume compatibility, idempotency, and external job reconciliation across V1/V2.
7. Add version/capability negotiation between Core and Krita plugin; ensure startup fails clearly when API versions are incompatible.
8. Set migration gates, backup/restore guidance, and clearly documented performance/cost baseline measurements. Do not pretend to have real measurements if environments are unavailable.

EXCLUSIONS AND SAFETY BOUNDARIES:
- Do not: Reimplement unfinished V1 features automatically.
- Do not: Introduce a new database server or web frontend.
- Do not: Redesign all domain entities without evidence.
- Preserve canonical approved information and artist-owned Krita layers. Support approvals, deterministic invalidation, idempotent retries and data provenance wherever relevant.
- Avoid unnecessary paid LLM or ComfyUI calls; use offline mocks for default tests, bounded retries, stage-specific context and content-hash caching.
- Keep large image binaries out of LangGraph checkpoint state and never quietly change existing V1 behavior.

ACCEPTANCE AND TEST EVIDENCE:
- Existing V1 fixtures round-trip and export unchanged when V2 flags are off.
- Old projects and checkpoints either migrate deterministically or produce explicit actionable errors.
- Versioned API contract tests and migration rollback tests pass offline.
- All V2 plans reference verified module names/contracts, not invented files.
- Include specific unit/contract/integration tests, failure and rollback behavior, documentation updates, fixture data and verification commands.

IMPLEMENTATION PLANNING DETAILS:
Include explicit v1-14 readiness preflight; if V1 is incomplete, document blockers instead of silently changing scope. Prioritize compatibility as a deliverable.
Produce an implementation-ready ULTRA bundle. Read ai-factory ULTRA-FORMAT.md, specify exact public interfaces, data migrations, files to change, dependency-ordered phase files, acceptance evidence and all bundle integrity checks. Keep index.md as the canonical manifest.
Final plan title must begin with `v2-01-v1-compatibility-foundation`.

## Settings

- Testing: yes
- Logging: verbose, allowlisted event fields only
- Docs: yes; mandatory documentation checkpoint
- Plan format: slug. Git enabled, base `main`, branch creation disabled; local commits only on `main`.

## Roadmap Linkage

Milestone: "none"  
Rationale: `.ai-factory/ROADMAP.md` predates v1-14 and has no v2-01 milestone; the checked v1-14 bundle is the predecessor ledger, and runtime/fixtures establish the actual V1 contracts.

## V1 Readiness Preflight

Inspection was on `main`, HEAD `783b3b6ac59c0b317d2dbbd6ba465e410c65a7d5` (`feat: complete v1 end-to-end MVP journey`), including pre-existing uncommitted V1 changes. All twelve v1-14 tasks are marked complete in [the predecessor ledger](../v1-14-end-to-end-mvp/index.md). That ledger does not certify the audited worktree or a tracked-only artifact.

| Evidence at planning time | Result and boundary |
|---|---|
| `PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider -q` | Python 3.12.14: **1118 passed, 5 skipped**; fixture/fake and socket-disabled coverage. |
| `NEMU_MVP_LOOPBACK=1 .venv/bin/python -m pytest -o addopts= --allow-hosts=127.0.0.1 -p no:cacheprovider -q tests/test_mvp_loopback.py` | **2 passed**; real localhost lifecycle, not Krita GUI or live render. |
| `.venv/bin/ruff check --no-cache .`, `.venv/bin/ruff format --no-cache --check .` | Both passed; 266 files already formatted. |
| `.venv/bin/mypy --cache-dir /dev/null src/nemu_graph` | **Blocked:** four `unused-ignore` errors, in `repositories/revision_reviews.py` (235, 1400), `transport/local_api_commands.py` (487), `transport/local_api.py` (57). |
| `NEMU_MVP_BASELINE=1 .venv/bin/python -m pytest -p no:cacheprovider -q -s tests/test_mvp_baseline.py` | **1 passed**. Four pages/twelve panels, fixture SHA-256 `a3b563988454e3d3335eac2eb119901632a4149846d21a7ead94663fddc88623`, output manifest `7a5d7904f647f7a6c35d726ddea565f24f12ce07fe665aa8967cfc6a3e50a54e`. Five local samples each: median init 8.7 ms, cold plan 103.1 ms, replay 6.4 ms, structural build reuse 23.1 ms, base export 398.9 ms (first publish plus reuse), fake render 2026.9 ms, accepted export 229.4 ms (first publish plus reuse). Cold plan 7 fixture attempts, replay 0, one fake submit per draft; fake render includes configured polling. Timing observed during the offline suite on the same machine, not a release threshold or cost proxy. |
| Live DeepSeek, live ComfyUI, native Krita | No live runs or live cost measured here. `docs/krita-smoke.md` records earlier Krita 5.2.13 AppImage/Xvfb host evidence including manual layer-selection fallback. It does not certify current Docker controls. |

**Stop before Task 2 and all V2 code changes.** Verify readiness on an accepted V1 source revision with the corresponding tracked modules and tests. The V1 owner must resolve the type gate and the following prerequisite gaps independently:

- **Shipping Docker path:** `plugins/krita/nemugraph/docker.py` assigns the Save As button over its `_save_working` handler and connects the signal to that object; `_open_page` requires `_host` although the registered constructor defaults it to `None`. Source also shows immediate `reserve`/`execute` calls against an asynchronous controller, omitted import `panel_bindings`, and concept handlers reading `_concept_round` separately from controller state. Validate construction, import→panel map→save/sync, delayed reservation ordering and an explicit concept decision from the packaged plugin; inline fake transport does not prove them. `plugins/krita/nemugraph/workspace_binding.py` and its test are staged as additions at refinement time, absent from `HEAD`; verify the accepted commit ships every import.
- **Published API contract:** `LocalApiApp._layered_artifact` returns ORA/SVG bytes while `openapi_document` advertises JSON for `layeredArtifact`. Resolve this V1 contract discrepancy and pin the accepted spec before freezing the V1 wire oracle. `docs/krita-contract.md` still describes parts of the surface as read-only; runtime provides separately authorized job commands.
- **Pending evidence:** Task 1 requires V1-only evidence for decision replay identity and concurrent CLI/API review. Task 5 then compares exact predecessor snapshots against the upgraded runtime. Existing projections and migrations alone prove neither. Strict mypy reproduced the same four errors during refinement; the earlier test and timing counts remain planning-time evidence.

## Requirements Reconciliation

Authority: the Original Request provides scope and policy; project rules and accepted V1 wire, persistence and fixture evidence constrain compatibility. The predecessor ledger establishes intent. Where older roadmap/docs differ from executable V1 behavior, explicitly record the mismatch rather than infer new V2 work. Product generation “V1” already supports on-disk storyboard schema 2; V2 project extensions do not change that number.

### V1-to-V2 compatibility matrix

| Decision / V1 implemented contract | Source path and section | V2 rule and evidence |
|---|---|---|
| Legacy `Storyboard` schema 1; current chapter/page/panel/dialogue `Project` schema 2; `ProjectDescriptor` schema 1; SQLite `user_version=1`. Historical read-through derives stable IDs/provenance, preserving old bytes. | `domain/storyboard.py`, `domain/project.py`, `domain/project_codec.py::decode_project`, `repositories/sqlite.py::SQLiteProjectStore.load_project_revision` under `src/nemu_graph/` | Read both via existing verifier. No inplace migration or schema bump; separately versioned V2 pin points to original revision ID and exact manifest digest. Existing historical fixture and fresh MVP journey in Tasks 2, 4 and 7. |
| `VisualBible`, `ConceptBrief`, `DesignVariant`, `DesignApproval` and `SourceRecord` hold version/source pins; native concept journals exact decision before approval. | `src/nemu_graph/domain/visual_bible.py`, `src/nemu_graph/services/concept_review.py`; `docs/v1-mvp.md` optional Visual Bible review | Preserve catalog versions, approved source and media bytes. Empty V2 envelope carries no approval; future creative writes require explicit approval, with deterministic invalidation from changed pins. |
| Historical `RevisionManifest` schema 1; current `Revision` schema 2; `AssetManifest` and `EditorMap` schema 1. Asset UUID/version pairs, provenance and content digests bind immutable members. | `src/nemu_graph/domain/{revisions,revision_bundle,assets,editor_map}.py`; `repositories/sqlite.py::_read_bundle` and `_read_v2_bundle` | Do not renumber IDs, normalize historical bytes or rehash descendants. Task 4 reads original `manifest.json` digest and checks unsupported/foreign state; Task 7 compares publication hashes. |
| `WorkflowState` and `IncrementalReviewState` schema 1; run request codec 1–6, official SQLite savers separated, effects DB version 8. Approval, concept and review have distinct interrupt semantics. | `src/nemu_graph/workflows/{workflow_state,incremental_review,workflow_runtime}.py`, `src/nemu_graph/repositories/{workflow_sqlite,review_checkpoints}.py`; `docs/workflow-runtime.md` | Run V1 threads on their V1 graph, with original namespace/thread/receipt IDs. Unknown schema actionable, no guessed resume, provider resubmission or in-place checkpoint rewrite. Task 5 includes real predecessor writer. |
| Local HTTP API major 1. Health and capabilities are authenticated; mutations require `--commands` and a reviewer; OpenAPI is the route superset. | `src/nemu_graph/transport/{local_api,local_api_reads,local_api_models,local_api_commands}.py`, `docs/openapi/krita-local-v1.json` | Task 6 keeps major 1 and default payload; enabled extension adds one optional integer key. No new write path. Contract and negotiation tests; V1 discrepancy enumerated in preflight. |
| ORA is derived interchange with verified layers/map; `EditorMap` and host working map bind opaque tags/native IDs. `.kra` is host-owned; sync is relative locator plus metadata and explicit approval/save. | `src/nemu_graph/domain/editor_map.py`, `src/nemu_graph/repositories/editor_sync.py`, `plugins/krita/nemugraph/{ora,page_workflow,working_map,krita_host}.py` | Mapping and verification unchanged. No Core `.kra` bytes, no layer overwrite or implicit sync. Fake-host sentinel plus separately scoped host evidence. |
| `nemu init`, `catalog bootstrap`, `plan`, `build`, `revise`, `review`, `workflow`, `export`, `editor prepare`, `serve` and dedicated render commands reached through `cli.py`. | `src/nemu_graph/cli.py`, `docs/v1-mvp.md` Exact CLI path and review commands | No new subcommand or flag. Preserve help, machine-readable payloads, exit codes and default routing. Tasks 2 and 7 compare oracle. |
| Structural SVG and page layout artifacts; ORA/PNG/per-page PDF and layer/text sidecars; ComfyUI draft PNG is separate. | `src/nemu_graph/repositories/{structural_exports,page_exports,render_artifacts}.py`, `src/nemu_graph/export/openraster.py`, `src/nemu_graph/transport/page_export_runtime.py` | All V1 export formats and IDs stay pinned with flags off. Baseline and accepted export use exact lineage, keep untouched overlays/members; no native editable text added. |

### Supported combinations

| Input / selector | Validation, state and outcome | Verification |
|---|---|---|
| Any present valid V1 revision, V2 flags unset/off | Existing reader verifies published lineage; outputs, API and CLI stay V1; no V2 files, migration or provider side effects. | Tasks 2, 3, 7; same fixture digests and zero unexpected sends. |
| Valid V1 revision, explicit extension read or materialization | Read projects immutable V1 pin in memory; write publishes only V2 envelope, identical retry succeeds, stale/foreign pin or unsupported schema stops without overwrite. | Task 4; interrupted, concurrent, restore cases. |
| Individual flags on; V1 run already registered, including interrupted render/review | Original run state and provider contracts win; repeats use durable IDs; missing unprovable effects stop. Settings alone persist nothing. | Tasks 3, 5; exact interrupt, render prompt/draft and command replay cases. |
| V1 API major with exact `editor_reads` and missing/unknown optional V2 key | V1 handshake; no V2 extension selected; V1 command authority still requires exact editor commands version and explicit actor/server opt-in. | Task 6; old/new combinations, read-only versus command mode, malformed option. |
| V1 API with exact optional negotiation version | Recognize extension in new client; old client remains V1. No V2 operation or persisted sync state. | Task 6; one-key diff and cross-version protocol tests. |
| Unknown API major/missing V1 handshake or required read extension | Fail connection with actionable status; no subsequent project requests or mutations. Authorization/network failures retain their independent codes. | Task 6; delayed async replies, reconnect to incompatible endpoint. |

## Architecture and Decisions

- Keep all IO in existing repositories/adapters and assemble through `transport/`; never import Core from Krita. Keep SQLite and LangGraph under existing boundaries. Canonical approvals and editor provenance outrank derived draft/cache data.
- Current API route inventory (`LocalApiApp._build_routes`): GET `/v1/{health,capabilities,openapi.json,projects}` and `P = /v1/projects/{project_id}`. Under `R = P/revisions/{revision_id}`: GET `/pages`, `/pages/{page_id}`, `/pages/{page_id}/panels`, panel detail and its `/variants`, `/visual-bible` and `/visual-bible/media/{blob_id}`, `/layered-artifacts` and `/layered-artifacts/{artifact_id}`. Under `P`: GET `/exports/{export_id}` and `/exports/{export_id}/pages/{page_id}/members/{kind}` (`ora|layers|text|png|pdf`, structural page ID), `/concept-runs`, `/concept-runs/{run_id}/rounds/{round}` and its `/media/{asset_id}/{version}`, `/review-runs`, `/review-runs/{run_id}`, `/render-drafts/{draft_id}/members/{media_id}`. Under `P/editor-commands`: GET/POST `/jobs`, GET `/jobs/{command_id}`, POST `/jobs/{command_id}/execute`, PUT `/concept-snapshots/{snapshot_id}`; command kinds are `panel_render`, `page_export`, `page_sync`, `concept_decision`, `review_decision`, `concept_snapshot`. No implicit writes from negotiation.
- Working adapter implementations: `DeepSeekProvider.generate_structured` (`integrations/deepseek.py`, structured gateway, bounded attempts), `ComfyUIRenderBackend.preflight/submit/observe/fetch_output/cancel` (`integrations/comfyui.py`). Packaged `integrations/data/comfyui-baseline-v1.json` is recipe `baseline-v1`, version 1: checkpoint loader, positive/negative CLIP conditioning, latent, seeded sampler, VAE decode, save image. Preflight checks backend/slot identity; original stored prompt UUID is used to reconcile. No assumption of installed advanced workflows or actual GPU execution. `FixtureLLMProvider`, `FakeRenderJobBackend` and inline host transports are test seams, not a live pass.
- Packaged Krita modules implement verification/marking/binding in `ora.py`, `.kra` save and annotation via `krita_host.py`, page import and additive hidden draft attachment in `page_workflow.py`, and controller capability/commands flow. Docker has controls for workspace/page, panel selection, save, sync, rerender, export, concept comparison/snapshot/approve/reject; preflight lists the wiring gaps. A separate panel-review decision Docker UI, advanced rendering, retrieval and visual QA are not shipped capabilities. No plan to build them here.
- Follow architecture allowances for every named file; all paths marked create in phases are proposed new symbols only. Preserve bounded, stage-specific context, content-hash reuse, deterministic invalidation and original dispatch journals. Use no new database server, frontend, scheduler, paid defaults or core artist-file handling.

## Phase Index

1. [Phase 1: v2-01-v1-compatibility-foundation — V1 gate and evidence harness](phase-01-v2-01-v1-compatibility-foundation-baseline.md) — Tasks 1–2
2. [Phase 2: v2-01-v1-compatibility-foundation — Flags, schema and storage](phase-02-v2-01-v1-compatibility-foundation-storage.md) — Tasks 3–4
3. [Phase 3: v2-01-v1-compatibility-foundation — Checkpoint continuity](phase-03-v2-01-v1-compatibility-foundation-runtime.md) — Task 5
4. [Phase 4: v2-01-v1-compatibility-foundation — Editor negotiation and release gates](phase-04-v2-01-v1-compatibility-foundation-editor.md) — Tasks 6–7

## Cross-Phase Dependencies

- Task 3 depends on Task 2 for the authentic V1 defaults oracle.
- Task 5 depends on Task 2 for the accepted V1 source runner and fixtures.
- Task 6 depends on Task 3 for the startup settings; Task 3 already requires the accepted V1 oracle.
- Task 7 depends on Tasks 4, 5 and 6 for extension, checkpoint and protocol acceptance.

## Tasks

### Phase 1: v2-01-v1-compatibility-foundation — V1 gate and evidence harness

- [ ] Task 1: Prove v1-14 readiness ([details](phase-01-v2-01-v1-compatibility-foundation-baseline.md#task-1-prove-v1-14-readiness))
- [ ] Task 2: Capture the V1 compatibility oracle ([details](phase-01-v2-01-v1-compatibility-foundation-baseline.md#task-2-capture-the-v1-compatibility-oracle)) (depends on 1)

### Phase 2: v2-01-v1-compatibility-foundation — Flags, schema and storage

- [ ] Task 3: Define default-off feature flags ([details](phase-02-v2-01-v1-compatibility-foundation-storage.md#task-3-define-default-off-feature-flags)) (depends on 2)
- [ ] Task 4: Materialize versioned extension pins safely ([details](phase-02-v2-01-v1-compatibility-foundation-storage.md#task-4-materialize-versioned-extension-pins-safely)) (depends on 3)

### Phase 3: v2-01-v1-compatibility-foundation — Checkpoint continuity

- [ ] Task 5: Preserve V1 checkpoints and isolate future graph versions ([details](phase-03-v2-01-v1-compatibility-foundation-runtime.md#task-5-preserve-v1-checkpoints-and-isolate-future-graph-versions)) (depends on 2)

### Phase 4: v2-01-v1-compatibility-foundation — Editor negotiation and release gates

- [ ] Task 6: Negotiate the editor compatibility extension ([details](phase-04-v2-01-v1-compatibility-foundation-editor.md#task-6-negotiate-the-editor-compatibility-extension)) (depends on 3)
- [ ] Task 7: Gate rollback and release documentation ([details](phase-04-v2-01-v1-compatibility-foundation-editor.md#task-7-gate-rollback-and-release-documentation)) (depends on 4, 5, 6)

## Commit Plan

- **Commit 1** (after Tasks 1–4): `feat(compat): pin the V1 baseline and add opt-in V2 extensions`
- **Commit 2** (after Tasks 5–7): `feat(compat): preserve V1 resume and negotiate editor compatibility`

Use local checkpoints on `main` only; no automatic pushes.

## Definition of Done

- V1 readiness has been verified against a tracked accepted `main` revision, with blockers resolved by the predecessor. Fixture sources remain unchanged.
- Baseline evidence distinguishes measured local observations, mock call costs/counts, and unavailable live observations. No performance promise is inferred.
- Flags off: V1 project readers, CLI/API, canonical IDs/hashes and deterministic SVG/ORA/PNG/PDF output match the V1 oracle.
- Supported checkpoints resume through the original graph with exact consent and effects; unsupported state fails with remediation and no replayed side effect.
- Version/capability negotiation has offline contract coverage; backup/restore after failure preserves V1 and artist-owned media. Required tests, quality checks and docs checkpoint pass.

## Follow-up

After the V1 readiness blockers are cleared and implementation is authorized, run `/aif-implement @.ai-factory/plans/v2-01-v1-compatibility-foundation/index.md` on `main`. Run `/aif-verify` on `main` and select `.ai-factory/plans/v2-01-v1-compatibility-foundation/index.md` explicitly when asked which plan to verify.
