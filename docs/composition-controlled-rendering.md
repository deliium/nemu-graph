# Composition-Controlled Manga Storyboard Rendering

Status: design proposal. No renderer, recipe, model, or running container was changed
during this audit. No live ComfyUI job or DeepSeek request was submitted.

## 1. Executive summary

The bus-panel failure is not primarily a prompt-wording problem. The current
pipeline has no representation of scene objects, no spatial prior, and no
pre-render visual check. The bus exists only as free prose inside
`action_focus`; the structured direction, continuity, visual requirements, and
render references contain no bus, no bbox, and no scene sketch. The panel is
also rendered into a portrait raster (`768 x 1152`) even though a bus is a wide
object, so the model fills the frame with the only vertical structure it knows:
buildings.

The smallest viable improvement is:

1. Add a per-panel, immutable **composition plan** that names confirmed objects,
   their semantic types, depth band, coarse placement, and relations.
2. Derive a **scene-content sketch PNG** from confirmed geometry only. This is
   not the Structural Nemu page SVG.
3. Render with **img2img** over that sketch using only stock ComfyUI nodes and
   the already-installed checkpoint. This is the zero-install experiment.
4. If img2img is not reliable enough, move the same sketch to **ControlNet
   scribble**; the core ControlNet nodes are already present, but one SDXL
   ControlNet model must be installed by the operator.
5. Require explicit composition approval before any expensive render.

The recommended first experiment is the existing demo bus panel (page 2, panel
`4ab1afd1-00f1-5ac8-b044-73c89881a1da`) with the same checkpoint, seed, and
`768 x 1152` size as the existing v1/v2 drafts. The only variable should be the
composition condition.

## 2. Evidence and root-cause analysis

### 2.1 What the bus panel actually contains

The demo chapter source is:

> The last bus hisses to the curb. Its doors open, warm light spilling onto the
> wet asphalt.

The published direction page 2 contains one panel:

| Field | Value |
|---|---|
| Panel | `4ab1afd1-00f1-5ac8-b044-73c89881a1da` |
| Shot | `establishing` |
| Angle | `eye_level` |
| Blocking | empty |
| Eyelines | empty |
| Segment subjects | empty |
| Segment location | none |
| Design pins / text | empty |
| `action_focus` | the bus/curb/doors/asphalt sentence above |
| `emotional_intent` | wide establishing shot of the bus at the curb, wet asphalt reflecting warm light from the opening doors |

The story plan's `visual_requirements` for the demo chapter contains only one
entry: character `Aoi`. The bus was not captured as a prop or object requirement.
The direction page therefore has no structured bus identity to project into the
prompt, render references, or layout.

The generated `manga-storyboard-v2` prompt is already semantically correct:

```text
monochrome manga, black and white, inked lineart, screentones, high contrast,
manga panel, establishing shot, eye-level angle, last bus hisses to the curb,
doors open, warm light spilling onto the wet asphalt
```

Both v1 and v2 keep the bus and door phrases. v2 only condenses and deduplicates
them. The failure therefore happens after prompt assembly: the text prompt is
too weak a control for object identity and spatial layout.

### 2.2 Frame facts

The existing drafts record:

| Item | Value |
|---|---|
| Render raster | `768 x 1152` (portrait) |
| Structural panel art frame | `984 x 1536` at `(108, 156)` (portrait) |
| Panel art aspect | `0.641` |
| Recipe graphs | identical stock text2img for v1 and v2 |
| References | empty |
| Seed | 42 |
| Checkpoint | `animagine-xl-3.1.safetensors` |

A portrait raster is a poor prior for a wide vehicle. The model resolves the
tension by turning the vertical space into a building corridor. v2's output is a
narrow urban passage with essentially no bus; v1's output shows a distorted
bus-like form at the upper right, mixed into building geometry. This is
consistent with a missing visual prior plus a frame/subject aspect mismatch, not
with a missing noun in the prompt.

### 2.3 Root causes

1. **No scene-object contract.** `PanelDirectionV1` has shot scale, camera
   angle, character blocking, eyelines, action, and text regions. It has no
   object or prop list, no semantic object types, no bboxes, no depth bands for
   objects, and no spatial relations for objects.
2. **The bus is only prose.** The story plan did not create a `prop` requirement
   for the bus; continuity has no bus; design pins have no bus. There is no
   stable object identity to prompt, cache, reference, or approve.
3. **Text-only conditioning.** The bundled recipes are stock text2img. The model
   has no sketch, depth, lineart, bbox, or reference-image signal. Prompt tokens
   compete with style and shot tags; "bus" can lose to the stronger vertical
   building/street prior.
4. **Portrait frame for a wide subject.** No component decides whether a wide
   vehicle should be a three-quarter view, a small long shot, or a different
   panel template. The renderer simply matches the tall panel raster.
5. **No pre-render review.** The first time the operator sees the composition is
   after an expensive render. There is no cheap "approve or correct the boxes /
   sketch" checkpoint.
6. **Structural SVG is not a scene sketch.** `composition/structural_svg.py`
   draws page frames, shot notes, text reservations, dashed art placeholders,
   and blocking circles. Feeding it to a renderer as a ControlNet image would
   teach the model page furniture, not the scene. It must not be used as a
   scene-content condition.
7. **Reference support is design-only.** `RenderReferenceV1.role` is exactly
   `"approved_design"`. The upload and `LoadImage` binding machinery is reusable,
   but there is no composition-guide role.
8. **ControlNet model presence is not validated.** The recipe layer can express
   `ControlNetLoader`, but preflight only validates the checkpoint choice. A
   missing ControlNet file would fail at execution time, not fail closed before
   dispatch.

### 2.4 Why more prompt work alone will not fix it

The v2 prompt already names the bus, doors, curb, and wet asphalt. It fails
because text tokens do not specify **where** the bus is, **how much** of the
frame it occupies, **what is in front of it**, or **what must not replace it**.
The v1 output demonstrates the same weakness in the opposite direction: the
model produced a bus-like shape but merged it with the building mass. Additional
style tags cannot reliably resolve object identity or layout.

## 3. Information ownership: LLM vs deterministic code vs user

| Information | Current source | Gap | Owner in this design |
|---|---|---|---|
| Shot scale, camera angle | Direction LLM | Available | Copied unchanged into composition |
| Character blocking / eyelines | Direction LLM | Available for characters | Reused; never re-invented |
| Scene action / intent | Direction LLM | Available as prose | Copied verbatim as composition metadata |
| Confirmed characters / props in continuity | Continuity | Available when present | Deterministic projection |
| Location name | Continuity / segment | Often absent | Deterministic projection |
| Scene objects not in continuity (bus, curb, doors) | Free prose only | Missing | Optional compact LLM extraction, grounded in the panel excerpt; or user input |
| Semantic object type | None | Missing | LLM/user proposes from a closed vocabulary |
| Depth band, lane, scale, relations | Character blocking only | Missing for objects | LLM/user proposes; Python validates |
| Bboxes | None | Missing | Deterministic Python geometry from type + lane + depth + scale + framing |
| Horizontal/vertical framing, horizon | None | Missing | Deterministic from shot/angle and subject type |
| Scene sketch | None | Missing | Deterministic Python from confirmed boxes |
| Approval | None | Missing | Explicit user decision record |
| Final render | ComfyUI | Available | Unchanged renderer, new optional condition |

The LLM should never output pixel bboxes, paths, URLs, or text that is not
grounded in the panel excerpt. Python should never invent an object to fill a
required field. Unknown geometry is a valid state.

## 4. Recommended composition data model

### 4.1 `PanelCompositionV1`

The plan is an immutable, content-addressed, derived artifact. It is separate
from the creative direction page and from the structural page layout. A new plan
is created for every correction; the old plan and its approval remain readable.

```json
{
  "schema_version": 1,
  "direction_id": "<sha256 of the direction manifest>",
  "page_number": 2,
  "page_sha256": "<sha256 of the pinned direction page>",
  "seed_sha256": "<sha256 of the pinned direction seed>",
  "structural_manifest_id": "<sha256>",
  "layout_sha256": "<sha256>",
  "panel_id": "4ab1afd1-00f1-5ac8-b044-73c89881a1da",
  "panel_art_frame": {"x": 108, "y": 156, "width": 984, "height": 1536},
  "origin": "fixture",
  "action": "The last bus hisses to the curb. Its doors open, warm light spilling onto the wet asphalt.",
  "shot_scale": "establishing",
  "camera_angle": "eye_level",
  "framing": {
    "horizon_permille": 420,
    "frame_fill_permille": 500,
    "subject_axis": "three_quarter_front",
    "orientation": "portrait"
  },
  "elements": [
    {
      "key": "bus",
      "label": "bus",
      "type": "vehicle",
      "role": "primary_subject",
      "depth": "middle",
      "bbox": {"x0": 120, "y0": 220, "x1": 880, "y1": 720},
      "grounding": "direction",
      "confidence": "confirmed"
    },
    {
      "key": "left_door",
      "label": "opening door",
      "type": "door",
      "role": "prop",
      "depth": "middle",
      "bbox": {"x0": 580, "y0": 280, "x1": 700, "y1": 680},
      "grounding": "direction",
      "confidence": "confirmed"
    },
    {
      "key": "right_door",
      "label": "opening door",
      "type": "door",
      "role": "prop",
      "depth": "middle",
      "bbox": {"x0": 720, "y0": 280, "x1": 840, "y1": 680},
      "grounding": "direction",
      "confidence": "confirmed"
    },
    {
      "key": "curb",
      "label": "curb",
      "type": "curb",
      "role": "environment",
      "depth": "foreground",
      "bbox": {"x0": 0, "y0": 760, "x1": 1000, "y1": 800},
      "grounding": "direction",
      "confidence": "confirmed"
    },
    {
      "key": "asphalt",
      "label": "wet asphalt",
      "type": "road",
      "role": "environment",
      "depth": "foreground",
      "bbox": {"x0": 0, "y0": 780, "x1": 1000, "y1": 1000},
      "grounding": "direction",
      "confidence": "confirmed"
    }
  ],
  "relations": [
    {"subject": "bus", "predicate": "at", "object": "curb"},
    {"subject": "left_door", "predicate": "in_front_of", "object": "bus"},
    {"subject": "right_door", "predicate": "in_front_of", "object": "bus"},
    {"subject": "left_door", "predicate": "part_of", "object": "bus"},
    {"subject": "right_door", "predicate": "part_of", "object": "bus"}
  ],
  "unknown_elements": [],
  "guide": {
    "kind": "derived_line",
    "width": 768,
    "height": 1152,
    "sha256": "<sha256 of the generated PNG>"
  }
}
```

Field rules:

- `bbox` is expressed in integer permille of the panel art frame, origin
  top-left. `0` is the left/top edge and `1000` is the right/bottom edge. This
  avoids floating-point drift in canonical JSON.
- `bbox` may be `null`. A confirmed object with unknown geometry is still
  listed, is allowed in the prompt, and is **not** drawn in the guide. It is
  never replaced by a guessed rectangle.
- `type` is a closed vocabulary: `character`, `vehicle`, `animal`, `building`,
  `road`, `sidewalk`, `curb`, `door`, `window`, `street_furniture`, `prop`,
  `environment`, `other`. `label` carries the specific noun.
- `role` is `primary_subject`, `secondary_subject`, `prop`, `environment`, or
  `background`.
- `depth` is `foreground`, `middle`, or `background`.
- `grounding` is `direction`, `continuity`, `story_plan`, `artist`, or
  `llm_inferred`. `confidence` is `confirmed` or `inferred`.
- A `confirmed` element must have at least one grounding source whose text
  literally contains the label, or an explicit artist edit. An `inferred`
  element may describe background atmosphere but is not drawn as an object and
  is not allowed to become a required schema field.
- `shot_scale` and `camera_angle` must equal the pinned direction panel. The
  composition plan may not silently redirect the panel; a different angle needs
  a new direction or a redirect, preserving creative provenance.
- `guide.sha256` binds the exact raster. A new sketch creates a new plan.
- `unknown_elements` lists labels that are confirmed but lack geometry, or
  labels whose identity is ambiguous. They are metadata only; they are not
  rendered.
- `part_of` is the object-part relation. It is separate from a spatial
  predicate such as `in_front_of`: doors can be both parts of a bus and visually
  in front of its body. A subject may have at most one `part_of` parent.

### 4.2 Approval

Approval is a separate record, following the existing concept-approval
separation:

```json
{
  "schema_version": 1,
  "decision_id": "<uuid>",
  "composition_id": "<sha256 of the plan>",
  "guide_sha256": "<sha256 or null>",
  "action": "approve",
  "reviewer_id": "<uuid>",
  "note": null
}
```

A render that names a composition must resolve an `approve` record for that
exact composition digest and guide digest. Editing a sketch or moving a box
creates a new plan digest; the old approval does not silently transfer.

### 4.3 Deterministic geometry rules

The LLM/user proposes semantic anchors, not pixels:

```text
type, label, role, depth, lane, scale, relations
```

Python derives the bbox and framing:

| Input | Rule |
|---|---|
| `lane` | left third, center third, or right third of the art frame |
| `depth` | foreground = lower/larger band, middle = center band, background = upper/smaller band |
| `scale` | small/medium/large controls width/height fraction within the lane/depth band |
| `subject_axis` | `toward`, `away`, `ltr`, `rtl`, `three_quarter_front`, `diagonal` |
| `shot_scale` | establishing/wide -> smaller frame fill; close -> larger frame fill |
| `camera_angle` | high -> lower horizon; low -> higher horizon; eye-level -> centered |
| `type` | priors for aspect ratio and primitive shape (vehicle wide, door tall, curb line, road plane) |

This is the key cost saving: the LLM does not need to estimate coordinates, and
the geometry is cheap, deterministic, and testable. The bus case only needs
`{type: vehicle, label: bus, role: primary_subject, depth: middle, lane: center,
scale: large, subject_axis: three_quarter_front}`.

### 4.4 Scene sketch vs page layout

| Property | Structural Nemu SVG | Scene-content sketch |
|---|---|---|
| Scope | Whole page | One panel art rectangle |
| Contents | panel borders, gutters, shot note, text boxes, blocking circles, placeholder art | confirmed object outlines/fills only |
| Format | vector SVG | 8-bit grayscale PNG |
| Identity | `pages/exported/structural-nemu/svg/<sha>.svg` | `.nemu/composition/guides/<sha>.png` |
| Consumer | human storyboard review, page composition | img2img / ControlNet |
| Text | contains source lettering | never contains text, dialogue, or labels |
| Page placement | yes | no |

The scene sketch uses the structural layout only for its **art rectangle
coordinates**. It never copies the SVG or its page furniture.

## 5. Minimal integration architecture

```text
published PageDirectionV1 + StructuralPageLayoutV1 + StoryPlan/continuity
                         |
                         v
          composition proposal (deterministic, optional LLM, or artist)
                         |
                         v
          PanelCompositionV1  (immutable, content-addressed)
                         |
              +----------+-----------+
              |                      |
              v                      v
      CompositionApprovalV1    scene sketch PNG
              |                      |
              +----------+-----------+
                         v
        PreparedRenderInputV1 + composition_guide reference
                         |
                         v
        recipe: img2img (stock) or ControlNet (core nodes)
                         |
                         v
        RenderJob / RenderManifest pins plan + guide digests
```

### 5.1 New and changed modules

| Layer | Change | Notes |
|---|---|---|
| `domain/panel_composition.py` | New pure models, codec, digest, validation | No IO, no renderer types |
| `scene_sketch/guide_png.py` | New pure deterministic PNG encoder | Separate package from `layout/` and `composition/`; depends on `domain` only |
| `services/composition_plans.py` | Proposal, bbox derivation, grounding validation, prompt fragments | Transport-neutral |
| `repositories/composition_plans.py` | Immutable plan, guide, approval storage | Use `Workspace` and `owned_path` |
| `domain/render_drafts.py` | Add composition-guide reference role and optional provenance fields | Old rows remain readable |
| `domain/render_recipes.py` | Add role-based reference binding for the guide | Old recipes unchanged |
| `composition/` | Do not add scene sketches here | Page composition stays separate |
| `transport/render_runtime.py` | Resolve approved composition, verify guide, add reference/provenance | No workflow change |
| `transport/render_runtime.py` | New recipe selection and CLI options | `--composition-id` |
| `integrations/comfyui.py` | Validate ControlNet model choices and declared model requirements | Fail closed before dispatch |
| `transport/local_api_models.py`, `local_api_commands.py` | Composition snapshot/approval commands; composition id on panel render | Reuse snapshot staging |
| `plugins/krita/` | Import guide, export sketch, approve, render | Host-side only |

### 5.2 Render reference and recipe binding

The existing upload path (`_upload_references`, `_probe`, `_upload`) already
verifies SHA-256, PNG framing, deterministic filenames, and reuse by digest. It
should be reused for the guide.

Extend the reference contract with a role:

```python
class RenderReferenceV1(FrozenDomainModel):
    role: Literal["approved_design", "composition_guide"]
    asset: VersionRef
    blob_id: UUID
    sha256: Sha256
    entry: VersionRef | None = None
    approval: VersionRef | None = None
    variant: VersionRef | None = None
```

A validator enforces `entry/approval/variant` for `approved_design` and permits
them to be absent for `composition_guide`. For recipes, use a role-based
reference binding:

```json
{
  "node_id": "4",
  "input_name": "image",
  "role": "composition_guide"
}
```

`materialize_graph` resolves that binding from the prepared composition guide
and sets the uploaded name. This avoids generating a per-composition recipe
file and keeps the recipe reusable across panels. Existing reference bindings
continue to use `asset_id`/`asset_version`.

### 5.3 Provenance and cache behavior

- Composition plan ID = SHA-256 of canonical JSON.
- Guide ID = SHA-256 of the exact PNG bytes.
- `PreparedRenderInputV1` includes the guide reference. Its `value_digest`
  therefore changes when the plan or guide changes.
- `_request_fingerprint` already hashes the full prepared input plus recipe and
  endpoint. A changed composition cannot reuse an existing draft; it raises
  `workflow_conflict` for the same draft ID. A new draft ID is required.
- Add optional `composition_id`, `composition_guide_sha256`, and
  `composition_plan_sha256` to render provenance and manifest. Old manifests
  parse because the fields are optional.
- Existing v1/v2 recipes, prompt profiles, drafts, media, and manifests are not
  migrated or rewritten.
- The guide is uploaded with the existing `overwrite=false` and hash-probe
  logic, so identical guide bytes are reused and changed bytes are rejected.

## 6. Conditioning approaches

| Approach | Composition control | Identity control | ComfyUI 0.15.0 status | Cost / risk | Verdict |
|---|---|---|---|---|---|
| **img2img over a guide** | Medium-high when denoise is low; shape is loosely preserved | Medium | Stock `LoadImage` + `VAEEncode`; no new nodes/models | Cheapest; may preserve sketch artifacts or soften style | **Stage 1, zero-install experiment** |
| **ControlNet scribble** | High; designed for rough guides | Medium | Core `ControlNetLoader` + `ControlNetApplyAdvanced` present; model absent | One SDXL model (~2.5 GB); best with crude guide | **Stage 2, recommended reliable path** |
| **ControlNet lineart** | High; precise lines | Medium | Same core nodes; model absent | Less forgiving of crude auto-guides; best for artist line sketch | Use for artist sketches |
| **ControlNet depth** | Medium; gross depth/occlusion | Low-medium | Same core nodes; model absent | Extra model; deterministic depth map is an approximation | Optional fallback |
| **Reference-image / IP-Adapter** | Low | High for a known subject | Custom node and models absent | New custom node + CLIP vision + IPAdapter models; overkill for a generic bus | Not in first stage; later for character identity |
| **Regional prompt (`ConditioningSetArea`)** | Medium; semantic placement only | Low | Core nodes present; no model | No shape control; dynamic area bindings needed | Optional cheap supplement |
| **Prompt weights/styles only** | Low | Low | Already used | Already demonstrated insufficient | Not sufficient |

Recommendation:

- Start with **img2img over a deterministic guide** because it needs no download
  and immediately exercises the composition data model.
- Make **ControlNet scribble** the production target if img2img is not reliable.
  Scribble tolerates the simple primitives a deterministic generator can draw.
- Use **lineart** when the condition is an artist-drawn clean sketch.
- Keep **depth** and **IP-Adapter** out of the smallest path.

## 7. ComfyUI compatibility and environment audit

Audit performed read-only against the running `comfyui-gfx1151` container and
`/system_stats` / `/object_info`:

| Item | Observed |
|---|---|
| ComfyUI version | `0.15.0` |
| PyTorch | `2.9.1+rocm7.2.0` |
| Launch | `main.py --listen 0.0.0.0 --use-flash-attention --gpu-only` |
| GPU | AMD Radeon Graphics, `gfx1100` reported by PyTorch |
| VRAM total | 16,445,411,328 bytes (~15.3 GiB) |
| VRAM free at audit | 8,905,440,768 bytes (~8.3 GiB) |
| Torch VRAM allocated | 7,428,112,384 bytes |
| Custom nodes | `ComfyUI-GGUF`, `ComfyUI-Manager` only |
| ControlNet models | none (`models/controlnet` contains only a placeholder) |
| IP-Adapter / CLIP vision models | none installed |
| ControlNet nodes | core `ControlNetLoader` and `ControlNetApplyAdvanced` exist |
| `ControlNetLoader` choices | empty list at audit |

Compatibility constraints:

1. **`--gpu-only` leaves no CPU offload.** SDXL plus a 2.5 GB ControlNet at
   `768 x 1152` may approach the ~8.3 GiB free ceiling. Do not assume the
   existing container can hold it. A separate ComfyUI instance with
   `--normalvram` or `--lowvram` is the safer operational comparison, but the
   running container must not be altered by this work.
2. **No ControlNet model is installed.** A ControlNet recipe must fail closed
   with `render_unavailable` before dispatch when the selected
   `control_net_name` is absent. Extend preflight to validate
   `/object_info/ControlNetLoader` choices and any declared model requirements.
   Concrete SDXL options to evaluate are the xinsir `controlnet-scribble-sdxl-1.0`
   and `controlnet-lineart-sdxl-1.0` checkpoints (or equivalent SDXL ControlNet
   files). Verify the model license and exact filename before documenting an
   install.
3. **No preprocessors are installed.** Do not depend on `comfyui_controlnet_aux`
   or a lineart/scribble/depth preprocessor. The guide is already the final
   conditioning raster.
4. **Reference upload and `LoadImage` are available.** The existing PNG upload
   path and `LoadImage` node are sufficient for the guide.
5. **Core regional prompting is available.** `ConditioningSetAreaPercentage`,
   `ConditioningCombine`, and `ConditioningSetMask` exist, but dynamic areas
   need new bindings and are not part of the first experiment.

### 7.1 Recipe shapes

**img2img, stock nodes only:**

```text
CheckpointLoaderSimple
  -> CLIPTextEncode (positive)
  -> CLIPTextEncode (negative)
  -> LoadImage (composition guide)
  -> VAEEncode (guide, checkpoint VAE)
  -> KSampler (denoise 0.55-0.65, 20 steps, euler/normal, CFG 7)
  -> VAEDecode
  -> SaveImage
```

The guide must be generated at the exact requested render size so the VAE latent
matches the requested dimensions. If the guide is generated at a different size,
add a stock `ImageScale` node with explicit dimensions or generate a size-bound
guide.

**ControlNet scribble:**

```text
CheckpointLoaderSimple
  -> CLIPTextEncode (positive)
  -> CLIPTextEncode (negative)
  -> LoadImage (composition guide)
  -> ControlNetLoader (literal control_net_name)
  -> ControlNetApplyAdvanced (positive, negative, image, strength 0.6-0.9)
  -> EmptyLatentImage (width, height)
  -> KSampler (denoise 1.0, 20 steps)
  -> VAEDecode
  -> SaveImage
```

For an artist sketch, ControlNet lineart with strength 0.8-1.0 is the preferred
variant. Combining a low-denoise img2img latent with ControlNet is possible but
should be a later experiment.

## 8. Krita sketch supply and approval

The Krita plugin is an HTTP client and must never import Core, SQLite, or
LangGraph. It already has the right primitives:

- `plugins/krita/nemugraph/krita_host.py::export_png` exports the current
  document to a private PNG with explicit RGBA/sRGB settings.
- `LocalApiCommands.stage_snapshot` stages a bounded, hash-verified PNG and
  returns a snapshot receipt.
- `PanelRenderCommandV1` already starts a panel render with an exact expected
  head, page, and panel.
- `ConceptSnapshotCommandV1` demonstrates the staged-image-to-workflow pattern.

Minimal flow:

1. Core publishes the derived guide. The operator can open it in Krita via an
   explicit import action, or Core writes a preview path that the plugin reads
   through a verified artifact route.
2. The plugin creates a new panel-sized composition document containing only the
   guide (no page borders, no text). The artist traces, corrects, or replaces
   it.
3. The plugin flattens/exports the composition layer to PNG via `export_png`.
4. The plugin stages the PNG with the existing snapshot endpoint or a renamed
   composition-snapshot endpoint. Core verifies size, SHA-256, PNG framing, and
   dimensions.
5. The plugin sends a new `CompositionSnapshotCommandV1` (or an approval command
   carrying the snapshot ID). Core creates a **new** composition plan whose
   `guide.kind` is `artist_sketch` and whose guide digest is the exported PNG.
   The original plan is unchanged.
6. The artist explicitly approves the new plan. Approval is a separate command;
   editing or exporting a sketch never auto-approves it.
7. `PanelRenderCommandV1` gains an optional `composition_id`; the plugin sends it
   only after approval.

The plugin does not read or write `.kra` bytes through Core. Core never opens the
artist's `.kra`; only the explicit PNG export crosses the boundary. The page
layout SVG is never imported as a composition sketch.

## 9. Offline testing strategy

Default tests must remain offline, socket-blocked, and deterministic.

### 9.1 Unit and golden tests

- `tests/test_panel_composition.py`
  - canonical encoding and digest stability;
  - bbox bounds, permille validation, null geometry;
  - confirmed elements require grounding;
  - inferred/unknown elements never become required objects;
  - copied shot/angle must match the direction;
  - new plan on correction, old plan/approval unchanged.
- `tests/test_scene_sketch.py`
  - exact PNG bytes/hash for a fixed plan;
  - no text, no page borders, no labels in the raster;
  - guide dimensions equal requested render dimensions;
  - confirmed-only rendering; unknown bbox produces no shape;
  - deterministic output across repeated calls.
- `tests/test_composition_render_inputs.py`
  - approved composition adds exactly one guide reference;
  - unapproved composition is rejected;
  - guide SHA/path/dimensions are verified;
  - request fingerprint changes with plan/guide;
  - existing v1/v2 prepared inputs are byte-identical when no composition is
    requested.
- `tests/test_composition_recipes.py`
  - img2img and ControlNet graph shapes;
  - role-based guide binding;
  - missing guide fails closed;
  - ControlNet model name is literal and part of recipe digest;
  - no extra `SaveImage`, no arbitrary path.
- `tests/test_comfyui_composition_backend.py`
  - fake `/object_info` includes ControlNet nodes;
  - missing `control_net_name` choice -> `render_unavailable` before `/prompt`;
  - guide upload uses the same digest probe and rejects changed bytes;
  - bound workflow contains the expected `LoadImage`/`VAEEncode` or
    `ControlNetApplyAdvanced` nodes.
- `tests/test_local_api_composition.py`
  - snapshot staging, digest mismatch, size/dimension rejection;
  - approval requires explicit action;
  - panel render with composition requires approval and expected head.
- `tests/test_krita_composition_contract.py`
  - host-free plugin command serialization;
  - guide import/export path handling;
  - no `.kra` read/write by Core.

Use the existing bus fixture and harness:

- `tests/fixtures/direction/seed-page-2.json`
- `tests/support.publish_structural_direction_fixture`
- `tests/test_panel_prompt_adapter.py::_bus_page`
- `tests/test_render_inputs.py::panel_context`

Golden guide PNGs should be small (for example `128 x 192`) to keep binary
fixtures reviewable; the production guide generator is size-parameterized.

### 9.2 Offline suite and gates

```sh
python -m pytest -q tests/test_panel_composition.py tests/test_scene_sketch.py \
  tests/test_composition_render_inputs.py tests/test_composition_recipes.py \
  tests/test_comfyui_composition_backend.py tests/test_local_api_composition.py \
  tests/test_krita_composition_contract.py
ruff check src tests
mypy src
```

No live ComfyUI job is part of the default suite. A single opt-in live check may
be added following `tests/test_comfyui_live.py` conventions and recorded as
`NOT TESTED` until a compatible model is installed.

### 9.3 Bus-panel A/B acceptance

Use the existing bus panel and keep checkpoint, seed, and raster size fixed:

| Run | Condition |
|---|---|
| A | `manga-storyboard-v2` text2img (existing baseline draft) |
| B | `manga-storyboard-v2` prompt + deterministic guide, img2img denoise 0.6 |
| C | same guide, ControlNet scribble strength 0.8, denoise 1.0 (after model install) |

Review rubric, scored 0-2 each:

1. Is a bus recognizable as the primary subject?
2. Are the opening doors visible?
3. Is the curb / wet asphalt relationship readable?
4. Is the bus free of building-mass blending?
5. Is the manga linework/style still acceptable?
6. Does the output avoid unwanted page borders or multiple panels?

Record draft IDs, manifests, prompt hashes, workflow hashes, and the reviewer's
scores. Do not mutate or delete the existing v1/v2 drafts.

## 10. Staged implementation plan

### Stage 0: Freeze and baseline (read-only)

- Record the existing bus v1/v2 drafts, manifests, prompts, and rendered images.
- Confirm no model or recipe changes are needed for the baseline.
- Define the A/B rubric above.

Exit: baseline evidence is recorded; no files change.

### Stage 1: Composition model, guide, and zero-install img2img

- Add `domain/panel_composition.py` with codec/digest/validation.
- Add `scene_sketch/guide_png.py` with a pure deterministic PNG encoder. Add
  `scene_sketch` to the `tests/test_boundaries.py::ALLOWED` table with
  `{"domain"}` only.
- Add `services/composition_plans.py` for bbox derivation and grounding.
- Add `repositories/composition_plans.py` for immutable plans, guides, and
  approvals.
- Add CLI `composition show|propose|guide|approve`; the first bus plan may be
  supplied as a fixture/JSON, with no LLM call.
- Add the `composition_guide` reference role and role-based recipe binding.
- Add an img2img recipe using stock nodes.
- Render run B and compare with A.

Exit: the bus panel is rendered with a user-approved guide; the existing v1/v2
outputs and manifests are untouched. If B is clearly better, this is the
smallest viable improvement. If B is weak, proceed to Stage 2.

### Stage 2: ControlNet scribble / lineart

- Add a ControlNet recipe using core nodes.
- Extend preflight to validate `control_net_name` choices and declared models.
- Operator installs one SDXL scribble model (and optionally lineart); this work
  does not download it.
- Render run C and compare with B.

Exit: ControlNet render either replaces or supplements img2img, with a
documented VRAM measurement. If VRAM is insufficient under `--gpu-only`, record
the constraint and use a separate `--normalvram` instance for the comparison;
do not alter the running container.

### Stage 3: Optional LLM composition proposal

- Add a compact composition proposal stage using the existing generation
  gateway, or a CLI-only planner that is explicitly invoked.
- The stage returns semantic elements only; Python derives bboxes.
- Ground every confirmed label in the panel excerpt/action/continuity or user
  input; reject ungrounded objects.
- Cache by direction/page/panel and prompt digest; no re-call on replay.
- Run only for panels without sufficient structured object coverage; batched per
  page is preferred to per-panel calls.
- Add a fixture planner for offline tests.

Exit: the bus panel can be proposed without hand-authored JSON, with a measured
token delta and no regression on character-only panels.

### Stage 4: Krita sketch workflow

- Add composition snapshot/approval commands and a `composition_id` option on
  panel render.
- Add plugin actions to import the guide, export a corrected sketch, approve,
  and render.
- Keep `.kra` bytes host-only; verify all PNGs by digest and dimensions.

Exit: offline plugin contract tests pass; a manual Krita flow is documented and
smoke-tested by the operator.

### Stage 5: Documentation and acceptance

- Document the new recipes, CLI, API, and approval flow.
- Clarify in `docs/structural-nemu.md` and `docs/comfyui-rendering.md` that the
  Structural SVG is not a scene sketch.
- Add the bus result and hashes to the appropriate evidence record.
- Keep `baseline-v1`, `manga-storyboard-v1`, and `manga-storyboard-v2` frozen.

Exit: docs and offline gates pass; v1/v2 remain reproducible.

## 11. Token and GPU impact

### 11.1 Token usage

Measured in the demo project's generation journal:

- 7 completed direction calls: 7,490 input tokens, 604 output tokens, 8,094
  total, about 1,156 tokens/page.
- A separate compact composition pass is estimated at 350-600 input tokens and
  50-150 output tokens per object-bearing page. For one bus panel, that is under
  roughly 750 tokens.
- If the chapter has 7 pages and every page needs a pass, the worst case is
  roughly 3-5k tokens per chapter, or about 40-60% of the current direction
  budget. In practice, run it only for panels with unrepresented objects; one or
  two calls per chapter is the expected case.
- If composition is folded into the existing direction call in a later schema
  revision, the estimated output increase is 40-100 tokens/page plus a small
  schema/instruction increase, roughly 10% of the direction budget.
- Stage 1 with a hand-authored/fixture composition costs **zero** LLM tokens.
- Render prompt growth is small: a confirmed-object clause list is typically
  20-50 tokens per panel.

At the demo's observed cost (about 815 tokens for `$0.0004362`), a 3-5k-token
composition pass is on the order of a few tenths of a cent per chapter.

### 11.2 Local GPU workload

- img2img adds one VAE encode and otherwise uses the same 20-step SDXL sampling
  graph. Expect a small increase over text2img, not a new class of cost.
- ControlNet adds one model load (~2.5 GB fp16 for SDXL) and a residual per
  sampling step. Expect a moderate sampling-time increase and a real VRAM
  increase.
- At audit, only ~8.3 GiB of 15.3 GiB was free, with `--gpu-only`. ControlNet
  may OOM or force model eviction. Use fp16/fp8, close other GPU consumers, or
  compare in a separate `--normalvram` instance. Do not alter the running
  container as part of this design.
- Guide generation is CPU-only, deterministic, and proportional to the render
  area; it should be well under a second at `768 x 1152`.
- No additional ComfyUI jobs are created by composition proposal or approval.
  Only an explicit render starts a job. Existing published drafts remain
  readable without ComfyUI.

## 12. Risks and open questions

1. **img2img may be too soft.** A crude guide at denoise 0.6 can be partially
   ignored. The A/B result decides whether ControlNet is mandatory.
2. **ControlNet model/VRAM availability.** The model is not installed and the
   free VRAM margin is thin. The operator must install and measure; the code
   must fail closed when absent.
3. **LLM object hallucination.** The proposal schema must reject labels not
   grounded in the panel excerpt, and the user must approve. Unknown geometry
   must remain unknown.
4. **Frame mismatch remains.** Composition can choose a three-quarter view, but
   a tall panel is still a poor fit for a side-on bus. A future layout/template
   decision may be needed; that is outside this smallest fix.
5. **Prompt leakage.** The guide must contain no text or dialogue. Prompt
   fragments must continue to pass the existing lettering screen.
6. **Style drift.** The guide may make the image look like a sketch or trace.
   Test both img2img and ControlNet settings; keep the v2 style anchor.
7. **Model licensing.** Verify the selected ControlNet model's license before
   shipping it in a documented setup.
8. **ComfyUI version drift.** The docs mention `0.47.0`; the installed server is
   `0.15.0`. Both expose the stock endpoints used here, but live acceptance must
   be recorded against the actual version.

## 13. Appendix: first experiment commands and graph sketch

The exact command spelling is illustrative; the implementation plan should match
the existing CLI conventions.

```sh
# 1. Show the proposed composition for the bus panel (Stage 1 may use a fixture).
nemu composition propose \
  --project-root ./demo-manga \
  --direction-id <direction-sha256> \
  --page 2 --panel-id 4ab1afd1-00f1-5ac8-b044-73c89881a1da \
  --planner fixture --composition-input tests/fixtures/composition/bus-panel.json

# 2. Render the deterministic guide at the render size.
nemu composition guide \
  --project-root ./demo-manga \
  --composition-id <composition-sha256> \
  --width 768 --height 1152 > /tmp/bus-guide.png

# 3. Approve the exact plan and guide.
nemu composition approve \
  --project-root ./demo-manga \
  --composition-id <composition-sha256> \
  --reviewer-id <uuid>

# 4. Render only after approval.
nemu render panel \
  --project-root ./demo-manga --draft-id <new-uuid> \
  --direction-id <direction-sha256> \
  --structural-manifest-id <manifest-sha256> \
  --page 2 --panel-id 4ab1afd1-00f1-5ac8-b044-73c89881a1da \
  --composition-id <composition-sha256> \
  --recipe manga-storyboard-v3-img2img \
  --model animagine-xl-3.1.safetensors --model-version animagine-xl-3.1 \
  --seed 42 --width 768 --height 1152
```

The first graph is deliberately small:

```text
1 CheckpointLoaderSimple(animagine-xl-3.1.safetensors)
2 CLIPTextEncode(positive)
3 CLIPTextEncode(negative)
4 LoadImage(<composition guide reference>)
5 VAEEncode(4, 1:2)
6 KSampler(seed=42, steps=20, cfg=7, euler, normal,
           denoise=0.60, model=1:0, positive=2, negative=3, latent=5)
7 VAEDecode(6, 1:2)
8 SaveImage(7)
```

The ControlNet variant replaces `5/6` with:

```text
4 LoadImage(<guide>)
5 ControlNetLoader(<installed SDXL scribble model>)
6 ControlNetApplyAdvanced(positive=2, negative=3, control_net=5, image=4,
                          strength=0.80, start_percent=0.0, end_percent=1.0)
7 EmptyLatentImage(768, 1152)
8 KSampler(seed=42, steps=20, cfg=7, euler, normal, denoise=1.0,
           model=1:0, positive=6:0, negative=6:1, latent=7)
9 VAEDecode(8, 1:2)
10 SaveImage(9)
```

The smallest useful test is not a new pipeline. It is one approved bus
composition, one deterministic guide, and one paired render against the existing
v2 draft.

## 14. Stage 1 implementation status

Stage 1 is implemented as the zero-install composition path. It adds:

- `PanelCompositionV1` and `CompositionApprovalV1` in
  `domain/panel_composition.py`;
- a pure deterministic grayscale PNG sketch generator in
  `scene_sketch/guide_png.py`;
- validation, grounding, and prompt projection in
  `services/composition_plans.py`;
- immutable plan, guide, and approval storage in
  `repositories/composition_plans.py`;
- `nemu composition propose|sketch|show|guide|approve`;
- `manga-composition-img2img-v1`, which binds one `composition_guide` role to
  `LoadImage`, uploads the exact guide, checks its dimensions in preflight, and
  propagates an explicit integer-permille denoise to `KSampler`;
- type-level vehicle/opening primitives, `part_of` object-part relations, and
  `subject_axis`-aware vehicle silhouettes (see section 15).

Composition storage lives under `.nemu/composition/{plans,guides,approvals}`.
Nothing in a published Direction, StoryPlan, Structural Nemu, render draft, or
creative revision is rewritten. Existing `baseline-v1`, `manga-storyboard-v1`,
and `manga-storyboard-v2` recipes are unchanged.

The demo bus panel was proposed as:

- composition: `401bee6e744291690af981a553277cec7670599a1dfce8d00e98d3a44a148b27`
- guide: `942f5b7a312ed3428e9e0107b47926cc18acd4c96266c71959ae9d7ccc3befeb`
  (`768 x 1152`, 8-bit grayscale PNG)

At proposal time the approval status is `unapproved`; a render is refused until
an operator runs the explicit `approve` command.

### 14.1 Commands

```sh
# Validate a proposal, generate its guide, and publish the plan.
nemu composition propose \
  --project-root demo-manga \
  --direction-id 3632f82ab4eb05e026a7533c4f06f4620fa50d11a62161bff06655bbae06eca3 \
  --structural-manifest-id 22bd2f2a78da8e989b829be5ee03d8d667c57b39da76e7528df3c6973c3272fb \
  --page 2 --panel-id 4ab1afd1-00f1-5ac8-b044-73c89881a1da \
  --composition-input tests/fixtures/composition/bus-panel.json \
  --width 768 --height 1152

# Inspect the exact plan, guide digest, and approval state.
nemu composition show \
  --project-root demo-manga \
  --composition-id 401bee6e744291690af981a553277cec7670599a1dfce8d00e98d3a44a148b27

# Write the exact guide PNG to stdout.
nemu composition guide \
  --project-root demo-manga \
  --composition-id 401bee6e744291690af981a553277cec7670599a1dfce8d00e98d3a44a148b27 \
  > /tmp/bus-guide.png

# Record explicit operator approval. Use a real reviewer UUID.
nemu composition approve \
  --project-root demo-manga \
  --composition-id 401bee6e744291690af981a553277cec7670599a1dfce8d00e98d3a44a148b27 \
  --reviewer-id <REVIEWER_UUID>
```

### 14.2 Known img2img limitations

A denoise around `0.40-0.65` is experimental. Low denoise preserves the guide's
coarse placement but can preserve sketch fill/edges as visible artifacts; high
denoise can ignore the guide and regress to the text-only failure. A coarse
guide supplies position, scale, and gross silhouette only. It does not guarantee
object identity, perspective, fine detail, line quality, or manga style. The
portrait canvas still constrains a wide vehicle: the bus must occupy a bounded
horizontal band inside the portrait panel. Offline tests prove determinism,
authorization, bindings, and dimension checks; they do not prove artistic or
semantic fidelity. That must be judged from actual generated images.

### 14.3 One controlled live A/B experiment

> Superseded by section 15.6. The command below records the first Stage 1 run
> against the original flat guide. Do not reuse `401bee6e...` for a corrected
> guide: the new guide has a new digest and needs a new approval.

Use the existing bus panel. Keep checkpoint, seed, and raster exactly fixed.

- A: existing `manga-storyboard-v2` draft
  `e1605ba5-271c-4cdc-a65e-8e5fc4644986` (do not mutate it).
- B: new draft id `9f0c1e7a-2c3d-4f56-8a90-123456789abc`, composition recipe,
  same model/seed/size, denoise `0.60`.

```sh
nemu render panel \
  --project-root demo-manga \
  --draft-id 9f0c1e7a-2c3d-4f56-8a90-123456789abc \
  --direction-id 3632f82ab4eb05e026a7533c4f06f4620fa50d11a62161bff06655bbae06eca3 \
  --structural-manifest-id 22bd2f2a78da8e989b829be5ee03d8d667c57b39da76e7528df3c6973c3272fb \
  --page 2 --panel-id 4ab1afd1-00f1-5ac8-b044-73c89881a1da \
  --composition-id 401bee6e744291690af981a553277cec7670599a1dfce8d00e98d3a44a148b27 \
  --recipe manga-composition-img2img-v1 \
  --model animagine-xl-3.1.safetensors --model-version animagine-xl-3.1 \
  --seed 42 --width 768 --height 1152 --denoise 0.60
```

Read both published media with `nemu render media` and score the rubric in
section 9.3. Record draft IDs, manifests, prompt hashes, workflow hashes, and
guide digest. Do not alter or delete the v1/v2 drafts.

## 15. Stage 1 img2img audit and guide correction

This section records the post-render audit of draft
`62f2557e-adc5-4e7a-9a9e-20276dfbc496` (prompt
`a42f586b-6910-559a-9f4a-0473f5689a5d`) and the minimal correction that
followed. No published draft, approved composition, recipe, or model was
modified or deleted.

### 15.1 The submitted ComfyUI graph was correctly connected

The exact graph was read back from ComfyUI `0.15.0` `/history` and its
canonical SHA-256 was compared with the manifest:

| Check | Observed |
|---|---|
| Manifest workflow digest | `dca42f0fe731060cb14b727ea07c1b2b1639c24c4ece1b000e3ed9d8969b6f80` |
| Reconstructed history digest | `dca42f0fe731060cb14b727ea07c1b2b1639c24c4ece1b000e3ed9d8969b6f80` |
| `LoadImage` | `nemu-references/a42f.../942f5b7a...png` |
| Uploaded guide bytes | SHA-256 `942f5b7a...`; exact bytes verified through `/view` |
| `ImageScale` | `768 x 1152`, `lanczos`, `crop=disabled` |
| `VAEEncode` | `pixels=[5,0]`, `vae=[1,2]` |
| `KSampler` | `latent_image=[6,0]`, `model=[1,0]`, `positive=[2,0]`, `negative=[3,0]` |
| Denoise | exactly `0.6` (`600` permille) |
| `VAEDecode` | `samples=[7,0]`, `vae=[1,2]` |
| `SaveImage` | `images=[8,0]` |
| LoadImage bypass | none: `LoadImage` feeds only `ImageScale` |
| Guide-to-output bypass | none: `SaveImage` cannot reach node `4` or node `6` |

The output file `a42f586b-..._00001_.png` had SHA-256
`f1bde6aebcff159798c3427d23cd0ed961c46a680803edb446f3bed24b84b8e5`,
exactly the manifest's `response_sha256`. The published media id
`fcf2fc303ae0b02b7acf8e8f7c0f06d1dba705786244787b4fe275d01d82f3e1` is the
sanitized re-encode of that same image. The two files are pixel-identical; the
published PNG is not the uploaded guide.

Actual positive conditioning:

```text
monochrome manga, black and white, inked lineart, screentones, high contrast,
manga panel, establishing shot, eye-level angle, last bus hisses to the curb,
doors open, warm light spilling onto the wet asphalt, bus (vehicle),
doors (door), doors (door), curb, wet asphalt (road), bus at curb,
doors in front of bus, doors in front of bus
```

Actual negative conditioning:

```text
photorealistic, realistic photo, live action, 3d, cgi, glossy rendering,
painterly color illustration, full color, realistic texture, hyperrealism,
extra people, duplicate person, extra limbs, malformed anatomy, distorted
hands, broken perspective, floating objects, unreadable composition,
cluttered background, text, watermark, logo, signature, blurry
```

### 15.2 Why the image was almost identical to the guide

Proven observations:

- The guide was a flat gray rectangle with two tall gray bars. It contained no
  wheels, window band, roof line, windshield, front face, or perspective.
- The deterministic renderer ignored `framing.subject_axis` entirely. Every
  non-character element became an axis-aligned rectangle or ellipse, so the
  claimed `three_quarter_front` view was not represented.
- The guide and the generated image differed by a mean absolute error of
  `1.73` gray levels, a pixel correlation of `0.9899`, and a 95th-percentile
  difference of `3` levels. The differences were concentrated on the existing
  edges; no new object or vehicle structure appeared.
- The graph, denoise, conditioning, upload, and published-output path were all
  correct, so the failure was not a bypass, an upload mix-up, or a denoise
  binding bug.

Hypothesis supported by the above:

- At denoise `0.60`, img2img retains the low-frequency layout strongly. A flat,
  semantically ambiguous guide anchors the model to a wall-and-openings
  interpretation. The prompt noun `bus` cannot override that prior because the
  latent already says "large flat rectangle with two vertical openings".
- A recognizable guide needs type-level visual primitives inside the semantic
  bbox, not just one flat rectangle per object.

This is a conditioning-guide failure, not a graph failure. Offline tests can
prove graph, authorization, determinism, and provenance, but not the artistic
quality of the next generated raster.

### 15.3 Composition model: object parts and visual primitives

The semantic model now distinguishes:

- **Semantic bbox** — the confirmed extent on `CompositionElementV1.bbox`.
- **Visual primitive** — a deterministic type-level drawing inside that bbox
  (`vehicle`, `door`, `window`, `curb`, `road`, characters, and so on).
- **Artist-authored sketch** — an opaque verified PNG with
  `guide.kind = "artist_sketch"`; it is never regenerated from semantic
  geometry.

`part_of` is now a valid relation predicate. A subject may have at most one
`part_of` parent. The guide renderer draws direct openings belonging to a
vehicle before the vehicle's 3/4 front face, so a door cannot float over the
front panel. Existing plans without `part_of` remain readable and immutable.

The deterministic renderer now:

- draws a vehicle body, window band, roof/skirt lines, and two wheels;
- draws `door`/`window` elements as framed openings instead of opaque bars;
- draws curb edges and ground bands as scene structure;
- uses `framing.subject_axis`:
  - `toward` / `away` -> frontal vehicle view;
  - `ltr` / `three_quarter_front` / `diagonal` -> side view with a front face on
    the leading edge;
  - `rtl` -> mirrored side view;
- never draws unknown or inferred geometry and never emits text or page
  furniture.

### 15.4 Optional artist-authored sketches

`nemu composition sketch` publishes a new plan whose guide is an artist-exported
PNG. It reuses the same content-addressed guide store, dimension checks, render
reference, and explicit-approval path:

```sh
nemu composition sketch \
  --project-root demo-manga \
  --direction-id <DIRECTION_SHA256> \
  --structural-manifest-id <STRUCTURAL_MANIFEST_SHA256> \
  --page 2 --panel-id 4ab1afd1-00f1-5ac8-b044-73c89881a1da \
  --composition-input tests/fixtures/composition/bus-panel.json \
  --guide /tmp/bus-sketch-768x1152.png \
  --width 768 --height 1152
```

The sketch dimensions must exactly match the requested render size. The command
does not approve the new plan; a separate `nemu composition approve` is required.
This keeps the existing Krita policy intact: the plugin may export a verified
PNG and stage it, but Core never reads or writes `.kra` bytes.

### 15.5 Verification run

Offline gates used for this correction:

```sh
python -m pytest -q \
  tests/test_scene_sketch.py \
  tests/test_panel_composition.py \
  tests/test_composition_recipes.py \
  tests/test_composition_render_inputs.py \
  tests/test_composition_repository.py \
  tests/test_comfyui_composition_backend.py
python -m pytest -q
mypy src
ruff check src tests
ruff format --check src tests
```

New coverage includes:

- the complete `LoadImage -> ImageScale -> VAEEncode -> KSampler ->
  VAEDecode -> SaveImage` path and the absence of a guide/output bypass;
- vehicle anatomy, `subject_axis` variation, and artist-sketch non-regeneration
  in the deterministic renderer;
- single-parent `part_of` validation and prompt fragments;
- artist-sketch dimension/encoding verification, new digest, unapproved state,
  and separation from the derived plan;
- published media provenance: the backend output, not the uploaded guide, is
  what becomes the published object.

### 15.6 Exact next live test

The existing composition `401bee6e...` and its guide `942f5b7a...` must not be
reused for a corrected guide. Propose a new plan with the corrected renderer,
approve the new digest, and render a new draft. For the current repository
state and `tests/fixtures/composition/bus-panel.json`, the expected new identity
is:

- composition `f56cc6892732206e5e7a60e5710bbe19c689c5e85a86c7d0f4c4fc5521fecc18`
- guide `abe741c25ef170de7f75826d0e68874877d4704e868f22c434b762f3f7a0dc0d`
  (`768 x 1152`)

```sh
# 1. New plan + new guide digest (the fixture now carries part_of relations).
nemu_output=$(nemu composition propose \
  --project-root demo-manga \
  --direction-id 3632f82ab4eb05e026a7533c4f06f4620fa50d11a62161bff06655bbae06eca3 \
  --structural-manifest-id 22bd2f2a78da8e989b829be5ee03d8d667c57b39da76e7528df3c6973c3272fb \
  --page 2 --panel-id 4ab1afd1-00f1-5ac8-b044-73c89881a1da \
  --composition-input tests/fixtures/composition/bus-panel.json \
  --width 768 --height 1152)
echo "$nemu_output"
# Expect composition_id = f56cc689... and guide_sha256 = abe741c2...

# 2. Inspect the new guide before approval.
nemu composition guide \
  --project-root demo-manga \
  --composition-id f56cc6892732206e5e7a60e5710bbe19c689c5e85a86c7d0f4c4fc5521fecc18 \
  > /tmp/bus-guide-v2.png

# 3. Explicitly approve the new plan and guide digest.
nemu composition approve \
  --project-root demo-manga \
  --composition-id f56cc6892732206e5e7a60e5710bbe19c689c5e85a86c7d0f4c4fc5521fecc18 \
  --reviewer-id <REVIEWER_UUID>

# 4. One controlled live render; keep model, seed, size, and denoise fixed.
nemu render panel \
  --project-root demo-manga \
  --draft-id <NEW_DRAFT_UUID> \
  --direction-id 3632f82ab4eb05e026a7533c4f06f4620fa50d11a62161bff06655bbae06eca3 \
  --structural-manifest-id 22bd2f2a78da8e989b829be5ee03d8d667c57b39da76e7528df3c6973c3272fb \
  --page 2 --panel-id 4ab1afd1-00f1-5ac8-b044-73c89881a1da \
  --composition-id f56cc6892732206e5e7a60e5710bbe19c689c5e85a86c7d0f4c4fc5521fecc18 \
  --recipe manga-composition-img2img-v1 \
  --model animagine-xl-3.1.safetensors --model-version animagine-xl-3.1 \
  --seed 42 --width 768 --height 1152 --denoise 0.60
```

Score the result with the section 9.3 rubric. If the corrected guide still
produces a wall-like image at `0.60`, treat that as evidence for ControlNet or
an artist sketch; do not treat it as a render-graph bug.
