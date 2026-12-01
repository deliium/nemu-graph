# Phase 4: Grounding, budget and replay refinements — v1-08-panel-direction-visual-language

Plan: [v1-08-panel-direction-visual-language](index.md)  
Tasks: 7–9  
Depends on: completed Phases 1–3

## Objective

Close the gaps found after the original implementation without reopening its completed tasks or changing the feature's scope.

## Current-Code Evidence

| Path | Symbols and gap |
|---|---|
| `src/nemu_graph/generation/panel_direction_stages.py` | `_validate_eyelines` accepts `offscreen` with an unblocked named target; `_validate_axes` compares only adjacent `maintain` panels. |
| `src/nemu_graph/services/panel_direction.py`, `src/nemu_graph/integrations/panel_prompt.py` | `materialize_direction_page` and `_relevant_subjects` have no depicted-segment contract; the adapter combines subjects and locations from covered beats. |
| `src/nemu_graph/generation/stages.py`, `src/nemu_graph/settings.py` | `estimate_input_tokens` counts serialized bytes plus framing; the default ceiling is 4,096. `build_direction_stage_input` already reserves `REPAIR_HINT_ALLOWANCE`; retain that behavior. |
| `src/nemu_graph/repositories/workflow_sqlite.py`, `src/nemu_graph/transport/workflow_runtime.py` | `_RunStore.register` already invokes `_insert_direction_registration` in its transaction. `_PanelDirectionStore.get_by_id` selects the first link regardless of receipt; `get_run_id` does its own lookup. `start_panel_direction` rebuilds seeds before checking existing registration. |

## Files to Change

| Path | Action |
|---|---|
| `src/nemu_graph/domain/panel_direction.py`, `src/nemu_graph/services/panel_direction.py`, `src/nemu_graph/generation/panel_direction_stages.py`, `src/nemu_graph/integrations/panel_prompt.py` | Modify evidence selection, supported versions, validation and prompt assembly. |
| `src/nemu_graph/generation/stages.py` | Modify only if a direction-specific compact schema is needed. |
| `src/nemu_graph/services/workflow_runs.py`, `src/nemu_graph/services/workflow_effects.py`, `src/nemu_graph/repositories/workflow_sqlite.py`, `src/nemu_graph/transport/workflow_runtime.py` | Modify registration identity, public reads and repeat-command flow. |
| `tests/test_panel_direction.py`, `tests/test_panel_direction_context.py`, `tests/test_panel_direction_generation.py`, `tests/test_panel_prompt_adapter.py`, `tests/test_panel_direction_cli.py`, `tests/test_panel_direction_workflow.py` | Extend existing coverage. |
| `docs/project-format.md`, `docs/workflow-runtime.md` | Update via `/aif-docs` after verification. |

## Task 7: Ground staging in one depicted segment

### Intent

Retain continuity for all covered beats while preventing a single image from combining incompatible cast, costume or location states.

### Implementation Steps

1. In `services/panel_direction.py`, key eligibility, approved design refs and descriptions by `(beat_id, scene_id, capture_event_id)` from the existing beat/scene captures; expose stable one-based segment aliases. Scope literal evidence to events in the same segment and exclude confirmed absences even if explicitly mentioned. Reuse exact approved slot resolution and appearance-before-character precedence. Keep text fallback scoped to the same segment and omit disputed costume specifics.
2. In `generation/panel_direction_stages.py`, require one depicted segment alias belonging to a covered beat. Validate blocking and eyelines against that segment. Require one blocking entry per subject and one eyeline per visible looker. A named target needs its own blocking entry; visible targets must match left/center/right ordering, and an offscreen target requires an offscreen look. Reject self-target and a named target for an averted look. Preserve existing untargeted-look forms.
3. Replace adjacency-only axis validation with a per-page baseline of visible pairs keyed by stable subject aliases. Clear it at a scene/page cut, on `neutral`, and at both boundaries of a cross-scene singleton. Check known pairs before recording new ones on `establish` and `maintain`; absent, offscreen and tied lanes do not erase the baseline. An in-scene `reset` requires the immediately preceding `neutral` panel. Preserve existing turn/reveal validation.
4. In `domain/panel_direction.py` and `materialize_direction_page`, persist the depicted segment and its visual bindings while retaining ordered continuity references for every covered beat. `assemble_comfyui_panel_prompt` uses only that segment's style, location and visible blocked characters. Do not emit unrelated pins or include lettering.

### Required Interfaces and Contracts

- Version the new direction draft/template and stored seed/page shapes; retain canonical v1 decoding and verification. For old pages with no explicit selector, leave bytes and digests untouched; if asked to assemble a renderer prompt, use the first covered beat's first capture in narrative order and only evidence that can be matched to that capture. Where the v1 artifact cannot disambiguate which approval is applicable, omit that reference and use available grounded text.
- A manifest can continue to reference unchanged v1 sibling pages when a redirected page is written in the new shape. An old seed may be redirected only if it can supply exact segment evidence through its stored inputs; otherwise return a fixed `invalid_data` requiring a fresh direction start. Never regenerate siblings as an upgrade.

### Requirement Evidence

- Index cases A–C and F; original request's visual continuity, grounded casting, eyelines and renderer separation.

### Error Handling and Logging

- Use existing fixed `character_reference`, `contradictory_eyeline` and `transition_contract` classes; keep existing sanitized logs. Report corrupt persisted evidence as `storage_error`.

### Tests

- In existing context, generation and prompt tests cover a character who leaves between beats, a costume/location change, and fallback in one segment with approval in the other. Assert that the selected segment alone drives visual inputs while both snapshots remain. Reject missing target blocking, reversal immediately after `establish` and reversal after a subject goes offscreen; accept a valid `neutral → reset → maintain` sequence. Verify old page bytes, mixed-version manifests and legacy redirect behavior in the existing codec/workflow tests.

### Acceptance Criteria

- `v1-08-panel-direction-visual-language` cannot mix staged evidence across segments, protects the established axis, and preserves readability and digests of existing artifacts.

### Verification

- `python -m pytest -q tests/test_panel_direction.py tests/test_panel_direction_context.py tests/test_panel_direction_generation.py tests/test_panel_prompt_adapter.py tests/test_panel_direction_workflow.py`

## Task 8: Fit initial and redirected pages under the default generation policy

### Intent

Prove the normal CLI works within the real gateway budget, including room for a repair.

### Implementation Steps

1. In `tests/test_panel_direction_cli.py`, exercise actual start and redirect handlers with the checked-in chapter, published continuity and the default generation ceilings. Inject only the structured provider; exercise one invalid reply followed by a valid repair. Measure the complete request using `estimate_input_tokens`.
2. In `build_direction_stage_input`, retain the existing `REPAIR_HINT_ALLOWANCE`. Project compact alias tables and include required text exactly once. For redirect, include the note and a compact projection of prior panel order, beat/segment aliases, role, framing, pacing and turns; do not repeat full prose or evidence. If needed, shed optional guidance and non-lettering excerpt records from the end in stable order before refusal. Never drop the aliases, required text, segment eligibility, approved style rules or turn constraints.
3. If the rendered verbose reply schema still does not fit, use short wire keys (`b` beats, `s` segment, `r` role, `f` framing, `a` angle, `c` blocking, `e` eyelines, `x` action, `m` emotion, `h` emphasis, `p` pace, `t` transition, `i` axis, `o` turn-out, `v` reveal, `g` regions, `l` text) with positional blocking, eyeline, region and allocation rows. Keep the typed validator authoritative. If a compact schema hook is needed, scope it to the direction spec and hash exactly the schema bytes sent to the model; existing spec bytes stay unchanged. Continue preflighting all selected pages before first dispatch.

### Required Interfaces and Contracts

- Keep the CLI flags and default settings. Existing in-progress legacy runs must recover with their pinned generation contract or return a fixed conflict before issuing a new paid call; never reinterpret an existing unit with a different schema/template key.

### Requirement Evidence

- Index cases A, C–E; v1-04 generation budget and no-resend contract. Task 7 defines the segment input consumed here.

### Error Handling and Logging

- Use fixed budget refusal with no provider call when mandatory input cannot fit. Reuse sanitized gateway events and never log messages or measured input content.

### Tests

- Assert initial, redirect and real repair message sizes fit the default policy; assert deterministic reduction preserves required records and over-budget mandatory input fails before dispatch. Confirm no credential, socket, or renderer is needed.

### Acceptance Criteria

- `v1-08-panel-direction-visual-language` completes initial and redirected CLI runs for the checked-in chapter under default limits, with room for a repair.

### Verification

- `python -m pytest -q tests/test_panel_direction_cli.py tests/test_panel_direction_generation.py tests/test_generation_gateway.py`

## Task 9: Verify publication receipts and repeat-command identity

### Intent

Keep pending publication invisible, reject corrupt backing, and distinguish repeated CLI commands from source-free resume.

### Implementation Steps

1. Keep `_RunStore.register` as the sole transaction owner for the run row, generation binding, canonical seed registration, seed associations, and redirect input under the existing write gate. Remove any duplicate registration path only if caller tracing proves it is unused. Verify rollback with failure injected after the run insert; no partial registration may remain.
2. Add receipt-backed lookups to `_PanelDirectionStore` for all public read/redirect entry points, preserving a separate internal pending-publication lookup for `_recover_direction_publication`. Verify the exact run/stage/effect key, marker identity, manifest digest and selected page linkage. For content ID, traverse run links by canonical UUID order; skip valid pending links, return the first valid receipt-backed link, and use that same link as the redirect seed source. Fail closed on corrupt examined data. Use manifest entries for inherited siblings and materialize only the selected parent page/seed on redirection.
3. In `start_panel_direction` and `redirect_panel_direction`, inspect existing registration before rebuilding seeds or consulting fresh generation policy. For repeated start, verify normalized selectors and exact bytes against registered continuity-run ID, script/evidence digests and visual revision. Equivalent owned paths with identical bytes replay. For a repeat redirect, compare the stored parent/page/note digest. New registrations pin these selectors; when an older registration lacks pins, verify available predecessor metadata and seed identity through the original verification path before returning existing status. A repeat never dispatches. Explicit `resume --continue` uses stored data and policy without requiring the original files or note; if it needs a paid call, enforce existing provider compatibility.
4. Document the receipt boundary, repeated start, source-free resume and version compatibility in `docs/workflow-runtime.md` and `docs/project-format.md` via the docs checkpoint.

### Required Interfaces and Contracts

- Known pending run or content ID with only pending links returns the existing not-ready error; unknown ID is `not_found`. A receipt with missing or mismatched backing is `storage_error`. Read-only lookups must not migrate an old effects DB. Changed valid inputs on the same run ID are `workflow_conflict`; missing owned files on repeated start follow the existing owned-input error mapping. Existing legacy registry/effect bytes remain unchanged.

### Requirement Evidence

- Index cases D, E and G; `.ai-factory/RULES.md` and v1-04 durable gateway. Task 7 governs compatibility of parent seeds/pages.

### Error Handling and Logging

- Keep the existing error taxonomy and allowlisted events. Recovery must not resend ambiguous work or log authoring paths, notes, or reply content.

### Tests

- Extend workflow tests for rollback, missing/mismatched backing, publication before receipt, receipt before checkpoint acknowledgement, and two ordered run links where the first is pending. Verify legacy effect digests after migration. Extend CLI tests for same bytes moved to a different owned path, changed/missing inputs, and read/continue after source removal. Assert incompatible new settings cannot authorize paid dispatch on resume. Keep existing single-page and inherited-sibling regression coverage.

### Acceptance Criteria

- `v1-08-panel-direction-visual-language` exposes only receipt-backed results, deterministically selects a valid source run for redirection, and supports source-free resume without bypassing repeat-command identity checks.

### Verification

- `python -m pytest -q tests/test_panel_direction_workflow.py tests/test_panel_direction_cli.py tests/test_workflow_restart.py tests/test_workflow_effects.py`
- `python -m pytest -q`, `python -m ruff check src tests`, and `python -m mypy` after the docs checkpoint.

## Phase Risks and Mitigations

- Replaying a legacy unit against a different schema could duplicate a paid request; enforce versioned identity before dispatch.
- A shared direction ID can have multiple publication attempts; tie public visibility and seed lookup to the same verified run receipt.

## Phase Completion Checklist

- Verify Tasks 7–9 and update only their checkboxes in the `v1-08-panel-direction-visual-language` index.
