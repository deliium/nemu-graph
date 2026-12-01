# Phase 1: Verify render inputs and define API workflow recipes

Plan: [v1-10-comfyui-render-backend](index.md)  
Tasks: 1–2  
Depends on: external milestones v1-06, v1-07, v1-08 and v1-09

## Objective

Produce one deterministic, bounded render request for an exact panel or concept brief, and bind it to a validated, versioned ComfyUI recipe before submission.

## Current-Code Evidence

| Path | Symbols | Why it matters |
|---|---|---|
| `src/nemu_graph/transport/workflow_runtime.py` | `read_direction`, `load_structural_inputs`, `_load_revision`, `read_concept_package` | Verified reads and composition root; build on existing readers rather than loading user-supplied payloads. |
| `src/nemu_graph/integrations/panel_prompt.py` | `assemble_comfyui_panel_prompt`, `ComfyUIPanelPromptV1`, `PanelPromptReferenceV1` | Already projects a single panel's direction, continuity and design, and has lettering exclusion logic. |
| `src/nemu_graph/services/generation_context.py`, `src/nemu_graph/domain/panel_direction.py` | `_context_records`, `DirectionSegmentV1`, `DirectionBeatSnapshotV1` | Confirmed state is separate from missing/disputed slots; a v2 segment binds a specific beat/scene/event tuple. |
| `src/nemu_graph/domain/visual_bible.py`, `src/nemu_graph/services/concept_media.py` | `ConceptBrief`, `VisualBibleEntry`, `verify_concept_references` | Exact version/approval chains and blob-digest verification precedents. |
| `src/nemu_graph/domain/structural_nemu.py`, `src/nemu_graph/repositories/structural_exports.py` | `StructuralManifestV1`, `PanelLayoutV1`, `read_manifest` | Pin the layout the panel belongs to; keep its frame and lettering untouched. |
| `src/nemu_graph/settings.py`, `pyproject.toml` | `Settings.render_backend`, optional dependency groups | Default disabled; baseline workflow resource must also be available in installed wheels. |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/services/render_inputs.py`, `src/nemu_graph/domain/render_drafts.py` | Create | Typed selectors, render parameters, provenance, concept projector and canonical encodings. Keep cross-boundary values in the IO-free domain module; adapters import contracts only through `services.ports`. |
| `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/repositories/structural_exports.py`, `src/nemu_graph/integrations/panel_prompt.py` | Modify | Resolve exact sources, expose a digest-verified layout member, and enforce the existing documented segment isolation. |
| `src/nemu_graph/integrations/comfyui_recipe.py`, `src/nemu_graph/integrations/data/comfyui-baseline-v1.json` | Create | Validate and materialize API-format recipes; ship a built-in-only graph. |
| `src/nemu_graph/repositories/filesystem.py`, `src/nemu_graph/settings.py`, `.env.example`, `pyproject.toml` | Modify | Owned recipe read, optional settings/dependencies, and workflow JSON packaging. |
| `tests/test_render_inputs.py`, `tests/test_comfyui_recipe.py` | Create | Verified input joins, prompt behavior and workflow mapping. |

## Task 1: Project exact panel and concept requests

### Intent

Bind each generation to a single immutable input, with no accidental use of current designs, sibling panels or source lettering.

### Implementation Steps

1. Define frozen `PanelRenderTargetV1(direction_id, structural_manifest_id, page_number, panel_id)` and `ConceptRenderTargetV1(source, brief_id, brief_version, sheet)`. `source` is either a published visual revision UUID or `(concept_run_id, round, planned_brief_package_id)`; make those selectors mutually exclusive. Add tagged `RenderTargetV1`, `RenderParametersV1`, `RenderReferenceV1` and transient `PreparedRenderInputV1`. Seed is explicit unsigned 64-bit; width/height are explicit integer multiples of 8 in `[64, 2048]`. Reject booleans. `RenderReferenceV1` binds an asset version, blob ID, SHA-256, and exact approving entry/decision/variant. Bytes and positive/negative prompts stay in memory.
2. Add a project-bound input resolver in `transport/workflow_runtime.py`. Panel: use the completed direction reader by exact digest and page. Add `StructuralExportRepository.read_page_layout(manifest_id, page_number)` beside `read_manifest`, using the verified member decoder by layout digest, not `lookup_page`. Require matching project, chapter, direction, page and seed digests and exact panel membership in both. Read the canonical page seed through the direction store and use its pinned visual revision, not the current head or narrative base, to verify reference chains and PNG blobs. Fix `_design_lines` in `panel_prompt.py` so a selected v2 segment with empty pin or text digests stays empty; page-wide fallback only for legacy without a selected segment. Bump the prompt recipe version for the changed behavior. Retain direction/page/seed/continuity/structural/layout digests, panel art frame and assembler version as provenance. Raster size is independently requested; the frame is a placement reference only.
3. Concept: load the exact published visual revision and find the exact `ConceptBrief` version, or read `open_concept_read().get_round(run_id, round, "brief")` and require the exact verified `PlannedBriefV1` package ID and brief version. For planned briefs use `SQLiteConceptStore.get_seed` for the registered visual input revision and `concept_reference_package` to project the approved portion of its reference seed. A published brief is approved only through an active entry's approving decision and variant pointing to this exact brief; a planned/pending brief is a draft. A superseded/non-active approval supplies no reference media. Project title, description, constraints and the selected sheet's typed design fields in schema order; validate `sheet` against `design.sheet_kinds` for typed briefs and accept only `general` for legacy briefs. Use approved references for the exact brief/subject when present; for planned briefs allow only recorded `approved_design` references verified against the pinned input revision. Reuse the exact catalog and blob verification rules in `concept_media.py`; never run concept planning or auto-approve/replace a variant.
4. For v2, join the selected segment to exactly one verified `DirectionBeatSnapshotV1` by `(beat_id, scene_id, capture_event_id)`; a missing or inconsistent v2 join is `storage_error`. For canonical v1, keep the existing first-covered-beat selection; if there is no historical capture, include no continuity claims. Project the selected capture only, following `_context_records`' scope checks: stable subject order, confirmed present characters and costume labels, confirmed prop custody involving those characters or that location, and confirmed environment at that location. Omit absent, disputed, missing and inferred state and source evidence. Bind the selected capture digest (or explicit legacy absence) in provenance. Leave the persisted direction and continuity encodings unchanged.
5. Do not serialize source excerpts, text allocations or dialogue/caption/SFX into a prompt. For panels, screen each dynamic positive and negative fragment (including action, emotion, blocking, approved design records and `avoid`, and projected continuity) against the verified seed's verbatim lettering payloads using trimmed NFC strings for comparison. Omit fragments containing a full nonblank payload and also check the final joined prompt, rejecting a match with a fixed diagnostic before dispatch. Do not modify source records. For concepts use only the brief projection from step 3, never scene excerpts or dialogue fields, and use a fixed lettering-excluding negative prompt. Map an absent negative prompt to the empty string before binding. Record canonical source and prompt digests, explicit seed/dimensions, ordered distinct reference pins, and projection versions. Use existing canonical JSON bytes and SHA-256 helpers with a `schema_version: 1` envelope. Bound positive/negative prompt bytes (16 KiB combined) and resolved references (64); fail before dispatch rather than silently truncating required evidence.

### Required Interfaces and Contracts

- Resolve by exact selectors only. Missing approval is valid for baseline panel and concept drafts. Invalid selectors or cross-source mismatches never fall back to the latest artifact.
- Store only stable provenance, digests, and safe typed scalars in the ledger. Keep `PreparedRenderInputV1` and bytes out of CLI DTOs and persisted jobs.

### Requirement Evidence

- Cases A–C in [v1-10-comfyui-render-backend](index.md#requirements-reconciliation); predecessor v1-06 continuity artifact, v1-07 brief/approval lineage, v1-08 published direction, v1-09 structural manifest.

### Error Handling and Logging

- `invalid_data` for invalid size, sheet or selector combinations; `not_found` for absent targets; `storage_error` for a corrupt or self-inconsistent pinned artifact. DEBUG `render_input_verified` with target kind and allowlisted project/revision/digest fields only.

### Tests

- In `tests/test_render_inputs.py`, reuse `tests/support.py::publish_structural_direction_fixture`, the published concept fixture in `tests/test_concept_projection.py`, and `tests/fixtures/chapter-story-plan-sfx.md`. Assert actual Japanese lettering is excluded even when repeated in direction, approved design or continuity text; assert confirmed continuity is included and sibling or disputed facts are excluded. Test a v2 segment with no pins or text while a sibling has both, a missing v2 capture, and canonical v1 without a capture. Cover pinned old approvals, planned/approved/legacy briefs, missing/corrupt blobs, mismatched manifests, and invalid sheet/parameter combinations.

### Acceptance Criteria

- `v1-10-comfyui-render-backend` resolves one verified target only, with deterministic prompt/provenance and no reads of arbitrary paths or writes to creative data.

### Verification

- `python -m pytest tests/test_render_inputs.py tests/test_panel_prompt_adapter.py` with repository socket defaults; all cases pass.

## Task 2: Bind versioned ComfyUI API workflows

### Intent

Keep baseline rendering runnable with stock nodes and make optional conditioning an explicit, reproducible choice.

### Implementation Steps

1. Package one `baseline-v1` recipe in `integrations/data/comfyui-baseline-v1.json`; load its resource bytes in the repository and validate them through the same pure parser as project recipes. Reserve `baseline-v1` so a workspace file never shadows it. Graph: `CheckpointLoaderSimple` → positive/negative `CLIPTextEncode`, `EmptyLatentImage` → `KSampler` → `VAEDecode` → one `SaveImage` with fixed batch size 1. Use Euler, normal scheduler, 20 steps, CFG 7 and denoise 1. Expose checkpoint identifier, positive/negative prompt, seed, width, height and output prefix via typed mappings `(node_id, input_name)`. Bind output prefix to `nemu/<prompt_uuid>`. No models or GPU packages bundled.
2. Add trusted project-local recipes, loaded only by validated logical ID from `.nemu/render-recipes/<id>.json` through `owned_path`; reject symlinks, malformed/oversize JSON (512 KiB), duplicate JSON keys, editor-format graphs, duplicate/conflicting mappings, missing bindable slots and invalid links. Define recipe fields `id`, `version`, `graph`, required scalar bindings, ordered reference bindings (`asset_id`, optional exact `asset_version`, `node_id`, `input_name`), optional capability tags, and one `output_node_id`. Reference bindings match only the exact verified references from Task 1; a UUID-only selector must resolve uniquely. Use a fresh graph copy for each input. Baseline consumes approved design text, never uploads images. A selected image slot must bind or fail; no silent downgrade.
3. Require the single declared output to be stock `SaveImage`; require `filename_prefix` to be the reserved scalar binding on that node, never a literal or link. Use server node metadata to reject other output nodes and remote API nodes before uploads. Bind image slots only to standard `LoadImage.image`; reject unbound `LoadImage` nodes. Preflight first checks `GET /system_stats` for `system.comfyui_version == "0.47.0"` (the pinned upstream source version; this field is a compatibility gate, not commit attestation). Then use `/object_info/{node_class}` to validate declared slots, capability nodes and installed model selections. Do not emit or persist raw preflight responses. Model version is an operator-supplied non-secret label, distinct from the selected checkpoint and not a weights hash. Support LoRA, ControlNet and IP-Adapter through explicitly trusted installed graphs; never auto-install nodes/models. Reuse reference uploads by exact digest in binding order.
4. Extend settings with `NEMU_RENDER_BACKEND=disabled|comfyui` (default disabled) and `NEMU_COMFYUI_BASE_URL` (default `http://127.0.0.1:8188`; HTTP loopback literal only, valid port, no credentials/path/query/fragment). Add bounded connect, request, poll and wait settings (see Phase 2); do not instantiate network clients during config validation. Expose model/model-version and recipe at explicit draft start. Add optional `comfyui` extra for the asynchronous `websockets` client and Pillow, leaving existing `httpx` dependency and base install usable without this extra. Declare JSON package data in `pyproject.toml`. Persist recipe ID/version and SHA-256 of canonical recipe, model label/version, capability tags, output node ID, and the pinned endpoint digest, never endpoint text or the graph.

### Required Interfaces and Contracts

- `load_render_recipe` takes an owned logical ID and provides a validated recipe; `bind_workflow` takes the recipe, prepared transient input, reserved prompt UUID and verified server-side input names, returning one API-format node map.
- Permitted configurable graph values are recipe literals or declared bindings. No filesystem/URL supplied by story content becomes a workflow path. Only preflight/transient data leaves Core for the chosen local endpoint.

### Requirement Evidence

- Cases C–D in [v1-10-comfyui-render-backend](index.md#requirements-reconciliation); Original Request workflow/version/optional conditioning rules and project IO boundaries.

### Error Handling and Logging

- Fixed config/data errors on malformed settings or recipes; fixed `render_unavailable` on unavailable declared nodes/models or missing optional dependencies. DEBUG `render_recipe_verified` with digest and bounded counts; never log graph, checkpoint selector text, endpoint or bytes.

### Tests

- In `tests/test_comfyui_recipe.py`, prove default-off parsing, stock graph, built-in ID reservation, binding determinism, input immutability, malformed graph rejection, extra or redirected output rejection, escapes/symlinks, absent assets, and invalid base URLs. Task 4 tests the server version, output/node metadata and model checks with zero uploads or submissions on failure. Check the built-in resource in an installed wheel.

### Acceptance Criteria

- `v1-10-comfyui-render-backend` produces a stock-node `SaveImage` graph and fails preflight rather than ignoring missing configured conditioning.

### Verification

- `python -m pytest tests/test_comfyui_recipe.py tests/test_boundaries.py`; `python -m pip wheel --no-deps --no-build-isolation --wheel-dir /tmp/opencode/nemu-render-wheel .`; inspect the wheel for `nemu_graph/integrations/data/comfyui-baseline-v1.json`.

## Phase Risks and Mitigations

- Model-produced direction or PNG metadata can carry source text. Use the existing prompt exclusion path, never include the lettering ledger in requests, and scrub output metadata in Phase 3.
- Two catalog records can share a subject or display name. Resolve by versioned IDs and approved lineage; never match image assets by labels or paths.

## Phase Completion Checklist

- Tasks 1–2 acceptance criteria and verification pass.
- Update only the corresponding checkboxes in [v1-10-comfyui-render-backend](index.md).
