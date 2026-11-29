<!-- aif:plan-mode:ultra -->
# Ultra Implementation Plan: v1-01-project-foundation-architecture

Artifact ID: `v1-01-project-foundation-architecture`  
Milestone ID: `v1-01`  
Mode: ultra  
Branch: main  
Created: 2026-11-29

## Original Request
v1-01-project-foundation-architecture


MANDATORY PLAN ID AND GIT POLICY:
- Exact canonical plan slug/stem: v1-01-project-foundation-architecture
- Required plan output: .ai-factory/plans/v1-01-project-foundation-architecture/index.md
- Use this exact slug as the plan artifact name. It must begin with v1-01-; do not prepend feature-, fix-, a branch name, sequential digits, or any other prefix.
- Read and honor `.ai-factory/config.yaml`: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`. If those values do not match, report the blocker rather than creating a differently named artifact.
- Stay on the existing `main` branch for planning, code changes, verification and commits. Never create or switch to a feature branch or worktree; do not propose a PR/merge workflow. Do not use `--parallel`. Do not implicitly push.
- Preserve the exact slug in the plan heading, artifact ID, phase references, acceptance criteria and follow-up instructions.
- This invocation creates a PLAN only: no application code changes yet.

Create an implementation-ready ULTRA plan for the foundation of NemuGraph, a local-first AI-assisted manga nemu (storyboard) harness. Preserve ID v1-01 in the plan title and task references. Inspect the actual repository first and adapt proposed paths to existing conventions.

Architecture: standalone Python 3.12+ Core, LangGraph orchestration, Pydantic v2 schemas, JSON project assets, SQLite local persistence, replaceable DeepSeek API adapter, optional ComfyUI adapter, deterministic SVG/OpenRaster composition, and a separate future Krita Python plugin communicating over a localhost API. Krita is the main editor; do not build a custom canvas UI.

Plan:
1. Package layout with clear boundaries: domain, repositories, workflows, services, generation, layout, composition, export, transport, CLI, integrations.
2. Python build/test tooling, typed settings, environment/example config, structured logging, error classes, and offline test fixtures.
3. CLI skeleton `nemu` with help/version/config-check commands.
4. Workspace convention for scripts, knowledge, Visual Bible and concept assets, storyboard JSON, renders, layered pages, exported pages, and Krita working files.
5. Ports/protocols for LLMProvider, RenderBackend, ProjectStore, ArtifactStore and revision transactions. Keep Krita SDK imports outside Core.
6. Define canonical data ownership: storyboard JSON for creative structure; sidecar manifests for asset/revision IDs; artist-created `.kra` files for manual edits.
7. Write an architecture ADR covering LangGraph process separation, incremental revisions, local security and provider substitution.
8. Establish version compatibility and a narrow integration contract for later Krita support without implementing it now.

Constraints: avoid overengineering, ORM, cloud infrastructure, frontend, agent swarm, model downloads, and AI requests in tests. Planning only: do not implement code in this command.

Acceptance: repository installs, CLI is invocable, configuration validates, offline pytest succeeds, and module boundaries/documented dependencies are unambiguous. Build an ultra phase bundle with exact integration points, tests, and verification commands.

## Settings

- Testing: yes — pytest with sockets disabled, local fixture data and mocked provider transport.
- Logging: verbose — include structured DEBUG diagnostics; application default INFO, opt-in DEBUG.
- Docs: yes — mandatory docs checkpoint; ADR and future contract are implementation deliverables.
- Git: enabled on existing `main`; base `main`, branch creation disabled, identifier format `slug`. No branch changes, worktrees, or implicit push. Planning is limited to this bundle.

## Repository Baseline

At planning time, `git ls-files` listed only `LICENSE`. The worktree also contains untracked AI Factory/agent/editor setup, including `.ai-factory/config.yaml`, but no runtime Python files, project assets, docs, roadmap, research, or existing test conventions. The plan preserves `LICENSE` and the local setup, uses the configured `docs/` directory for future docs, and introduces a standard `src/nemu_graph/` layout. There are no prior application data or compatibility migrations.

## Requirements Reconciliation

Authority: the Original Request governs product scope and git policy. `.ai-factory/config.yaml` agrees on identifier and git settings and supplies plan preferences and doc paths; it is separate from runtime `.env` configuration. No repository architecture or roadmap supersedes the request. The filenames, minimal active adapter, storage mechanism, and version targets below are implementation choices for this foundation.

| Decision / supported combination | Source | Observable evidence |
|---|---|---|
| No credentials/backends configured: valid default settings; no provider instance, request, workspace or DB created by CLI. Explicit `.env.example` has the same defaults; environment overrides only when supplied. | Original Request 2–3, Acceptance | Tasks 2–3 settings and installed-CLI tests. |
| DeepSeek selected with valid settings: local validation passes, factory builds without a request; only calling its port sends one request. Missing key/bad URL: config fails without constructing an adapter. ComfyUI selection is rejected until its optional adapter exists. No settings path implicitly enables a provider. | Architecture, Original Request 2, 5, Constraints | Tasks 2–3 configuration, stderr redaction and in-process socket-guard tests; Task 7 mock-transport tests. |
| Empty project: no head and graph status count 0. Initial commit uses expected head `None`; advancing requires matching head, produces one immutable snapshot, and preserves the previous one. Stale writer leaves head unchanged. Equivalent committed replay returns the prior result. If a failure leaves a manifest without a committed row, the revision is invisible; only the same payload can finish it, and only while the expected head still matches. | Original Request 4–7 | Tasks 4–6 and 8 use the checked-in `tests/fixtures/example-project/{project,storyboard}.json` introduced by the plan; test IDs, contention between independent writers, reopen and failure injection. |
| Generated files use kind-scoped IDs and checksums; `.kra` edits stay in Krita. The future client receives the selected project and revision IDs out of band. The API lists no entries for a revision with no layers, and a compatible authorized client can explicitly fetch published layers by ID. Mismatched API major prevents import. | Original Request 4, 6–8 | Tasks 5–6 sentinel and manifest tests; Task 9 review of handoff, route, error and version contracts. There is no live endpoint in this milestone. |

## Architecture and Decisions

- Implement the smallest executable vertical slice: installable CLI, typed config, JSON and SQLite local storage, read-only LangGraph project status, and a mock-tested, replaceable DeepSeek adapter. CLI validation is independent of workflow/provider invocation.
- Creative structure is in `storyboard.json`; sidecars hold project/asset/revision identity and checksums; SQLite holds publication and head state; `.kra` holds manual edits. Publish each revision as a full immutable creative snapshot and reuse unchanged asset refs. The optimistic head update is the publication point. See [v1-01-project-foundation-architecture Phase 2](phase-02-workspace-revisions.md).
- Deterministic layout/SVG/OpenRaster composition and export have reserved package boundaries, documented invariants, and artifact paths. Implementing a layout/composer, renderer, exporter, ComfyUI adapter, or localhost server is later work. The future Krita plugin is a separate process-side client using a narrow localhost protocol; no custom canvas, GUI SDK imports, or plugin code in Core.
- Use Python 3.12+ and verify 3.12/3.13, Pydantic v2, LangGraph v1, stdlib SQLite, and HTTPX for the provider adapter. API major, JSON versions, SQLite schema version and distribution version are independent.

Import allowlist for project-local imports: same boundary, root package metadata, and `errors`/`logging` are allowed from runtime modules. `errors`, `logging` and `settings` may not import feature packages; `settings` can import `errors`. Imports not listed below are forbidden. Dependency tests apply this table to written imports (including imports under `TYPE_CHECKING`); no dynamic cross-boundary imports. LangGraph belongs in `workflows`, HTTPX in provider `integrations`, SQLite in `repositories`, and Pydantic schemas/settings stay at typed data boundaries.

| Boundary under `src/nemu_graph/` | Additional allowed inbound dependencies it can import | Responsibility |
|---|---|---|
| `domain` | None | Creative and revision schemas, no IO |
| `generation` | `domain` | Provider-neutral request/results |
| `services` | `domain`, `generation` | Ports and reusable project use cases |
| `repositories` | `domain`, `services.ports` | Filesystem, SQLite, and revision implementation |
| `workflows` | `domain`, `services` | Core-owned orchestration |
| `layout` | `domain` | Future pure page geometry |
| `composition` | `domain`, `layout` | Future deterministic assembly |
| `export` | `domain`, `composition` | Future output conversion |
| `integrations` | `domain`, `generation`, `services.ports`, `settings` | Replaceable external provider adapters |
| `transport` | `settings`, `domain`, `services`, `workflows`, `repositories`, `integrations` | Future local API and dependency assembly |
| `cli.py`, `__main__.py` | `settings`, `cli` (module entry point only) | Installed entry points for this milestone |

## Phase Index

1. [v1-01-project-foundation-architecture Phase 1: Installable Core and offline CLI](phase-01-installable-core.md) — Tasks 1–3
2. [v1-01-project-foundation-architecture Phase 2: Workspace ownership and revision storage](phase-02-workspace-revisions.md) — Tasks 4–6
3. [v1-01-project-foundation-architecture Phase 3: Orchestration, provider boundaries, and editor handoff](phase-03-boundaries-and-handoff.md) — Tasks 7–9

## Cross-Phase Dependencies

- `v1-01-project-foundation-architecture` Task 4 depends on Tasks 1–2 for package/runtime dependencies, offline test guard, and shared typed errors.
- `v1-01-project-foundation-architecture` Task 7 depends on Tasks 2 and 6 for validated provider settings and the shared ports module.
- `v1-01-project-foundation-architecture` Task 8 depends on Task 6 for the storage contract and publishable fixture; it does not use Task 7's provider.
- `v1-01-project-foundation-architecture` Task 9 depends on Tasks 3, 5, 6, 7 and 8 for installable CLI and actual boundaries to verify and document.

## Tasks

### Phase 1: Installable Core and offline CLI
- [x] Task 1: Establish package and offline tooling ([v1-01 details](phase-01-installable-core.md#task-1-establish-package-and-offline-tooling))
- [x] Task 2: Define typed settings and structured errors ([v1-01 details](phase-01-installable-core.md#task-2-define-typed-settings-and-structured-errors)) (depends on 1)
- [x] Task 3: Expose the nemu entry point ([v1-01 details](phase-01-installable-core.md#task-3-expose-the-nemu-entry-point)) (depends on 1, 2)

### Phase 2: Workspace ownership and revision storage
- [x] Task 4: Specify canonical JSON and IDs ([v1-01 details](phase-02-workspace-revisions.md#task-4-specify-canonical-json-and-ids)) (depends on 1, 2)
- [x] Task 5: Establish workspace paths and artifact storage ([v1-01 details](phase-02-workspace-revisions.md#task-5-establish-workspace-paths-and-artifact-storage)) (depends on 4)
- [x] Task 6: Publish revisions through typed storage ports ([v1-01 details](phase-02-workspace-revisions.md#task-6-publish-revisions-through-typed-storage-ports)) (depends on 4, 5)

### Phase 3: Orchestration, provider boundaries, and editor handoff
- [x] Task 7: Define replaceable providers ([v1-01 details](phase-03-boundaries-and-handoff.md#task-7-define-replaceable-providers)) (depends on 2, 6)
- [x] Task 8: Prove the standalone LangGraph boundary ([v1-01 details](phase-03-boundaries-and-handoff.md#task-8-prove-the-standalone-langgraph-boundary)) (depends on 6)
- [x] Task 9: Record architecture and future editor compatibility ([v1-01 details](phase-03-boundaries-and-handoff.md#task-9-record-architecture-and-future-editor-compatibility)) (depends on 3, 5, 6, 7, 8)

## Commit Plan

Local checkpoints on existing `main` in the later implementation session, after the corresponding phase verification. Stage only files belonging to this plan.

- **Commit 1** (Tasks 1–3): `feat(core): scaffold offline Python CLI and configuration`
- **Commit 2** (Tasks 4–6): `feat(storage): publish versioned local project revisions`
- **Commit 3** (Tasks 7–9): `feat(core): define provider, orchestration and editor boundaries`

## Definition of Done

- `v1-01-project-foundation-architecture`: a clean Python 3.12 editable install and isolated wheel install succeed; `nemu --help`, `nemu --version`, `nemu config-check --env-file .env.example`, and the module help entry point work. Invalid settings fail with exit 2 and no secret disclosure.
- `v1-01-project-foundation-architecture`: offline `python -m pytest -q` succeeds on 3.12 and 3.13, including the example-backed workspaces and LangGraph flow, checked revision race/retry outcomes, and no `.kra` ownership changes. Ruff lint/format and mypy commands from Phase 3 pass.
- `v1-01-project-foundation-architecture`: import-boundary tests enforce dependency direction; README, architecture docs, ADR and future localhost/Krita contract agree with the implementation. No runtime dependency on Krita, ComfyUI, or a live AI endpoint.

## Follow-up

For implementation, run `/aif-implement @.ai-factory/plans/v1-01-project-foundation-architecture/index.md` on the existing `main`. Read this entrypoint, then each linked phase before its tasks. Use only this index as the progress ledger. After implementation, verify `v1-01-project-foundation-architecture` on `main` using the Phase 3 commands and the Definition of Done; keep commits local.
