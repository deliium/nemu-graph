# Phase 1: Evidence and deterministic state

Plan: [v1-06-visual-continuity](index.md) · Tasks: 1–2 · Depends on: v1-02 and v1-05 artifact contracts.

## Objective

Compute a validated chapter timeline from pinned inputs, with source-anchored findings and no renderer, provider, or persistence dependency.

## Current-Code Evidence

| Path | Symbols | Reuse |
| --- | --- | --- |
| `src/nemu_graph/domain/story_plan.py` | `StoryPlan`, `StorySceneRecord`, `StoryBeatRecord`, `SourceEventAnchor`, `VisualRequirement` | Authoritative ordered event ranges, source digests and spans; planning requirements are not state transitions. |
| `src/nemu_graph/domain/project.py` | `Chapter`, `Panel`, `Page.panels_in_reading_order`, `CharacterPlacement` | Published panel identity and reading order. Legacy staging text has no reliable structured spatial semantics. |
| `src/nemu_graph/domain/values.py` | `VersionRef`, `SourceProvenance`, `Sha256`, `DomainModel` | Shared identity, validation, and value conventions. |
| `src/nemu_graph/domain/visual_bible.py` | `Character`, `AppearanceVariant`, `Location` | Reuse pinned catalog identities where present; approval is a separate lookup. |

## Files to Change

| Path | Action | Responsibility |
| --- | --- | --- |
| `src/nemu_graph/domain/continuity.py` | Create | Input and output schemas, evidence, validation, canonical encoding. |
| `src/nemu_graph/services/continuity.py` | Create | Bind inputs and reduce state in source order. |
| `tests/test_continuity.py`, `tests/fixtures/chapter-continuity.json` | Create | Contract tests and authored multi-scene evidence. |

## Task 1: Define versioned facts and evidence

### Intent

Make authorship and stable identities machine-checkable without rewriting StoryPlan or the creative revision.

### Implementation Steps

1. Define frozen `ContinuityInputV1` and output types in `domain/continuity.py`. Apply strict scalar types, `extra="forbid"`, immutable tuples, enum discriminators and canonical UTF-8 JSON/SHA-256 using the `StoryPlan` codec convention. Require input `schema_version: 1`, exact `story_plan_id` (digest), entity declarations, ordered fact records and optional panel bindings. Use the owned UTF-8 JSON input defined in Task 5; do not extend v1-05 Markdown grammar.
2. Declare character, costume, location and prop IDs as UUIDs, unique across the declarations. A costume is a named variant with one declared owning character; optional `VersionRef` must resolve to the matching published `AppearanceVariant` and owner. Character/location catalog bindings are optional exact `VersionRef`s for the same logical ID; props have local stable IDs. Validate IDs independently of display names, allowing homonyms. Traits are bounded key/value declarations keyed by character and immutable throughout the timeline; changing one is a new author input and a rebuild, not a timeline event.
3. Facts have `event_id`, positive `ordinal` unique within the event, and a discriminated observation or transition. Evidence identifies the exact StoryPlan event and its digest; after joining, emit its trusted span plus the continuity input digest and JSON pointer. An observation has `authored` provenance; a transition has either `source` evidence (the author explicitly identifies the event that supports the change) or `decision` evidence (explicit UUID and the same event anchor). Neither format claims that the engine independently interpreted the prose.
4. Define typed state slots and transition values: `costume(character -> variant)`, `presence(character -> present|absent)`, `scene_location(location)`, `relative_position(subject, reference -> left_of|right_of|in_front_of|behind|near)`, `facing(character -> left|right|toward|away, with a declared target for toward/away)`, `prop_custody(prop -> held_by character|at location|unavailable)`, and `environment(location, named key -> bounded value)`. Spatial subjects are characters or props; position is relative to another declared subject in scene space, not camera or page geometry. Transitions name a slot, optional expected previous value, and a new value (or explicit clear to unknown). Reject self-relations, unrecognized kinds, undeclared targets, wrong costume owners and unsupported payload combinations. Use atomic typed custody values to prevent simultaneous holders.
5. Output `ContinuitySnapshotV1`, `ContinuityFindingV1` and `ContinuityArtifactV1`. Keep state (`confirmed`, `missing`, `disputed`) separate from provenance (`authored` observation, authored source transition, or explicit decision); carried values retain the original evidence. Store inferred candidates separately from canonical slots. A state finding carries code, severity, affected slot/entity, current and optional previous anchors, and fixed remediation. `panel_binding_missing` instead carries the panel UUID and has no fabricated event anchor. `bind_continuity_inputs` validates exact plan digest, revision/project/chapter, event membership/digests, and catalog or panel references before reduction.

### Required Interfaces and Contracts

- New `bind_continuity_inputs(story_plan, story_plan_id, revision, input_document, input_digest) -> BoundContinuityInput`; immutable output includes event-ordered validated facts and selectors. Panel bindings map a real chapter panel UUID to one exact event. Require explicit bindings, unique panels, and nondecreasing event order along v2 page/reading order; never guess matches from headings, names, page positions or UUID-shaped text. Empty bindings are legal, including legacy revisions.
- v2 catalog identity and creative panel structure are reused; free-form placement, dialogue and prose are not automatically converted to facts. `StoryPlan.visual_requirements` uses `UUID@version` pins (`services/story_planning.py`, `_scene_facts` and `assemble_story_plan`). Match only `character` and `location` requirements against the declaration's exact `VersionRef` and kind; `style`, literal-only claims, wrong versions and unbound mentions provide no identity hints. A matched requirement is an inferred candidate only at its cited event(s); it never asserts presence or a costume.
- The strict decoder rejects duplicate JSON keys, duplicate trait keys per character, and non-integer schema versions. Retain pre-sort array indices in evidence JSON pointers so diagnostics point at the actual submitted file. Explicit clears are operations distinct from assigning or observing a value, and omission of `expected_previous` does not encode a precondition on a missing slot.
- Input ceilings: 1 MiB, at most 512 declarations, 10,000 fact records and 2,000 panel bindings, normalized nonempty labels/trait values at most 120 Unicode code points. Reject oversized input with `invalid_data`; output limits are handled in Tasks 2–3.

### Requirement Evidence

Original Request (immutable traits, named variants, evidence separation); Requirements Reconciliation A–C, E; `docs/project-format.md` §§ V1 migration, Visual bible and Markdown sources; `docs/workflow-runtime.md` § Artifact and visual handoff.

### Error Handling and Logging

Schema or binding failures map to sanitized `InvalidDataError` at the service boundary; include only bounded fixed codes and validated source anchors in diagnostics. Keep schema/binding functions silent; the workflow boundary logs only the safe code.

### Tests

Add round-trip byte stability, wrong digest/anchor/revision, duplicate IDs/keys/ordinals, malformed facts, wrong costume owner, homonyms, unknown fields, oversized input, and reversed/duplicate panel mappings in `tests/test_continuity.py`. Include exact and wrong-version `UUID@version` requirements from the checked-in v2 project, and verify that sorting facts preserves their original JSON pointer.

### Acceptance Criteria

`v1-06-visual-continuity` accepts exact published StoryPlan/revision bindings and exposes validated immutable state types; malformed or stale input cannot publish.

### Verification

`python -m pytest -q tests/test_continuity.py -k "contract or binding"` — all positive and negative contract cases pass offline.

## Task 2: Reduce scene timelines and report contradictions

### Intent

Provide compact, reproducible scene/panel continuity and explain the exact source of a dispute.

### Implementation Steps

1. In `services/continuity.py`, add `evaluate_continuity(bound) -> ContinuityArtifactV1`. Iterate StoryPlan scenes in event order and group facts by `(event_id, ordinal)`. At a scene cut, reset local location/presence/position/facing/environment to missing; seed no facts from a scene label. Carry traits and costume/custody slots, including unresolved flags and last confirmed evidence; a cut cannot settle a dispute. Keep location-specific environment history (last confirmed evidence and any unresolved flag) for comparison only; current environment starts missing on arrival. Establishing a different location at a cut is legal; changing or clearing a known location within the same scene requires a transition and resets other local slots. Leaving a scene or moving location does not imply a costume change or prop transfer.
2. Compare a new observation against the active confirmed slot, or its relevant carried/comparison value. The first explicit value establishes the slot and matching repetition records corroboration without changing its origin. A different costume, custody, or environmental value at a recurring location requires an anchored transition (or an environment comparison with a matching explicit decision). Within a scene, a changed known local slot likewise requires a transition. New-scene presence/position/facing can be established independently without a contradiction. Missing observations never mean absent, unavailable, reset, or present; a carried holder does not prove that holder or prop is visible.
3. Resolve transition preconditions against the last confirmed comparison value, including during a dispute or on return to a location; if none exists, a supplied value cannot match. A valid transition can confirm a replacement or clear the slot and its comparison baseline. A repeated observation cannot clear a dispute. Reject incompatible transitions and conflicting observations as findings, retain prior confirmed evidence for diagnosis and keep the affected slot disputed until a valid anchored transition. Environment facts require the matching confirmed scene location. An absent character can still hold a prop off-panel; absence does not change custody. Reject new position/facing facts involving explicitly absent characters and clear their existing local staging on confirmed departure. Normalize relation pairs by UUID and inverse direction, with independent horizontal, depth, and proximity slots: `left_of` and `in_front_of` may coexist; `A left_of B` and `B left_of A` conflict. Trait mutation is a schema rejection. Use fixed semantic finding codes such as `unexplained_costume_change`, `prop_custody_conflict`, `unexplained_environment_change`, `spatial_conflict`, `transition_precondition`, and `location_context_required`.
4. Produce entry state after the first event, exit state after the last event, and panel state after its bound event; apply the entire event's ordered facts before capture. Compute scope from scene evidence through the capture event, never from the rest of the scene: include explicitly named subjects, referenced props/relations, anchored candidates and active location. Only confirmed presence counts as visible cast in a panel; keep off-panel custody as state, not a visual assertion. Use the full internal state for comparisons. Emit `panel_binding_missing` in project reading order for unbound panels without creating synthetic panel snapshots.
5. Order snapshots by StoryPlan scene, with entry then exit then panels in project reading order. Sort slots by canonical key and anchored findings by event/ordinal/code/slot; append unanchored binding findings in project reading order. Keep the first 256 findings across both groups with an exact omitted count; process every fact even after reaching the cap. Serialize before publication; if the canonical artifact exceeds 8 MiB, reject with fixed `continuity_output_limit`, never publish a partial artifact.

### Required Interfaces and Contracts

- Valid authored contradictions produce a readable artifact with findings and unresolved slots, rather than a corrupt-input error. Invalid source/schema prevents publication. Present/absent and known/unknown are never conflated; region/camera/geometry is out of scope.
- Findings carry fixed remediation such as “Add an anchored costume-change event or correct the observation.” Do not persist arbitrary error strings. Store origin and source references, never raw script text.

### Requirement Evidence

Original Request (scoped snapshots, event-driven transitions, tracking, contradiction diagnostics and no fabricated canon); Requirements Reconciliation A–C.

### Error Handling and Logging

Reduction is pure and silent. Runtime may emit aggregated `continuity_finding` WARN using only `stage`, `status`, and fixed `error_code`; no entity names, values, positions/facing text, or paths.

### Tests

Extend `tests/test_continuity.py` and `tests/fixtures/chapter-continuity.json`: establish dress A and hand a prop to its first holder; explicitly change to dress B and transfer the prop; return to the original location and contradict the costume, holder and environment; carry a dispute across a cut, then resolve it with a transition against the last confirmed value. Also test a clear and subsequent observation, off-panel custody, horizontal/depth coexistence versus contradictory reciprocals, departure clearing staging, exact finding truncation, and an early panel that excludes subjects and facts introduced later in its scene.

### Acceptance Criteria

`v1-06-visual-continuity` preserves the supported change, compares three or more consecutive scenes, exposes previous/current evidence and suppresses unresolved values from canonical state used for prompts.

### Verification

`python -m pytest -q tests/test_continuity.py` — output bytes and all snapshots/findings match across repeated offline runs.

## Phase Risks and Mitigations

- Inverted or camera-relative staging can look contradictory. Accept only the declared scene-space relations and normalize inverses before comparison.
- Sparse evidence can look like absence. Reset local presence to unknown at cuts and never derive visibility from carried state.

## Phase Completion Checklist

- Both tasks pass their acceptance criteria and commands.
- Update only the [v1-06-visual-continuity index](index.md) progress ledger.
