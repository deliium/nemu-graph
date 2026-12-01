# Phase 2: Creative decisions and deterministic handoff — v1-08-panel-direction-visual-language

Plan: [v1-08-panel-direction-visual-language](index.md)  
Tasks: 3–4  
Depends on: Phase 1 / Tasks 1–2

## Objective

Normalize one model reply per selected page into a verified panel plan; pass a finished panel to a separate pure renderer adapter.

## Current-Code Evidence

| Path | Symbols | Reuse |
|---|---|---|
| `src/nemu_graph/generation/stages.py` | `StageSpec`, `StageInput`, `StageValidationError`, `build_stage_input` | Compact JSON schema, bounded payload, and normalized validation hooks. |
| `src/nemu_graph/generation/story_plan_stages.py` | `ScenePlanDraftV1`, `_normalize_scene` | Local alias validation and deterministic source mapping. |
| `src/nemu_graph/services/generation_gateway.py` | `StructuredGenerationGateway.generate`, `recover`, `compute_cache_key` | Existing repair, budget, cache, cancellation and dispatch ledger (registered in Task 5). |
| `src/nemu_graph/domain/assets.py` | `VisualPrompt` | Existing positive/negative prompt data shape; keep it out of panel artifacts. |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/generation/panel_direction_stages.py` | Create | `PANEL_DIRECTION_SPEC`, reply, normalization and cache validation. |
| `src/nemu_graph/generation/stages.py` | Modify | Add `panel_direction` to `StageName`; inject the spec explicitly like other separately defined specs to avoid import cycles. |
| `src/nemu_graph/services/panel_direction.py` | Modify | Project page seeds into provider messages and materialize normalized pages. |
| `src/nemu_graph/integrations/panel_prompt.py` | Create | Deterministic renderer-specific prompt and ordered ref payload. |
| `tests/test_panel_direction_generation.py`, `tests/test_panel_prompt_adapter.py` | Create | Offline stage contract and renderer handoff assertions. |

## Task 3: Validate and materialize creative page decisions

### Intent

Use the LLM for visual storytelling choices while enforcing source, screen-direction and lettering invariants deterministically.

### Implementation Steps

1. Define `DirectionPageDraftV1` with RTL-ordered panels using Task 1 creative fields, one-based beat/subject/text aliases, and text-region pairs; forbid IDs, geometry, prompts, dialogue prose, design refs, and author-provided evidence overrides in replies. Add `PANEL_DIRECTION_SPEC` with template version `panel-direction-v1`, `normalize` and `validate_normalized`. Instruct the model to combine compatible beats for compression, use silent/reaction holds and varied emphasis/framing when supported by the material, keep action readable, respect turns and source facts, and return JSON only. Scene/subject/aspect transitions are creative choices inside the fixed pagination.
2. Validate primary coverage by flattening the `story` panels’ beat aliases: the sequence must equal the page seed’s beat list exactly, with each panel taking a contiguous range. Additional `silent` and `reaction` panels echo exactly one adjacent primary beat (first beat of the next story panel for a lead-in, last beat of the previous story panel for a hold); repeats must keep nondecreasing RTL story position. They add no dialogue/SFX/caption. Do not combine beats from different scenes in a panel; if a single upstream beat itself spans scenes, accept it only as a singleton whose incoming/outgoing boundaries reset the axis. Do not move or reveal content across page breaks.
3. Check that every text alias occurs exactly once on a story panel containing its source event; flattened text order must match source event order. Each text alias needs its own existing same-kind region; reject missing, duplicate, mismatched or unused regions and missing visual-focus reservation. Core attaches the original payload and digest, derives panel IDs and maps aliases to source keys, snapshots and approval evidence. It does not rewrite generated choices or silently repair invalid replies.
4. Reject a blocked/cast/eyeline subject outside the panel’s beat scope or explicitly absent during every referenced beat. Eyelines cannot look at self, at unknown subjects, or assert two directions for one subject. Known visible targets must match relative horizontal lanes (ordered `left < center < right`, equal lane requires `center`); an offscreen target requires `offscreen`; an `averted` look has no target. Adjacent `maintain` panels in a continuous scene must preserve the left/right order of shared visible pairs; a deliberate reverse needs `reset` and an intervening `establish` or `neutral` panel (or a scene/page cut). At the first panel of a page or a scene change, require an establishing/reset/neutral axis; no invisible cross-page adjacency requirement. Reject a missing or misplaced upstream reveal; page one opens with `start`, later pages with `page_turn`; an explicit reveal must be on the first story panel, which must also be the first panel of that page. `hold`/`tease` only on a non-final page's last panel.
5. Add `build_direction_stage_input(seed, policy, *, redirect_note=None, prior_page=None)` and `materialize_direction_page(seed, normalized)`. Render only bounded selected-page excerpts, alias tables, immutable transition constraints, and approval guidance; for redirection supply the prior page’s creative decisions and a bounded note as data. Run `build_stage_input` and `estimate_input_tokens` using the pinned policy. No silent truncation of required ledgers; reject oversized projections before any initial run dispatch. Apply cross-field checks again on cache/recovery and verify full materialization before allowing a normalized result to be reused.

### Required Interfaces and Contracts

- `DirectionPageDecisionV1` is the normalized, still page-local creative body kept by the gateway. It contains no immutable project-wide evidence copies. `materialize_direction_page` turns it into `PageDirectionV1` with evidence pins and verified text.
- Report fixed `StageValidationError` classes `beat_coverage`, `beat_order`, `character_reference`, `contradictory_eyeline`, `text_coverage`, `missing_text_region`, `transition_contract`, and `schema_mismatch`. Use one-based local referenced IDs in safe findings where applicable. Let the gateway own retries, no-resend and budget handling. No per-panel provider dispatch.

### Requirement Evidence

- Original Request and index cases A–E; `StoryPageRecord` reveal anchors, `StoryPlan` text evidence, `docs/project-format.md` §Explicit Japanese reading order, and the v1-04 generation gateway contract.

### Error Handling and Logging

- Reuse gateway DEBUG/INFO attempt and cache events; add `direction_page_validated` at DEBUG at service boundary with run/stage and status only. A known invalid model response consumes existing bounded repair credits; exhaustion yields a fixed `structured_output_exhausted`. Any corrupt saved reply fails as `storage_error`, with no provider call to conceal the corruption.

### Tests

- `tests/test_panel_direction_generation.py`: mock JSON for the actual chapter source and mixed visual context. Verify multi-beat and supplemental panels, varying pace, RTL and expected reveals. Reject shuffled/missing/duplicate beats or text IDs, unsupported character, absent cast, missing region, eyeline direction versus blocking, and unmotivated axis flip. Accept reset/cut, offscreen eyeline, no-text reaction, and a same-lane center look. Verify cache-normalized validation and fixed diagnostics without live traffic. Test hard budget refusal.

### Acceptance Criteria

- `v1-08-panel-direction-visual-language` maps compliant mocked LLM output to a schema-valid plan and detects unsupported character references, contradictory eyelines, and missing text regions before publication.

### Verification

- `python -m pytest -q tests/test_panel_direction_generation.py tests/test_generation_gateway.py tests/test_generation_context.py` — generation and legacy gateway cases pass offline.

## Task 4: Isolate deterministic renderer prompt assembly

### Intent

Give a renderer a stable translation of verified visual decisions while keeping lettering, geometry, and dispatch outside direction.

### Implementation Steps

1. In `integrations/panel_prompt.py` introduce `assemble_comfyui_panel_prompt(page: PageDirectionV1, panel_id: UUID) -> ComfyUIPanelPromptV1`. Resolve the requested panel and its typed beat-specific guidance from that page; never read disk, call a service/provider, or use current catalog state.
2. Serialize in fixed order: shot scale, camera angle, visible blocking/looks, action, emotion, then applicable character/location appearance facts and approved style rules. Map known tags to fixed human-readable renderer phrases; append bounded text descriptions as data. For `negative`, render only approved style `avoid` rules in source order with first-seen de-duplication. For mixed evidence include approved design metadata first and text fallback for absent slots. Output required reference metadata (exact pinned asset/approval/digest), sorted stably by kind/subject and immutable version identity, separately from prompt strings. Do not include dialogue, captions, SFX, or text region hints in the image prompt.
3. Return frozen `ComfyUIPanelPromptV1` with a `VisualPrompt`, ordered references, and `template_version=1`. Do not instantiate `RenderRequest` (dimensions and dispatch are downstream); no CLI renderer option in this milestone.

### Required Interfaces and Contracts

- Equal canonical page bytes and panel ID produce identical adapter output. Unavailable approval metadata remains a text-only handoff. Do not include image bytes, renderer workflow graphs, geometry or dispatch settings.

### Requirement Evidence

- Original Request: deterministic renderer-specific adapter, no image generation and no geometric optimization; index case F. `docs/architecture.md` keeps provider/renderer specifics out of public creative contracts.

### Error Handling and Logging

- Missing panel raises a fixed `NotFoundError`; contradictory supposedly validated references are a fixed `InvalidDataError`. No logging inside the pure adapter and no prompt text in callers’ logs.

### Tests

- `tests/test_panel_prompt_adapter.py`: exact positive/negative order, stable Unicode, reordered input rejected or re-canonicalized by codecs, text-only fallback, approved deduped refs, `not_found`, and no dialogue/SFX leakage. Assert adapter tests use no provider, renderer or filesystem doubles.

### Acceptance Criteria

- `v1-08-panel-direction-visual-language` assembles renderer strings only behind this adapter; `PanelDirection` and its codecs contain typed data, and invoking direction does not call this adapter or any renderer.

### Verification

- `python -m pytest -q tests/test_panel_prompt_adapter.py tests/test_boundaries.py` — reproducible renderer output and allowed imports.

## Phase Risks and Mitigations

- Grounded details may exceed a policy budget; refuse pre-dispatch rather than dropping required text and references.
- A cached model decision can outlive a validation change; version schema/template and revalidate against pinned page evidence before reuse.

## Phase Completion Checklist

- Tasks 3–4 meet acceptance and verification.
- Update the applicable checkboxes in the `v1-08-panel-direction-visual-language` index after verified completion.
