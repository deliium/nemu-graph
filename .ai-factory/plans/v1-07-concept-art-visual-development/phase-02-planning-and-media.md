# Phase 2: Plan briefs and stage review media

Plan: [v1-07-concept-art-visual-development](index.md) · Tasks: 3–4 · Depends on: Tasks 1–2 and v1-04/v1-05.

## Objective

Create bounded, sourced briefs via the existing gateway and produce reviewable alternatives from explicit artist input or the offline fixture backend.

## Current-Code Evidence

| Path under `src/nemu_graph/` | Existing symbols |
| --- | --- |
| `services/generation_context.py`, `services/generation_gateway.py`, `generation/stages.py` | `_fit_stage_input`, `stage_spec_for_input`, `StageSpec`, `compute_cache_key`, `StructuredGenerationGateway.generate` |
| `services/workflow_effects.py`, `repositories/script_inputs.py` | `GenerationBinding`, `GenerationUnitRecord`, `StoryPlanStore`, `_read_owned_text` |
| `generation/models.py`, `services/ports.py` | `RenderRequest`, `RenderResult`, `RenderBackend.render` |
| `repositories/filesystem.py`, `repositories/workspace.py` | `put_catalog_blob`, `verify_catalog_blob`, `publish_exclusive`, `owned_path` |

## Files to Change

| Path | Action |
| --- | --- |
| `src/nemu_graph/services/concept_planning.py`, `src/nemu_graph/services/concept_media.py` | Add brief producer and media orchestrator |
| `src/nemu_graph/domain/concepts.py` | Define the IO-free seed, round-input and artist manifest records used by producer and repository |
| `src/nemu_graph/services/generation_context.py`, `src/nemu_graph/services/generation_gateway.py`, `src/nemu_graph/generation/stages.py`, `src/nemu_graph/services/workflow_effects.py` | Add the brief spec, gateway concept cache namespace and typed unit/binding rules; SQL wiring belongs to Task 5 |
| `src/nemu_graph/generation/models.py`, `src/nemu_graph/services/ports.py`, `src/nemu_graph/integrations/fixtures.py` | Define request extension and explicit offline adapters |
| `src/nemu_graph/repositories/script_inputs.py`, `src/nemu_graph/repositories/filesystem.py` | Owned input reads and deterministic catalog blob staging |
| `tests/test_concept_planning.py`, `tests/test_concept_media.py` | Offline gateway and media coverage |

## Task 3: Project sourced briefs through the gateway

### Intent

Build one narrow request per subject and round, without re-ingesting the script or letting an LLM decide facts.

### Implementation Steps

1. Read only a caller-selected relative `visual_bible/inputs/*.json` under `owned_path`, reject escapes/symlinks/nonregular files, and use bounded strict UTF-8. At start bind a verified `StoryPlanStore.get_by_id` result and a published creative revision; require same project/chapter and exact structural StoryPlan base, or an approval-only descendant whose chain is verified and whose canonical storyboard bytes are equal to that base. The binder takes a verified descendant predicate by injection; in this phase test with a fake, and Task 6 provides the real attestation lookup. Never accept arbitrary equal-storyboard revisions. This permits a second approval without rerunning narrative. Resolve catalog subject and selected references exactly in the chosen head. The original StoryPlan is the only narrative source; do not reopen Markdown.
2. `bind_concept_input(...) -> BoundConceptInput` validates selected events exist and belong to the chosen scenes, exact catalog references and approved dependency IDs, and maps subject-linked `VisualRequirement` records by exact catalog tag or explicit artist binding by requirement index and expected event IDs; no name fallback. Pass typed requirement origin `literal|catalog` and the exact claim only; no factual inference from a label. Preserve mandatory authored constraints/fact IDs; do not let reply wording replace them. For a `story_event` fact verify the anchor and classify the text as artist-attested unless copied from a verified literal requirement; the event hash alone does not verify the claimed content.
3. Add `build_concept_brief_input(bound, round, review_note) -> StageInput` and `concept_brief` to `generation/stages.py::StageName` with a dedicated `StageSpec` and `concept-brief-v1` template/output contract. Project canonical sorted compact JSON: pinned factual snippets and constraints first, bound requirements in StoryPlan order, then optional scene/beat summaries and uncertainty hints. Exclude whole dialogue, full source files, images, paths, and unrelated catalog entries. Set input cap 8 KiB UTF-8 plus existing gateway model-token checks; remove complete optional records from the end until within cap and count omissions. Reject overflow of mandatory input, do not truncate artist constraints. Cap this recipe's pinned output limit at `min(configured_ceiling, 1024)` and validate max 3 bounded alternative suggestions with labels, pitches, uncertainty and typed style rules for style variants. Validate reply evidence keys before caching normalized results.
4. Use `StructuredGenerationGateway.generate` with the existing policy/stage-start/attempt/cache lifecycle. `GenerationBinding` v5 accepts only mode `visual-development`, source kind `concept_input` and recipe revision 1 in this branch. `GenerationUnit` and `GenerationUnitRecord` accept `kind="concept_brief"` paired only with stage `concept_brief`, slot and ordinal `round + 1`, empty source coordinates; keep StoryPlan limits intact. Add a dedicated cache namespace `nemu-graph/concept-brief/v1` in `compute_cache_key`, reusing stage spec/template, response schema, provider/model/policy and exact scoped project/chapter. Include content digests for the **projected** sourced input, exact StoryPlan/subject, reference package, planner recipe, fixture reply digest in fixture mode, and revision feedback including previous candidate digest. Cache identity excludes run IDs, unrelated revision ID, time and seed unrelated to planning. Per-run effect keys separately bind run and round. Revalidate normalized cache hits, verify publication before rereading mutable files, and stop on ambiguous provider completion using the existing gateway rules. SQL wiring is Task 5; verify Task 3 via the existing test store patterns.
5. Persist the Core-built brief and its facts/uncertainties separately from review and media. A concept start requires explicit `--planner structured` or `--planner fixture` (sample reply document pinned by digest); status/review and ordinary structural starts invoke neither. Fixture mode runs the same gateway with a local provider returning the selected round's strict fixture response. A revised round links to the prior candidate and sends only the explicit revision note and selected brief/candidate summary through the same caps. Bound notes to 1 KiB UTF-8.
6. The stage's normalization and `StageSpec.validate_normalized` must enforce evidence membership and the same mode-specific alternative contract. In artist mode project the exact artist alternative keys, labels and descriptions; require one advisory annotation per key and no invented, omitted or duplicate keys. Normalize to canonical key order regardless of provider order. Artist labels/descriptions and media linkage are authoritative; model text only annotates them. In fixture media mode use normalized provider suggestion order and assign derived fixture keys after validation. Tests must reorder otherwise-valid provider output and confirm that the media stays attached to the selected artist concept.
7. Define `ConceptPlanningSeedV1` (scope and pinned refs, normalized authored facts/constraints, ordered source selectors/snippets, artist alternative metadata, fixture response DTOs when selected) plus `ConceptRoundInputV1` (round, stage spec version, normalized reduced projection data, omission count, prior decision/candidate digests and cache/effect identity). These are bounded typed business records, never serialized provider messages, system prompts or raw input files. Reconstruct `StageInput` with the pinned template/spec and verify its digest before `StructuredGenerationGateway.recover` or fresh dispatch. Task 5 persists the seed at registration and the round record before any gateway unit/attempt; Task 7 uses that source-free replay path. A verified completed package needs neither gateway nor projection reconstruction.

### Required Interfaces and Contracts

`plan_brief(bound, round, feedback) -> PlannedBriefV1` returns the existing `ConceptBrief` plus 1–3 noncanonical suggestions keyed by artist key or a derived fixture key. Brief ID derives from planning content identity (version 1); use the normalized canonical output digest as part of that identity, so replay of equal input with legitimately different output cannot rebind a brief. Persist request references and validated compact business output; do not store full prompts, credentials or source documents in the ledger or checkpoint.

### Requirement Evidence

Original Request §§2–3, 5–7 and 10–11; index cases A–C; v1-04 gateway and v1-05 StoryPlan evidence.

### Error Handling and Logging

Use fixed `invalid_data` for bad anchors/mandatory input overflow; use gateway output/retry/ambiguous-attempt behavior for reply/provider failures. DEBUG `concept_brief_projected` and `concept_brief_cache_hit` with safe stage/run/count fields, never notes, text, prompts, paths or response payloads.

### Tests

Use the published StoryPlan made from `tests/fixtures/chapter-story-plan.md`, a pinned authored input, exact catalog and fake provider; cover all evidence origins, hallucinated anchors, Japanese UTF-8 caps, mandatory overflow, optional omission, retry/ambiguity, cache hit across runs, and misses from changed source, feedback, planner schema/model or applicable refs. Test independent projects, wrong chapters and approval-only descendants versus arbitrary revisions, normalized artist-key reorder, malformed keys on fresh and cached replies, and replaying the same projection digest from durable seed/round DTOs.

### Acceptance Criteria

`v1-07-concept-art-visual-development` produces source-linked briefs with unchanged artist constraints and separates ambiguities from author facts; identical verified inputs reuse the gateway cache.

### Verification

`python -m pytest -q tests/test_concept_planning.py tests/test_generation_gateway.py tests/test_story_plan_cache.py tests/test_story_plan_workflow.py`

## Task 4: Stage artist and fixture alternatives

### Intent

Let an artist compare complete, immutable alternatives before v1-10 exists.

### Implementation Steps

1. Add `ConceptGenerationRequestV1` and `ConceptReferencePackageV1` in `generation/models.py`. Carry schema version, brief `VersionRef` and digest, exact alternative key, track/sheet, bounded guidance, exact ordered references, dimensions, nonnegative seed, backend recipe identifier/version and typed scalar options. Reference items have role `artist_reference` or `approved_design`, exact record refs, blob UUID/hash, and exact entry/approval refs for approved items. Limit to eight deduplicated refs ordered by role and version identity. Store/return no absolute paths, pixels or adapter objects in DTOs. Materialization is a verified repository read of an exact allowed reference.
2. Extend existing `RenderRequest` with an optional `concept` request envelope (default `None`); keep `RenderBackend.render` and `RenderResult.png` unchanged. Call only `FixtureConceptRenderBackend` in `integrations/fixtures.py` for explicit `--media fixture`. Use fixed neutral prompt labels per sheet, fixture dimensions taken from the fixture asset contract and seed from the first four bytes of SHA-256 of canonical request identity before adding seed. Return deterministic synthetic PNGs with those actual dimensions; key image selection by the request's alternative key and sheet so comparison samples differ. Persist the request digest, exact references, recipe/version and actual settings via `ConceptAsset.generation` and structured package records; `VisualPrompt` stores only the fixed fixture label. Include approved references via existing `visual_bible` pins and ordinary reference assets via existing `references`. v1-10 owns real backend dispatch and reconciliation.
3. `--media artist` accepts a strict v1 manifest under `visual_bible/inputs/` with ordered rounds 0–2 (round 0 required; later rounds optional and contiguous). Each round declares 1–3 distinct artist alternative UUIDs, labels and descriptions plus up to one explicit safe relative PNG path and expected SHA-256 per requested sheet kind. Preflight and snapshot listed PNGs using `owned_path` and regular-file/no-symlink checks; bind normalized manifest digest and immutable blob IDs/hashes without storing original manifest bytes. Accept nonempty PNGs up to 16 MiB each, require PNG signature and valid IHDR dimensions in 1–4096, and verify digest; do not inspect depicted content. Use immutable copies after restart. Stage ordinary `ConceptAsset(origin="artist", generation=None)` by exact artist key, never by provider array order. Incomplete alternatives may remain inspectable drafts, but cannot enter a review set. If no complete alternatives exist, persist the draft package and return `concept_media_required`; if a revise requests an undeclared next round, return the same code before reserving the decision and leave the current review open for approve/reject. Changed manifests start a new run.
4. `stage_concept_blob(data, sha256)` uses `FilesystemArtifactStore` with deterministic UUIDv5 from media SHA-256 and `.png` namespace; exclusive-create or verify existing digest, never overwrite. Memoize fixture output by exact backend/version, request digest, sheet and reference digests through `ConceptMediaCache` in `services/ports.py` (`get(key) -> CatalogBlobRef | None`, `put(key, ref) -> CatalogBlobRef`); use a fake in this phase and wire durable storage in Task 5. On a cache hit verify bytes. A pre-cache crash may leave an unreferenced immutable file and permits repeating the deterministic local fixture call. Bind `ConceptAsset.id` to brief, alternative key, sheet and import/request digest in a separate namespace. Candidate IDs bind round, alternative key and media/variant digest; revised alternatives carry a new exact ref and `revises_candidate` link.

### Required Interfaces and Contracts

`stage_candidates(planned_brief, media_binding, round) -> CandidatePackageV1` returns immutable candidates, variants, exact concept assets and inspection metadata. Store only runner-side package references in LangGraph. Different content/settings/references cannot hit the fixture cache; artist assets are snapshotted, not regenerated. Reference pins express guidance; no identity guarantee.

### Requirement Evidence

Original Request §§2, 4–5, 7–8 and 11; index cases B–C; `docs/project-format.md` § Assets and immutable paths.

### Error Handling and Logging

Bad caller input/media is `invalid_data`; missing complete alternatives `concept_media_required`; corrupt cached media or digest collision `storage_error`. DEBUG `concept_media_staged`/`concept_media_reused` and WARN fixed media failure codes with IDs/counts only.

### Tests

Use checked-in synthetic PNGs or temporary immutable blobs; cover all sheet kinds, compare alternatives, missing/partial groups, replay after stage-write failure, mismatched cached digest, traversal/symlink/type/size/dimensions, changed reference/seed/recipe, and unchanged artist originals after reimport. Assert fixture code cannot load a live backend and normal panel `RenderRequest` defaults remain compatible.

### Acceptance Criteria

`v1-07-concept-art-visual-development` produces distinct inspectable alternatives, with exact immutable media and renderer-neutral handoff, offline.

### Verification

`python -m pytest -q tests/test_concept_media.py tests/test_asset_manifest.py tests/test_continuity_context.py tests/test_boundaries.py`

## Phase Risks and Mitigations

- Cache keys with unstable run identity waste tokens; separate canonical content cache keys from per-run effect identities.
- Reusing mutable artist paths can change a decision after review; stage immutable snapshots and verify again at approval.

## Phase Completion Checklist

- Tasks 3–4 meet acceptance criteria; run their verification commands and update only the [v1-07-concept-art-visual-development index](index.md).
