# Phase 1: Review contracts and dependency invalidation

Plan: [v1-12-review-incremental-revision](index.md)  
Tasks: 1–2  
Depends on: verified v1-03 and v1-06 through v1-11 contracts in the [manifest](index.md).

## Objective

Validate a versioned review command and deterministically identify the smallest affected set from a verified baseline, without executing providers or changing project state.

## Current-Code Evidence

| Path | Symbols | Why it matters |
|---|---|---|
| `src/nemu_graph/domain/story_plan.py` | `StoryPlan`, `StoryBeatRecord`, `StorySceneRecord`, `StoryPageRecord` | Source coverage, beat membership, emphasis and pagination have separate identities and validation. |
| `src/nemu_graph/domain/structural_nemu.py` | `StructuralPageLayoutV1`, `PanelLayoutV1`, `TextReservationV1` | Absolute/normalized geometry, stable IDs, reading order and source lettering are already typed. |
| `src/nemu_graph/domain/visual_bible.py` | `VisualBibleEntry`, `DesignApproval` | Approval is the exact active entry/approval/variant, not a mutable subject label. |
| `src/nemu_graph/services/workflow_effects.py` | `WorkflowEffectStore` | Existing run-scoped effect identity is distinct from cross-revision content reuse. |

## Files to Change

| Path | Action | Responsibility |
|---|---|---|
| `src/nemu_graph/domain/incremental_review.py` | Create | Versioned command, target, edit, baseline and candidate contracts. |
| `src/nemu_graph/services/revision_dependencies.py` | Create | Scoped DAG, projections, ordered invalidation and cache identities. |
| `tests/test_incremental_review_contracts.py`, `tests/test_revision_dependencies.py` | Create | Strict contracts and exact-set invalidation. |

## Task 1: Define review and edit contracts

### Intent and evidence

Make every decision bind to the version and scope actually shown to the reviewer. Use manifest cases R1–R4 and E1–E5, `docs/krita-contract.md` (“Future concept-board exchange”), and `docs/project-format.md` (“Editor map and artist ownership”).

### Implementation steps and contracts

1. In `domain/incremental_review.py`, add frozen, strict, extra-forbidding v1 types using the existing domain value/UUID/hash codecs. Define `ReviewTargetV1` as a discriminated union: concept uses the existing request slot and `VersionRef` contract; scene uses `StorySceneRecord.scene_id` within chapter; page uses the stable structural page UUID; panel uses the stable direction panel UUID and owning page UUID. A target may only appear once in a review run. A chapter review must prove the exact project/chapter/target association at start.
2. Define `RevisionReviewStartV1` (run/project/chapter IDs, expected creative head, optional accepted incremental revision ID, target, verified baseline selector, requester UUID and retry budget 0–3); `RevisionDecisionV1` (decision UUID, review UUID, round 0–2, expected creative head and incremental revision ID, candidate UUID and digest, actor UUID, action, optional typed edit). Keep LangGraph interrupt ID separate at the CLI. `approve`/`reject` have no edit; `revise` requires exactly one edit and is rejected on round 2. Concept decisions use `ConceptReviewCommandV1` unchanged; generic decisions with a concept target are rejected.
3. Define discriminated `RevisionEditV1` variants and scopes: `dialogue_placement` on panel/page (one existing dialogue reservation ID, rectangle and anchor); `layout` on page (catalog template ID subject to invariant checks, optional exact per-panel crop windows expressed as normalized integer/rational edges); `panel_regeneration` on panel (prompt projection overrides drawn from the existing bounded direction/visual fields, optional new seed, at least one change); `story_beat` on scene (exact existing beat ID and replacement emphasis or a new contiguous partition of existing scene event IDs, plus explicit new page assignments for any changed beats); `artist_paint` on page/panel (explicit PNG snapshot/digest and the ownership evidence below). The first release does not edit script bytes, dialogue content, panel paint or `.kra` bytes via generated output. Bound arrays and payloads by the existing chapter/page/asset limits; reject no-op edits as `invalid_data`.
4. Record normalized intent as actor/requester, edit kind, target, expected version and digest/ref of the canonical typed edit, not command file contents, arbitrary prompt strings, or notes in the new audit log. Store the normalized typed edits as domain data behind a verified immutable ref. Start with round 0 on the verified baseline reference; a successful revise creates a new candidate and next round, with the previous accepted version still authoritative until approval. Abort invalid version/ownership/scope combinations before dispatch; check again at acceptance.
5. Make the baseline selector exclusive: `published` names exact direction/layout IDs and optional verified v1-11 export IDs to seed selected page inputs only when there is no accepted incremental parent; `accepted` names the exact current accepted manifest. Resolve the underlying StoryPlan, continuity and visual revision from the verified lineage. Bind page/panel draft selectors, font, order and original overlay snapshots explicitly for the first baseline; allow an omitted export only with an explicit empty draft/overlay selection or verified explicit media selectors. Never infer “latest” media or treat missing overlay bytes as absence. A legacy export records overlay digests but not the original source reference: require the corresponding explicit digest-matched PNG selection to seed a reusable author snapshot.
6. Define a versioned review-local identity binding from scoped structural IDs to creative page/panel UUIDs for editor integration. Validate each pair against the pinned structural manifest and creative chapter, with exact one-to-one mappings and parent membership. Panel paint requires the bound artist layer tag and save UUID; a whole-page PNG uses a distinct page-level author slot attested to the bound creative page and working save, without inventing a page-level `LayerBinding`. Intake may carry a workspace-relative PNG locator and digest; journal only the verified sealed snapshot ref and normalized edit, not the locator. An explicit remap that would affect protected content belongs to the artist and cannot transfer, remove or reparent a creative editor tag.

### Error handling and logging

Schema mismatches are `invalid_data`; mismatched expected versions are `workflow_conflict`; sealed input/hash failure is `storage_error`. Pure model validation emits no logs; transport logs sanitized failures once with `kind`, `operation`, `error_code`, and `run_id`. No user content or paths.

### Tests

`tests/test_incremental_review_contracts.py`: valid action/target/edit variants; wrong page/panel parent; conflicting forms; round cap; absent edit vs extra edit; noncanonical/unbounded geometry and unknown schemas. Exercise existing v1-07 concept decisions without schema changes.

### Acceptance criteria and verification

`v1-12-review-incremental-revision` accepts only typed, scoped intent and rejects unversioned, stale, or cross-scope commands before effects. Run `python -m pytest -q tests/test_incremental_review_contracts.py tests/test_boundaries.py`; all cases pass.

## Task 2: Build scoped invalidation and content keys

### Intent and evidence

Implement manifest E1–E5 and C1. Preserve verified v1-06–v1-11 artifact contracts while separating provenance from semantic inputs.

### Implementation steps and contracts

1. In `services/revision_dependencies.py`, define `NodeKey(stage, scope_id)` and `NodeInputs(contract_version, implementation_version, direct_projection_digest, ordered_links)` plus immutable `StageRef` (producer revision, node, content key, artifact UUID, digest). Build topological order with stable stage/scope tie-breaks. Derive edges from verified scene membership, continuity facts and their ordered references, exact approved subject/slot usage, direction beat/panel coverage, page reading order, generated media placement and selected author snapshots. Reject missing/ambiguous refs or cycles; do not guess by position or label. Use projected values from the predecessor inputs, including typed absence of an optional approval or draft.
2. Use this node split: scene narrative + verified incoming continuity facts → scoped continuity; active concept entry → consumers whose verified evidence names that exact slot (including a tracked absence where applicable); narrative/continuity/applicable design → direction decision per page → per-panel direction projections; direction and manual layout → geometry per page; source reservations + placement → lettering per page; direction/approved references + renderer controls + **crop projection only** → generation per panel; geometry, lettering, selected generation and manual overlay → composition per page → export per page. The existing paid direction unit is a page; only changed output projections propagate to individual panels. Store chapter-level validation/publication as a boundary check, not an invalidation dependency for every node. Add continuity edges only for consumed facts, forward in source order. Represent geometry-to-generation as a crop value edge, so page movement and lettering cannot cause generation misses.
3. Diff old and candidate node/edge inventories. Seed edits using the reconciliation table; when membership changes, traverse affected references in both inventories (including removed subjects, beats or panels) and tombstone removed nodes in the candidate. Resolve downstream keys lazily in topological order using verified predecessor outputs; stop propagation where the consumed projection is byte-identical. A dirty planner decision is provisional until the upstream result is available; only execute on a verified miss. Return minimal touched/added/removed/reused sets ordered deterministically and explain with fixed reason codes.
4. SHA-256 over canonical JSON of namespace version, project/chapter, stage/scope, algorithm/schema/model/recipe/font/backend/preset/seed pins relevant to the stage, direct semantic projection, and ordered `(role, scope, consumed digest)` inputs. Encode meaningful absence explicitly and sort unordered inputs before hashing; preserve meaningful order such as RTL. Do not include run ID, creative head, incremental revision ID or parent artifact UUID in the cross-revision content key; retain them in provenance and all write preconditions. Keep per-run effect identities separate and include pinned run, candidate/round, operation and content key. Reuse only verified committed refs from the correct project/chapter/ownership, and create new candidate bindings to reused immutable output; never relabel the producer revision.
5. Use review-local scope IDs in node/cache keys. `domain/panel_direction.py::panel_slot_id` includes the whole StoryPlan digest; new legacy IDs therefore do not prove changed panel semantics. Maintain a versioned legacy-to-review binding from the verified baseline through each candidate. Carry a logical panel ID only for a unique same-page match on exact ordered source event IDs represented by the panel, with an existing one-to-one binding; never match an ambiguous split or merge by ordinal. Allocate deterministic new logical IDs for unmatched panels, tombstone old ones, and keep receipt provenance for both. An ambiguous or removed scope with protected content blocks candidate approval until a compatible explicit artist snapshot/remap is supplied.

### Error handling and logging

Reject incomplete or cyclic sealed graphs as `storage_error` and unsupported requested edits as `invalid_data`. Planner is pure; execution logs `revision_node_reused`/`revision_node_required` at DEBUG with stage, kind, entity ID and disposition only.

### Tests

`tests/test_revision_dependencies.py`: exact node sets for all five edit kinds, unrelated sibling pages/panels, no-op projection after a dirty upstream, removed edges and stale refs, change of algorithm/settings pins, stable ordering and cross-revision reuse. Use `tests/fixtures/chapter-story-plan-sfx.md` and a verified v1-07 reference fixture in addition to narrow synthetic edge cases.

### Acceptance criteria and verification

`v1-12-review-incremental-revision` returns deterministic affected sets, recording unaffected refs as reusable and leaving lettering out of generation keys. Run `python -m pytest -q tests/test_revision_dependencies.py tests/test_boundaries.py`; exact-set and key separation assertions pass.

## Phase risks and completion

Monolithic chapter keys would make every edit chapter-wide; diff and hash the consumed scoped projections and use the full chapter validation only as a check. Run both verification commands and update only the matching task checkboxes in the [manifest](index.md).
