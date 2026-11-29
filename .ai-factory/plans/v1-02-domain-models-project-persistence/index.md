<!-- aif:plan-mode:ultra -->
# Ultra Implementation Plan: v1-02-domain-models-project-persistence

Artifact ID: `v1-02-domain-models-project-persistence`  
Milestone ID: `v1-02`  
Depends on: [`v1-01-project-foundation-architecture`](../v1-01-project-foundation-architecture/index.md)  
Mode: ultra  
Branch: main  
Created: 2026-11-29

## Original Request
v1-02-domain-models-project-persistence

MANDATORY PLAN ID AND GIT POLICY:
- Exact canonical plan slug/stem: v1-02-domain-models-project-persistence
- Required plan output: .ai-factory/plans/v1-02-domain-models-project-persistence/index.md
- Use this exact slug as the plan artifact name. It must begin with v1-02-; do not prepend feature-, fix-, a branch name, sequential digits, or any other prefix.
- Read and honor `.ai-factory/config.yaml`: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`. If those values do not match, report the blocker rather than creating a differently named artifact.
- Stay on the existing `main` branch for planning, code changes, verification and commits. Never create or switch to a feature branch or worktree; do not propose a PR/merge workflow. Do not use `--parallel`. Do not implicitly push.
- Preserve the exact slug in the plan heading, artifact ID, phase references, acceptance criteria and follow-up instructions.
- This invocation creates a PLAN only: no application code changes yet.

Create an implementation-ready ULTRA plan for NemuGraph domain models and project persistence. Preserve ID v1-02. Depends on v1-01. Inspect existing code before selecting exact paths or symbols.

Design versioned Pydantic v2 models for Project, Chapter, Scene, NarrativeBeat, Page, Panel, Dialogue, SFX, Character, AppearanceVariant, Location, SpatialState, CameraDirection, ReadingOrder, LayoutGeometry, ReferenceAsset, ConceptBrief, ConceptAsset, DesignVariant, DesignApproval, VisualBibleEntry, RenderArtifact, PageArtifact, Revision and ReviewDecision.

Requirements:
1. Stable project/chapter/page/panel IDs and source provenance; explicit Japanese RTL panel reading order.
2. Separate narrative intent, camera direction, page geometry, visual prompts, generated media and artist edits.
3. JSON `storyboard.json` as canonical narrative/layout document with schema versioning, migration policy, round-trip persistence and stable serialization.
4. Character/location Markdown and style/concept briefs as optional editable sources, normalized into structured data. Provide visual-bible entity/version/status contracts needed by v1-07.
5. Asset manifests: relative workspace-safe paths, content hashes, versions, rendering parameters and provenance.
6. External editor mapping: page ID to `.ora` export and `.kra` document; panel ID to explicit tagged layer/group association. Mapping is a sidecar manifest, not an assumption that layer names are IDs.
7. Track manual artwork ownership and revision identifiers so generated drafts cannot overwrite artist layers.
8. Atomic writes, corruption handling, reference validation, file locking or revision checks where justified.
9. Example 2-page project and offline validation tests including invalid references, migrations, layout direction and mapping conflicts.

Do not put binary images, large page documents, or Krita SDK types in LangGraph state or domain objects. No ORM unless repository evidence warrants it. Acceptance: deterministic round trips, safe persistence, backwards-compatible schema policy, stable entity references and fixture tests. Provide detailed phased contracts and verification.

## Settings

- Testing: yes — offline pytest with sockets blocked, historical fixture plus a new two-page example.
- Logging: verbose — structured DEBUG at storage boundaries; keep the application’s default INFO and redact all document content and paths.
- Docs: yes — mandatory `/aif-docs` checkpoint in implementation (Task 9).
- Git: existing `main` only; `.ai-factory/config.yaml` has `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`, and `workflow.plan_id_format: slug`. No branch switching, worktrees, implicit push, or automatic implementation. Verify on `main` using the project's normal verification mode and the explicit task gates.

## Repository Baseline

`v1-01` is implemented on `main`. The standalone Python Core already provides `Storyboard` v1, workspace ownership conventions, immutable artifact staging, SQLite head/CAS publication, and a metadata-only LangGraph status flow. `tests/fixtures/example-project/` contains v1 JSON input; no prebuilt revision DB exists. `docs/architecture.md` and `docs/krita-contract.md` document ownership and boundaries. There is no configured AI Factory roadmap/research artifact, nor an implemented renderer, composer, server, editor plugin or ORM.

## Requirements Reconciliation

Authority: the Original Request governs scope and Git policy; `.ai-factory/config.yaml` agrees. Preserve `v1-01` data and supported caller behavior using the checked-in code/tests as compatibility evidence and architecture/editor docs as boundary contracts. The current documented replay wording in `docs/architecture.md` is potentially ambiguous about the supplied expected head; `tests/test_revisions.py` explicitly allows committed replay against a later head. Task 8 preserves that behavior and Task 9 clarifies it.

| Supported combination or invariant | Source | Verification |
|---|---|---|
| New draft may have no geometry. Partial geometry requires a canvas; full or partial layout reads in the explicit RTL order regardless of array or z-order. Wrong scope, permutation, direction or bounds is invalid. | Original Request 1–2, 9; architecture composition invariants | Tasks 1–2 domain cases and Task 9 two-page sequence round trip. |
| Valid v1 bytes read and migrate in memory; valid v2 canonical bytes round-trip. Read-only inspection never initializes state. Unknown versions, malformed documents, wrong pairing, and missing, non-regular or tampered committed sidecars fail without rewriting or selecting an older head. | Original Request 3, 8–9; v1 fixture and store | Tasks 3, 7, 9 codec, read-only open and independent historical DB tests. |
| Structured-only metadata is valid. Explicit Markdown import binds the normalized record to the exact source bytes; mismatched text or drift before publication is rejected. A later import appends a version and leaves prior snapshots readable. Generated provenance pins exact visual-bible and asset versions. | Original Request 1, 4–5 | Tasks 4–5 and 8–9 normalization, provenance and edit/reopen tests. |
| A draft may have no map or an ORA-only map. Artist registration or save attestation requires a safe `.kra`; protected layer/group identity and parent binding persist. Generated refresh can change ORA but cannot change working metadata or write the file. | Original Request 6–8; Krita contract | Tasks 6, 8–9 mapping conflict, save attestation and sentinel tests. |
| No head + expected `None` can publish; matching existing head advances once; stale head cannot publish; equal committed replay succeeds; unequal replay conflicts; partial files are invisible and can be reused only by an identical retry against the same head. | Original Request 3, 5, 7–8; v1 CAS/replay tests | Tasks 7–9 two-writer, rollback, corruption, replay and reopening tests. |

## Architecture and Decisions

- `storyboard/revisions/<revision_id>/storyboard.json` is the sole canonical narrative/layout document for a published revision. V2 `Project` includes the project ID, chapters, scenes/beats and pages/panels; no media bytes, prompts, file locators or editor bindings. `project.json` v1 remains the descriptor.
- Revision v2 `manifest.json` binds the exact storyboard, `assets.json`, and `editor-map.json` bytes by digest and owns reviews and origin. Sidecars each begin at schema v1. `assets.json` holds normalized source provenance, visual-bible catalog and immutable asset references; `editor-map.json` holds separately tagged ORA and working-document associations. SQLite `user_version=1` remains the sole publication/head authority.
- Managed generated outputs keep the existing path policy; new reference/concept blobs are immutable under `.nemu/assets/`. External `.kra` files belong to the artist; Core never writes or parses them. Payloads, prompts and editor objects never enter LangGraph state; the status graph remains IDs and counts only.
- Storage reuses the current repository, ports, and SQL CAS. Retain v1 decoders and bytes; a new v2 revision is an explicit migration boundary, not a rewrite. Keep IO, providers, layout/composition and editor code at their existing boundaries.

## Phase Index

1. [v1-02-domain-models-project-persistence Phase 1: Creative schema and compatibility codec](phase-01-creative-schema.md) — Tasks 1–3
2. [v1-02-domain-models-project-persistence Phase 2: Visual bible, assets, and editor ownership](phase-02-sidecar-contracts.md) — Tasks 4–6
3. [v1-02-domain-models-project-persistence Phase 3: Revision publication and offline acceptance](phase-03-publication-and-fixtures.md) — Tasks 7–9

## Cross-Phase Dependencies

- `v1-02-domain-models-project-persistence` Task 4 depends on Tasks 1–3 for stable IDs, provenance, typed creative refs and strict JSON helpers.
- `v1-02-domain-models-project-persistence` Task 7 depends on Tasks 3, 5 and 6 for version dispatch, canonical bytes, sidecar schema and mappings.
- `v1-02-domain-models-project-persistence` Task 8 depends on Tasks 3–7 for pre-serialization validation, Markdown normalization, verifier, editor transitions, and revision bundle/read contracts.
- `v1-02-domain-models-project-persistence` Task 9 depends on Task 8 to exercise normal publication, compatibility and failure paths.

## Tasks

### Phase 1: Creative schema and compatibility codec
- [x] Task 1: Define stable creative entities ([details](phase-01-creative-schema.md#task-1-define-stable-creative-entities))
- [x] Task 2: Specify explicit Japanese page reading order ([details](phase-01-creative-schema.md#task-2-specify-explicit-japanese-page-reading-order)) (depends on 1)
- [x] Task 3: Define deterministic versioned JSON and v1 migration ([details](phase-01-creative-schema.md#task-3-define-deterministic-versioned-json-and-v1-migration)) (depends on 1, 2)

### Phase 2: Visual bible, assets, and editor ownership
- [x] Task 4: Define the visual bible and normalize editable sources ([details](phase-02-sidecar-contracts.md#task-4-define-the-visual-bible-and-normalize-editable-sources)) (depends on 1, 2, 3)
- [x] Task 5: Specify immutable artifact metadata and safe paths ([details](phase-02-sidecar-contracts.md#task-5-specify-immutable-artifact-metadata-and-safe-paths)) (depends on 4)
- [x] Task 6: Define tagged editor mappings and ownership transitions ([details](phase-02-sidecar-contracts.md#task-6-define-tagged-editor-mappings-and-ownership-transitions)) (depends on 5)

### Phase 3: Revision publication and offline acceptance
- [x] Task 7: Define revision bundles and compatibility reads ([details](phase-03-publication-and-fixtures.md#task-7-define-revision-bundles-and-compatibility-reads)) (depends on 3, 5, 6)
- [x] Task 8: Publish snapshots through the existing revision check ([details](phase-03-publication-and-fixtures.md#task-8-publish-snapshots-through-the-existing-revision-check)) (depends on 3, 4, 5, 6, 7)
- [x] Task 9: Prove two-page and historical workspace flows ([details](phase-03-publication-and-fixtures.md#task-9-prove-two-page-and-historical-workspace-flows)) (depends on 8)

## Commit Plan

Local implementation checkpoints on existing `main`, after each phase passes. Stage only files belonging to `v1-02-domain-models-project-persistence`.

- **Commit 1** (Tasks 1–3): `feat(domain): define versioned manga storyboards and legacy migration`
- **Commit 2** (Tasks 4–6): `feat(domain): track visual bible assets and editor ownership`
- **Commit 3** (Tasks 7–9): `feat(storage): publish validated project bundles atomically`

## Definition of Done

- `v1-02-domain-models-project-persistence`: old snapshots, IDs, ordering and digests survive deterministic migration; checked-in two-page v2 input publishes and reloads byte-for-byte, with Japanese RTL independent of drawing order.
- `v1-02-domain-models-project-persistence`: missing/invalid references and unsafe paths or mapping conflicts cannot advance head; stale, concurrent, replay and partial-write paths pass; generated refreshes leave tagged artist targets and working `.kra` bytes untouched.
- `v1-02-domain-models-project-persistence`: visual-bible version/status metadata can be consumed by `v1-07`; full offline test suite, Ruff, mypy, and docs checkpoint pass. No new provider/editor runtime or ORM dependency.

## Follow-up

When implementation is requested, use `/aif-implement @.ai-factory/plans/v1-02-domain-models-project-persistence/index.md` on `main`. Read this index and each linked phase before executing its tasks. Record progress only here. Verify `v1-02-domain-models-project-persistence` on `main` using Phase 3 and the Definition of Done; keep commits local.
