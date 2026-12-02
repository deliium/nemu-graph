<!-- aif:plan-mode:ultra -->
# Ultra Implementation Plan: v1-11-layered-page-composition-export

Mode: ultra
Artifact ID: `v1-11-layered-page-composition-export`
Milestone ID: `v1-11`
Branch: `main`
Created: 2026-12-01

## Original Request
v1-11-layered-page-composition-export


MANDATORY PLAN ID AND GIT POLICY:
- Exact canonical plan slug/stem: v1-11-layered-page-composition-export
- Required plan output: .ai-factory/plans/v1-11-layered-page-composition-export/index.md
- Use this exact slug as the plan artifact name. It must begin with v1-11-; do not prepend feature-, fix-, a branch name, sequential digits, or any other prefix.
- Read and honor `.ai-factory/config.yaml`: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`. If those values do not match, report the blocker rather than creating a differently named artifact.
- Stay on the existing `main` branch for planning, code changes, verification and commits. Never create or switch to a feature branch or worktree; do not propose a PR/merge workflow. Do not use `--parallel`. Do not implicitly push.
- Preserve the exact slug in the plan heading, artifact ID, phase references, acceptance criteria and follow-up instructions.
- This invocation creates a PLAN only: no application code changes yet.

Plan layer-aware page composition and export for NemuGraph. Preserve ID v1-11. Depends on v1-02, v1-09, v1-10.

Consume approved Visual Bible references when applicable, without embedding them in page geometry. Assemble deterministic page geometry with generated draft layers, structural guides, panel borders, balloons, SFX and author edits as separate logical components. Produce PNG/PDF preview exports and layered OpenRaster `.ora` documents for import into Krita. Include `stack.xml` metadata and PNG layer assets according to the OpenRaster specification.

Keep source dialogue/SFX in JSON, even if their initial ORA rendering is rasterized; do not promise native-editable text layers in Krita until verified. Use sidecar mapping of page/panel/role/revision to ORA layer names/IDs, and plan migration to `.kra` documents managed by the later Krita plugin.

Do not directly alter `.kra` files from the backend. Preview and layered export must preserve panel IDs, RTL order and user-owned overlay separation. Acceptance: Krita can open fixture ORA with expected layer groups; PNG/PDF outputs match, exports are deterministic, malformed layers are reported and single-page re-export does not touch other pages.

## Settings

- Testing: yes
- Logging: verbose, using the existing allowlist and fixed events.
- Docs: yes; mandatory `/aif-docs` checkpoint during implementation.
- Verification: normal, with offline/static checks and a real fixture open in Krita.
- Git: `workflow.plan_id_format: slug`, `git.enabled: true`, `git.base_branch: main`, `git.create_branches: false`, `git.skip_push_after_commit: true`. Stay on the existing `main` and stop on branch or mandatory config drift.

## Roadmap Linkage

Milestone: "none"
Rationale: `.ai-factory/ROADMAP.md` calls this area `v1-06 Composition and Export` and assigns different meanings to `v1-09` and rendering. The request and the named predecessor plans establish the exact `v1-11` identity and dependencies; do not overwrite, rename or mark any differently numbered roadmap item.

## Requirements Reconciliation

Authority: Original Request fixes identity, scope and acceptance; named predecessor contracts govern source and ownership semantics; `.ai-factory/RULES.md` governs dependency and persistence boundaries. The [OpenRaster file layout](https://www.openraster.org/baseline/file-layout-spec.html) and [layer stack](https://www.openraster.org/baseline/layer-stack-spec.html) govern the wire format.

| Case | Accepted behavior and persisted result | Source and relationship | Verification |
|---|---|---|---|
| A — Structural page with no selected draft or approval | Exact published structural page and seeded text; compare the reconstructed input fingerprint and the pinned candidate before using stored geometry. Absence of art or applicable approval is valid. | Original Request; `docs/structural-nemu.md` — Geometry and validation refine inputs. | Existing RTL fixtures with and without text, and validly hashed envelopes containing a wrong input fingerprint or layout. |
| B — Applicable approved references and optional draft | Verify that each selected design pin names the active entry, approval, exact variant and media in the pinned visual revision. Record identity outside geometry. An explicitly selected draft must be a published exact panel/structural match and fit the page read budget. | Original Request agrees with `docs/project-format.md` — approved pins and `docs/comfyui-rendering.md` — What is rendered. | Mixed and superseded approvals, historical head, wrong preset, corrupt/unpublished draft and bounded single-read cases. |
| C — Author overlay absent or explicit | Read a user-selected, digest-pinned page/panel PNG snapshot. Write a separate author-owned group/layer occurrence and record owner and source identity; source and working document stay untouched. No implicit `.kra` discovery. | Original Request; `docs/project-format.md` — generated-only ORA bindings apply to the creative editor map, which this derived sidecar does not update. | Layer toggling, no-overlay path, digest and bounds failures, stable working bytes. |
| D — Dialogue, caption and SFX | Rasterize verified reservations with a pinned font and the stored left/right anchor, preserving character sequence and verbatim source/digest/IDs in JSON. Missing or unfit drawable text is an error. | Original Request; `docs/structural-nemu.md` — coverage and source positions; `composition.structural_svg` — text anchors. | The real compact CLI fixture covers no text on page 1, caption on page 2 and SFX plus Japanese dialogue on page 3; a raster test covers the left anchor too. |
| E — All pages vs. one selected page | All outputs are per page. Selected/all runs share identical members for the same page inputs. A single-page run does not resolve sibling optional assets or alter sibling outputs. | Original Request; structural manifest/order contract refines selection. | Compare selected/all common members; re-export with an invalid sibling overlay/draft and prove its optional reads were skipped. The all-page run fails for those invalid inputs. |
| F — Malformed or misbound layers | Explicitly bad input fails with bounded fixed-code diagnostics; corrupted sealed upstream/output data fails closed. No visible manifest for a failed request. | Original Request; `.ai-factory/RULES.md`; `docs/project-format.md` — publication rules. | Bad decode, dimensions, font, identity and digest; interrupted and concurrent publish tests. |
| G — ORA, PNG and PDF | One canonical flatten drives the three visible outputs. ORA keeps separate leaves/groups and sidecar IDs. A later explicit plugin import may create a working `.kra` with host-side tags after verification. | Original Request and OpenRaster baseline; `docs/krita-contract.md` — future client, manifest API and editor ownership. | Independent ZIP/XML/PDF checks, exact PNG/PDF samples, recorded open and layer inspection in a compatible Krita build. |

## Architecture and Decisions

- Add offline `nemu page-export` over the immutable v1-09 layout and verified direction/StoryPlan ledger; optional v1-10 drafts are local sealed-published reads. Reuse trim geometry and RTL order unchanged. No scheduler, creative revision, provider dispatch or editor automation.
- Keep pure typed contracts in `domain/`, raster assembly in `composition/`, byte encoders in `export/`, and filesystem/SQLite access in `repositories/`. `transport/` wires implementations; the CLI uses only the `transport.workflow_runtime` facade for assembly/DTOs.
- Use a pinned font and supported offline encoder build for byte determinism. Publish ORA, PNG/PDF (one per page), source-text JSON and the layer map with manifest-last visibility. An explicit subset request and an all-page request share identical members for their common unchanged page.
- Ship a derived export, distinct from v1-02 catalog and `editor-map.json`. Structural IDs and render draft IDs are not catalog IDs. Future revision/API adoption requires a verified identity bridge; a later plugin owns explicit `.kra` import/save and working tags. Native editable text is not a deliverable.
- The compact SFX fixture was reproduced during planning. Krita 6.0.5 reports its version under `xvfb-run`, but a scratch headless export timed out. Actual import and group inspection in an interactive editor, and PDF comparisons, are still acceptance gates.

## External Dependencies

| ID | Authoritative predecessor plan | Consumed contract |
|---|---|---|
| `v1-02` | [Domain Models and Project Persistence](../v1-02-domain-models-project-persistence/index.md) | Pinned verified revisions, asset provenance, and artist/editor ownership. |
| `v1-09` | [Structural Nemu Layout](../v1-09-structural-nemu-layout/index.md) | Published geometry, stable panel IDs and RTL, text reservations and source ledger. |
| `v1-10` | [ComfyUI Render Backend](../v1-10-comfyui-render-backend/index.md) | Published draft journal, verified media, approval pins and structural source binding; no live renderer dependency. |

## Phase Index

1. [v1-11-layered-page-composition-export — Phase 1: Pinned inputs and layer contracts](phase-01-pinned-inputs.md) — Tasks 1–2
2. [v1-11-layered-page-composition-export — Phase 2: Deterministic composition and document encoders](phase-02-raster-and-formats.md) — Tasks 3–4
3. [v1-11-layered-page-composition-export — Phase 3: Page-scoped publication and editor acceptance](phase-03-publication-and-acceptance.md) — Tasks 5–6

## Cross-Phase Dependencies

- Task 2 depends on Task 1 for the exact page, visual revision, layer keys and normalized selectors.
- Task 3 depends on Tasks 1 and 2 for verified geometry, text and optional image bytes.
- Task 4 depends on Task 3 for the ordered raster tree and shared composite.
- Task 5 depends on Tasks 1–4 for typed provenance and finished member bytes.
- Task 6 depends on Task 5 for the complete offline export and manifest entrypoint.

## Tasks

### Phase 1: Pinned inputs and layer contracts

- [x] Task 1: Pin page geometry and source text ([details](phase-01-pinned-inputs.md#task-1-pin-page-geometry-and-source-text))
- [x] Task 2: Resolve selected drafts and author overlays ([details](phase-01-pinned-inputs.md#task-2-resolve-selected-drafts-and-author-overlays)) (depends on 1)

### Phase 2: Deterministic composition and document encoders

- [x] Task 3: Render logical layers and flatten once ([details](phase-02-raster-and-formats.md#task-3-render-logical-layers-and-flatten-once)) (depends on 1, 2)
- [x] Task 4: Encode OpenRaster and matching previews ([details](phase-02-raster-and-formats.md#task-4-encode-openraster-and-matching-previews)) (depends on 3)

### Phase 3: Page-scoped publication and editor acceptance

- [x] Task 5: Publish immutable per-page packages ([details](phase-03-publication-and-acceptance.md#task-5-publish-immutable-per-page-packages)) (depends on 1, 2, 3, 4)
- [ ] Task 6: Expose the command and verify editor import ([details](phase-03-publication-and-acceptance.md#task-6-expose-the-command-and-verify-editor-import)) (depends on 5)

## Commit Plan

- **Commit 1** (after Tasks 1–3): `feat(composition): assemble pinned page layers and source lettering`
- **Commit 2** (after Tasks 4–6): `feat(export): publish deterministic page previews and OpenRaster`

Both checkpoints are for authorized local commits on the existing `main`.

## Definition of Done

- `v1-11-layered-page-composition-export` preserves panel IDs and RTL sequence with applicable verified Visual Bible provenance outside geometry, separate author snapshots, and exact dialogue/SFX in JSON.
- `v1-11-layered-page-composition-export` produces independently verified `stack.xml`, PNG layer assets and stable sidecar IDs; the exact fixture opens in Krita with expected groups and separate visible author content and hidden guides. Record the editor version and inspection.
- `v1-11-layered-page-composition-export` yields byte-identical repeats on the same encoder build, exact PNG/ORA merged bytes and equivalent PDF samples/orientation. Malformed layers are diagnosed and a single-page re-export leaves sibling exports, previous manifests, creative data and `.kra` files unchanged.
- `v1-11-layered-page-composition-export` passes the offline/static gates and mandatory docs checkpoint; the later plugin migration is documented with artist ownership and no native editable text claim.

## Follow-up

When implementation is requested, run `/aif-implement @.ai-factory/plans/v1-11-layered-page-composition-export/index.md` on the existing `main`. Read the three `v1-11-layered-page-composition-export` phases in order and update progress only in this index. Use Phase 3 acceptance and verification before declaring the plan complete.
