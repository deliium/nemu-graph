# Phase 2: Build, revise and export — v1-14-end-to-end-mvp

Plan: [v1-14-end-to-end-mvp](index.md)  
Tasks: 4–6  
Depends on: Phase 1 / Tasks 1–3

## Objective

Build deterministic RTL pages and optional drafts; review one panel change and export it alongside protected artist overlays with no sibling recomputation.

## Current-Code Evidence

| Path | Symbols / contract |
|---|---|
| `src/nemu_graph/transport/workflow_runtime.py` | `export_structural_nemu`, `load_structural_inputs`, existing review assembly and export re-exports. |
| `src/nemu_graph/transport/render_runtime.py` | `RenderStartOptions`, `prepare_panel_render`, `render_start/resume/status`, approved-reference verification. |
| `src/nemu_graph/domain/incremental_review.py`, `src/nemu_graph/transport/review_stage_context.py` | Typed panel targets and edits, exact candidate/overlay refs, `compose_edited_preview` currently image-only. |
| `src/nemu_graph/transport/page_export_runtime.py`, `docs/page-export.md` | Verified v1-11 selection, page composition and immutable publication. |

## Files to Change

| Path | Action |
|---|---|
| `src/nemu_graph/cli.py`, `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/transport/mvp_delivery.py` | Add façade parsing/dispatch, reuse the transport services, implement accepted-candidate export assembly in the new delivery module. |
| `src/nemu_graph/transport/page_export_runtime.py`, `src/nemu_graph/transport/review_stage_context.py`, `src/nemu_graph/repositories/revision_reviews.py`, `src/nemu_graph/services/incremental_stages.py` | Persist and reopen review policy, seal effective render inputs and draft selection, and share existing verified media resolution/publication. |
| `tests/test_mvp_delivery.py` | New: build, one-panel review, accepted export and negative-path coverage. |

## Task 4: Build structural pages and optional visual drafts

### Intent
Provide one stable entry point with explicit, mutually exclusive execution modes.

### Implementation Steps
1. Add `nemu build --project-root PATH --mode structural --direction-id SHA256 [--preset manga|compact] [--log-level LEVEL]`; default `manga`, logging `WARNING` for this mode. Return existing `{manifest_id,manifest_path,page_count}`. Call `export_structural_nemu`; do not invoke settings for a renderer or write a creative revision.
2. Add `nemu build --project-root PATH --mode visual --structural-manifest-id SHA256 --page N --panel-id UUID --draft-id UUID [--recipe ID] --model CHECKPOINT --model-version LABEL --seed N --width N --height N [--regenerate-from UUID] [--env-file PATH]`. Default recipe `baseline-v1`; derive direction from the verified manifest. Return existing render DTO; exactly one panel per invocation, repeat explicitly for additional panels. Reject cross-mode flags before writes or external dispatch. Use existing render bounds, whitelist, and verified published reference pins.
3. Render stays optional and disabled by default. Never infer a “latest” draft, replace artist art, dispatch visual work during structural build, or silently use candidate art. If a newer approval makes selected pins stale, return an explicit conflict/remediation when current visual freshness is required; prior immutable artifacts remain readable and a historical exact draft remains a historical read.

### Required Interfaces and Contracts
- Page numbers are positive and membership is by stable IDs. Build never accepts an independent direction ID in visual mode: the manifest supplies it. Render IDs are explicit replay identities; differing scope or recipe with the same ID conflicts. Preserve existing draft state machine and bounded observer budget.

### Requirement Evidence
v1-07 visual freshness, v1-08 direction, v1-09 RTL layout and v1-10 verified media. Exercise no reference, approved pin, stale/wrong pin, disabled backend, and successful fake ComfyUI dispatch.

### Error Handling and Logging
Use existing structural findings and render codes; a pending render is a resumable structured result, an ambiguous dispatch is never resubmitted. DEBUG `mvp_build_selected` mode, page number and opaque IDs; INFO `mvp_build_published`, WARN prerequisites.

### Tests
Snapshot SVG and layout reading order; same bytes/digests after replay; zero provider and renderer calls on structural build. For fake render exercise wrong panel, selected approved reference, exact retry and replacement draft retaining the prior digest.

### Acceptance Criteria
`v1-14-end-to-end-mvp`: two RTL SVG pages build offline; optional visual build publishes one verified draft at a time.

### Verification
`python -m pytest -q tests/test_mvp_delivery.py tests/test_structural_svg.py tests/test_structural_layout.py tests/test_render_inputs.py tests/test_render_cli.py`

## Task 5: Expose exact panel review and resume

### Intent
Use v1-12 decisions and scoped scheduling through a stable, discoverable CLI.

### Implementation Steps
1. Add `nemu revise --project-root PATH --request-file RELATIVE_JSON [--env-file PATH]` as the façade for `workflow review-start`. The request is `RevisionReviewStartV1`: schema version 1, caller-supplied run/project/chapter/head/requester UUIDs, `target:{kind:"panel",page_id,panel_id}`, published `{kind:"published",direction_id,layout_id,export_id,preset,direction_binding}` or accepted `{kind:"accepted",accepted_revision_id,manifest_digest}` baseline, matching nullable accepted parent, bounded retry budget, and optional render pins `{recipe_id,model,model_version,seed,width,height}`. Keep other v1-12 targets on their existing contracts.
2. Add `nemu review {status,preview,decide,render,usage} --project-root PATH --run-id UUID`: `preview --candidate UUID [--member ID]`; `decide --interrupt-id ID --decision-file RELATIVE_JSON`; `render --requirement UUID`; status and usage take no additional flags. Return existing review DTOs as canonical JSON; `preview --member` writes the verified member bytes directly, regardless of format. Apply `--env-file PATH` only to mutating review commands that need provider/renderer settings (`decide`, `render`) and route through the same settings construction as their legacy aliases.
3. Add `nemu resume --project-root PATH --kind workflow|review|render --id UUID [--env-file PATH] [--script PATH] [--continuity-input PATH]`. For workflow, continue an existing non-human or already journaled transition; source/evidence flags are allowed only in workflow mode and exact bytes must match. For review call `review_continue`; for render call `render_resume`. An unanswered gate requires the existing exact approval command or `review decide`; a deferred render uses `review render`, not a fabricated approval.
4. Atomically register an additive, schema-versioned policy row keyed by review run; do not rewrite canonical v1-12 request digests. MVP `revise` stores `deferred` when render pins are supplied, otherwise `disabled` (regeneration fails with `workflow_conflict` before creating a requirement). Legacy review registration stores its explicitly selected `fixture|deferred` policy. Reopen by stored policy on decide, continue, render and API operations; do not accept an invocation-specific override. Use Task 10's compatibility rules only for runs without a policy row. Bind typed overrides and effective render pins (edit seed replaces request seed if present) to the immutable requirement and draft admission using the existing canonical render input digest; never replace the source direction/layout lineage with a prompt digest. Attach verified published media only for that requirement. Fixture trace: start from published export (round 0, actual preset required), revise with changed seed or bounded overrides, fulfill one requirement, reopen separately to inspect and approve round 1. Keep prior draft and unselected baseline bytes; no chapter-wide plan, continuity or direction call.

### Required Interfaces and Contracts
- Use `RevisionReviewDecisionV1` unchanged: bound interrupt, expected head, exact candidate/digest, stable decision UUID, and only `revise` carries an edit. A competing writer or stale decision must fail CAS. `review render` requires the pinned render configuration and backend.
- Phase 4 tests harden the underlying shared gate and attempt-replay behavior; do not reinterpret review retry limits.

### Requirement Evidence
v1-12 plan; `docs/workflow-runtime.md` §§ Targets, Invalidation and Durable decisions. Verify human wait, external wait, committed decision replay, and reselection after a conflict.

### Error Handling and Logging
Fixed codes for wrong scope, incomplete render pins, conflict and exhaustion; status must distinguish unresolved, failed, and completed. DEBUG `mvp_review_transition` with mode, run ID, round and allowlisted status only; never log edit text or addresses.

### Tests
Fake requirements/render using the real v1-12 ledger with separate service opens between registration, decision, dispatch and approval. Assert the actual effective seed/overrides reached the fake, render-disabled reviews do not create requirements, only target panel generation + owning page compose/export is invalidated, and duplicates consume no extra credit. Verify unchanged sibling receipts and stable accepted parent after rejected or stale decisions.

### Acceptance Criteria
`v1-14-end-to-end-mvp`: one panel can be revised, resumed and accepted independently; an interruption never implicitly approves a candidate.

### Verification
`python -m pytest -q tests/test_mvp_delivery.py tests/test_revision_review_cli.py tests/test_incremental_revision_render.py tests/test_incremental_review_resume.py`

## Task 6: Export base and accepted panel deliveries

### Intent
Close the gap between a sealed PNG review preview and final layered/flattened output.

### Implementation Steps
1. Add `nemu export --project-root PATH --structural-manifest-id SHA256 --inputs scripts/PATH.json [--page N] [--log-level LEVEL]` as the v1-11 façade. `LEVEL=DEBUG|INFO|WARNING|ERROR`, default `WARNING`; omission of page selects all. Return existing `{export_id,manifest_path,page_count}`. Produce per-page ORA, PNG, PDF, layer map and verbatim text; no new chapter-wide PDF format.
2. Add paired `--accepted-review-id UUID --accepted-manifest-sha256 SHA256` to the same command. The UUID is the current accepted incremental revision (`AcceptedRevisionV1.revision_id`), not the review run ID; the digest is its sealed candidate manifest digest. Verify both and the compatible original structural lineage; reject pending/rejected/stale/foreign candidates. v1-14 final export supports accepted panel regeneration over unchanged layout and its inherited overlays. Other review edit kinds keep existing v1-12 preview behavior; reject incompatible changed layouts in this export path.
3. `services/revision_dependencies.py::snapshot_payload` carries generation digests, not complete media selections. Add an optional, versioned sealed JSON member `delivery-selection` when materializing a candidate eligible for this export: pin the original structural manifest and full baseline export IDs, sealed parent candidate ID/digest if any, and canonical changed panel entries `{page_id,panel_id,requirement_id,draft_id,render_manifest_id,media_id,media_sha256}`. Build from the verified baseline and parent selection, then apply each new edit to its exact panel slot so a later approval cannot discard a previously approved sibling draft. Approval verifies the new member like other candidate members. If a historical candidate lacks the member, keep it readable; reject accepted export as unsupported rather than guessing a draft.
4. Read and verify the accepted member and its bound draft records; keep `page_export_runtime`'s target/layout/art-frame/reference checks and additionally require matching review-render receipt and media hash. Compose via v1-11 only for pages whose selected drafts changed relative to the pinned baseline; when a verified prior accepted export matches a page projection, reuse its member refs too. Scope `--page` to just that page's inputs and pixels. Source untouched drafts and protected overlays from the verified full baseline, retaining ordered IDs, attachment and digests. Compare caller inputs against original selections for untouched drafts and protected overlays; reject mismatch instead of omitting art. Require a complete original export for full-chapter accepted export. Use existing manifest-last visibility and codecs; do not relabel a preview as ORA/PDF or mutate input JSON. Add `accepted_review_id` and `accepted_manifest_sha256` to accepted-export stdout only.

### Required Interfaces and Contracts
- Reuse `PageCompositionInputV1`, compare exact structural layout hash/font/media pins and normalize ordered source text/layers. No import of editor code, no direct `.kra` reads. If a required artist overlay is unavailable or incompatible, fail closed without a successor export. Generated content stays beneath protected overlays.
- If the accepted pointer changes before publish, report conflict and no new visible manifest. Check it under the same project mutation gate; files staged during a failed attempt do not become a published export.

### Requirement Evidence
v1-11 page export and v1-12 preview/acceptance; `docs/page-export.md` layer tree, determinism and overlays. Exercise art-free export, selected drafts, selected artist overlay, accepted change, and missing/corrupt artist bytes.

### Error Handling and Logging
Keep bounded page-export findings. INFO `mvp_export_published` with counts and opaque digests; DEBUG `mvp_export_page_reused`; WARN overlay mismatch. Never include bytes, text or local paths in logs.

### Tests
Assert ORA structure/owner tags, PNG/PDF output and text identity; raster overlay unchanged, accepted panel draft changed, unrelated page members byte-identical. Apply two successive accepted reviews on different panels of the same page, select the second candidate, and verify both draft media hashes appear in its ORA while the sibling page is reused. Test missing delivery member, swapped receipt/media, repeats, corruption and current-pointer races with no new visible manifest on failure.

### Acceptance Criteria
`v1-14-end-to-end-mvp`: accepted panel output exports all three formats and preserves manual overlay and sibling content.

### Verification
`python -m pytest -q tests/test_mvp_delivery.py tests/test_page_export_cli.py tests/test_page_export_formats.py tests/test_page_export_store.py tests/test_incremental_revision_previews.py`

## Phase Risks and Mitigations
- Review previews don't carry final format guarantees; verify and compose from their sealed sources through the normal encoder.
- Existing review or render receipts can refer to stale inputs; fail closed rather than substituting a current asset.

## Phase Completion Checklist
- Tasks 4–6 satisfy acceptance and verification commands pass.
- Update progress only in [v1-14-end-to-end-mvp](index.md).
