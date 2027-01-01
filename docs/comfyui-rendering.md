# ComfyUI Render Drafts (v1-10)

NemuGraph can render one exact panel or one exact concept brief into an immutable,
render-only draft through an optional local ComfyUI instance. The renderer is off
by default, never runs inside a LangGraph workflow, and never replaces artist
files, creative revisions, approvals, or dialogue.

Structural Nemu remains the fully offline storyboard path. A missing backend,
unreachable server, or incompatible version fails closed with `render_unavailable`
and a pointer to `nemu structural-nemu`; it never degrades a configured
reference or conditioning requirement silently.

## Setup

```sh
python -m pip install -e '.[comfyui]'   # async websockets client + optional codecs
export NEMU_RENDER_BACKEND=comfyui
export NEMU_COMFYUI_BASE_URL=http://127.0.0.1:8188
```

The base URL must be an HTTP loopback literal (`127.0.0.1`, `localhost`, or
`::1`) with an explicit port, no credentials, path, query, or fragment. Settings
validation never opens a socket. The adapter accepts only the exact audited
versions below; every other version is rejected before any upload or submission.

| ComfyUI version | Built-in recipe render (`baseline-v1`, `manga-storyboard-v1`, `manga-storyboard-v2`) | Targeted cancellation |
|---|---|---|
| `0.47.0` | Supported: `/system_stats`, `/object_info`, `/upload/image`, `/prompt`, `/history`, `/queue`, `/ws`, `/view` | Supported: `POST /api/jobs/<prompt_id>/cancel` |
| `0.15.0` | Supported: the same stock endpoints and node metadata | Not supported: the targeted job route is absent; `render cancel` fails closed with `render_cancel_unsupported` and keeps the durable no-publication intent |

For both versions, `/object_info/<class>` metadata must declare every mapped
slot and the selected checkpoint must be installed. Missing nodes, missing
slots, an `api_node` class, a remote-node class, or a missing checkpoint still
fails closed with `render_unavailable`. Version `0.15.0` exposes queue deletion
and prompt-targeted interruption instead of a targeted cancel route; NemuGraph
does not substitute those operations because they cannot provide the same
targeted acknowledgement contract.

## Built-in recipes

Four recipes ship with Core. All use only stock nodes, and all require the
operator to select an installed checkpoint at runtime with `--model`; no
checkpoint filename is baked into a bundled recipe.

| Recipe | Use when | Prompt profile |
|---|---|---|
| `baseline-v1` | Generic panel or concept render, photoreal or mixed checkpoints, and existing projects that must keep their current output. | Direction-led prompt: shot, angle, blocking, eyelines, action, emotion, emphasis, pacing, and approved design text. |
| `manga-storyboard-v1` | Reproducing existing manga/nemu storyboard renders. Frozen for A/B comparison. | Fixed monochrome manga anchors, structured direction, optional blocking/eyelines/environment, and an anti-photoreal default negative. |
| `manga-storyboard-v2` | New manga/nemu storyboard panels that need stronger scene semantics. | Compact manga style anchor, shot/angle, cast placement, clause-condensed subject/action/environment, and a scene-agnostic negative. |
| `manga-composition-img2img-v1` | One explicitly approved composition guide, rendered with stock img2img. Experimental; structural fidelity is not guaranteed. | v2 prompt profile plus compact confirmed-object and relation clauses. Requires `--composition-id` and an explicit `--denoise`. |

`manga-composition-img2img-v1` uses `LoadImage` -> `ImageScale` ->
`VAEEncode` -> `KSampler` with the guide as the initial latent. The guide must
already match the requested raster exactly; preflight rejects a mismatch rather
than silently resizing it. The scene guide is a confirmed-object sketch for one
panel, **not** the Structural Nemu page SVG. See
[Composition-controlled rendering](composition-controlled-rendering.md).

`manga-storyboard-v1` is optimized for storyboard/nemu output, not
photorealistic rendering. It prepends `monochrome manga`, `black and white`,
`manga panel`, `inked lineart`, `clean linework`, `screentones`,
`high contrast`, `storyboard sketch`, `japanese comic style`, `no color`,
`cinematic composition`, `readable silhouettes`, and `clear focal subject`.
It then preserves the panel's shot scale and camera angle, the directed action
and emotion, any readable blocking and eyelines, the selected scene/location,
and approved design text. When blocking is empty it does not invent characters;
establishing panels keep their establishing/environment intent.

`manga-storyboard-v2` keeps the same sampling graph as v1 so a paired render
isolates the prompt change. It uses a shorter style anchor, then shot scale and
camera angle, then cast placement (when blocking exists), then the panel's
subject/action/environment prose condensed into clauses, then a known location.
Direction prose is split only on sentence and comma boundaries and clauses that
mostly repeat earlier content are dropped, so the subject and action stay early
and are not crowded out by generic tags. It does not add a generic environment
sentence, emphasis/pacing filler, or character terms for an establishing shot
with no blocking. Its default negative is scene-agnostic: the v1 vehicle/room
terms are not injected into every panel. Approved project avoid-rules are still
appended and deduplicated. The recipe deliberately does not chase additional
Animagine quality tags.

For Animagine XL 3.1, prefer comma-separated visual phrases over long narrative
sentences. Quality tags improve generic finish, not whether the bus, its
opening doors, or the wet curb are recognizable; v2 therefore keeps a small
style anchor instead of growing the quality-tag list.

The v1 and v2 default negatives reject photorealistic/live-action/3D/CGI output,
full-color or painterly illustration, malformed anatomy and perspective,
clutter, text/watermarks, and blur. Approved project avoid-rules are appended
and deduplicated after the defaults.

### A/B comparison

Render the same target, model, seed, and size with `manga-storyboard-v1` and
`manga-storyboard-v2`; only the recipe and draft ID differ. See
[`tests/test_render_inputs.py`](../tests/test_render_inputs.py) and
[`tests/test_panel_prompt_adapter.py`](../tests/test_panel_prompt_adapter.py)
for the offline assertions.

### Checkpoint guidance

Because the checkpoint remains an explicit operator choice, pick one that
produces manga/anime linework:

- **SDXL:** Animagine XL 3.1, Hassaku XL
- **SD1.5:** MeinaMix, Anything v5, AbyssOrangeMix

Set `--model` to the installed checkpoint filename and use `--model-version` as
your own operator label. Keep `--width` and `--height` explicit and appropriate
for the checkpoint (for example, SDXL storyboard panels often use a tall
1024×1536 or 832×1216 frame).

```sh
nemu render panel \
  --project-root ./project --draft-id <uuid> \
  --direction-id <sha256> --structural-manifest-id <sha256> --page 1 --panel-id <uuid> \
  --recipe manga-storyboard-v1 \
  --model meinamix_meinaV11.safetensors --model-version meina-1 \
  --seed 42 --width 832 --height 1216
```

Both built-in recipes use the same stock-node graph:
`CheckpointLoaderSimple → CLIPTextEncode ×2 → EmptyLatentImage → KSampler →
VAEDecode → SaveImage`, with Euler/normal, 20 steps, CFG 7, denoise 1, batch 1.
They need an installed checkpoint, not custom nodes. LoRA, ControlNet, and
IP-Adapter are supported only through an explicitly trusted project recipe with
installed nodes and models; nothing is auto-installed.

## Project recipes

A trusted recipe is `.nemu/render-recipes/project-<id>.json` (API format, at most
512 KiB). `baseline-v1`, `manga-storyboard-v1`, and `manga-storyboard-v2` are
reserved and cannot be shadowed. Only declared
bindings may change; story content never supplies a path or URL. The required
scalar bindings are `checkpoint`, `positive`, `negative`, `seed`, `width`,
`height`, and `filename_prefix`. Exactly one stock `SaveImage` node is allowed,
its prefix binding is Core-generated as `nemu/<prompt_uuid>`, and every
`LoadImage` must be bound to an exact verified reference. See
[`tests/test_comfyui_recipe.py`](../tests/test_comfyui_recipe.py) for accepted
and rejected shapes.

Example API-format export fragment:

```json
{
  "9": {
    "class_type": "LoadImage",
    "inputs": {"image": {"bind": "reference"}}
  }
}
```

with a matching `references` entry (`asset_id`, optional `asset_version`,
`node_id`, `input_name`). A UUID-only selector must resolve to exactly one
verified reference pin.

## Commands

```sh
nemu workflow direction --project-root ./project --direction-id <sha256> --page 1
nemu structural-nemu --project-root ./project --direction-id <sha256>

nemu render panel \
  --project-root ./project --draft-id <uuid> \
  --direction-id <sha256> --structural-manifest-id <sha256> --page 1 --panel-id <uuid> \
  --model <installed-checkpoint> --model-version operator-1 \
  --seed 42 --width 1024 --height 1536

nemu render concept \
  --project-root ./project --draft-id <uuid> \
  --visual-revision-id <uuid> --brief-id <uuid> --brief-version 1 --sheet general \
  --model <installed-checkpoint> --model-version operator-1 \
  --seed 42 --width 1024 --height 1536

nemu render status --project-root ./project --draft-id <uuid>
nemu render resume --project-root ./project --draft-id <uuid>
nemu render cancel --project-root ./project --draft-id <uuid>
nemu render media --project-root ./project --draft-id <uuid> --media-id <sha256> > draft.png
```

For a planned concept brief, obtain the exact package ID first:

```sh
nemu workflow concept-brief --project-root ./project <run-id> --round 0
```

Then pass `--concept-run-id <run-id> --round 0 --planned-brief-package-id <hex>`.
Candidate package IDs are not accepted as a substitute and the latest round is
never chosen implicitly.

Start and resume wait until a terminal outcome or the configured deadline and
print safe JSON (`draft_id`, `prompt_id`, `state`, `manifest_id`, `media_id`).
Exit `0` means published, stale, failed, cancelled, or a known read; `2` means
pending/unresolved or an input/configuration failure; `130` means Ctrl-C. `media`
writes verified PNG bytes to stdout and diagnostics to stderr.

## What is rendered

- **Panel:** the exact completed direction page, its pinned visual revision and
  continuity capture, and the verified structural layout frame. The selected
  `--recipe` chooses the deterministic prompt profile; `baseline-v1` keeps the
  generic profile, `manga-storyboard-v1` keeps the original manga profile, and
  `manga-storyboard-v2` applies the structured scene profile. The raster size
  is requested independently; the frame is placement provenance only.
- **Concept:** the exact published brief version (or the exact verified planned
  brief package) and sheet. Approved design references come from the active,
  approving entry and variant that point at that exact brief; draft, retired, or
  superseded approvals supply no media. Legacy briefs accept only `general`.

All dynamic prompt fragments are screened against the verified source lettering
ledger. A fragment that repeats a complete dialogue, caption, or SFX payload is
dropped; if the joined prompt still repeats one, dispatch fails with
`invalid_data`. Source records, geometry, text allocations, and `.kra` files are
never modified.

## Drafts, hashes, and job states

Each explicit start uses a caller-supplied `--draft-id`. Its prompt UUID is
derived deterministically from that draft. The journal pins the current project
head, exact selectors, recipe/model/seed/size, endpoint digest, and the final
bound workflow digest before `POST /prompt`.

States are `prepared → dispatching → accepted → queued → running →
output_ready → published`, with terminal `stale`, `failed`, and `cancelled`.
A duplicate start with the same selectors returns the existing draft and never
acquires a new prompt or submits again. Different selectors for the same draft
ID are `workflow_conflict`.

Published output is `.nemu/renders/live/objects/<sha256>.png` plus
`.nemu/renders/live/drafts/<draft>/manifest.json`. The PNG is pixel-decoded and
re-encoded as a fresh image of the requested dimensions, dropping all ancillary
chunks (including ComfyUI `prompt`/`workflow` text). Pillow is used when the
`comfyui` extra is installed; a standard-library fallback covers the common
8-bit RGB/RGBA and palette outputs. The manifest records the sanitized and
original response digests. The local `published` link in
`.nemu/state.sqlite3` is the visibility point. Identical image bytes may be
shared between drafts, but draft and manifest identities stay distinct.

Draft reads (`status`, `media`, completed replay, and complete-candidate
adoption) resolve locally and need neither ComfyUI nor the optional extras.
Local cancellation before dispatch and completed replay also avoid loading live
settings, so an invalid or unavailable ComfyUI configuration cannot block them.
Corruption is a `storage_error`; it never triggers regeneration.

## Retry, timeout, and cancellation

One total deadline bounds the dispatcher's preflight, reference uploads,
`POST /prompt`, HTTP reads, WebSocket waits, output fetch, and retry sleeps.
Defaults are 3 s connect, 15 s request, 1 s poll, and 120 s total wait. HTTP
preflight/read operations retry at most three times; `POST /prompt` is never
retried automatically, including after a lost acknowledgement or a 5xx. An
ambiguous acceptance stays `dispatching` as `render_unresolved` and keeps its
prompt UUID for later inspection.

`cancel` persists no-publication intent first. Before dispatch it seals the draft
locally. After dispatch it calls the targeted
`POST /api/jobs/<prompt_id>/cancel` route and records an acknowledgement flag
only when the response says `{"cancelled": true}`; that acknowledgement means
"dequeued or interrupt issued", not confirmed remote termination. A lost or
negative ACK leaves the intent pending for a later resume, and absence from
history never permits a blind resubmit. If the route is unsupported, the command
returns `render_cancel_unsupported` while retaining the durable no-publication
intent. ComfyUI `0.15.0` has no targeted job-cancel route, so its cancellation
capability fails closed before any request is sent; dispatching and retrieving
`baseline-v1`, `manga-storyboard-v1`, and `manga-storyboard-v2` renders remain
supported.

## Regeneration

A new generation is always a new draft with a new draft and prompt UUID:

```sh
nemu render panel ... --draft-id <new-uuid> --regenerate-from <published-draft-uuid>
```

The optional parent must be a published, verified draft of the same logical
target. No direction, layout, concept planning, or sibling generation is replayed,
and earlier drafts and media remain addressable.

## Metadata and retention

ComfyUI's own output directory remains outside Core ownership. Only the scrubbed,
hash-verified copy under `.nemu/renders/live/` is public. Reference uploads use
`nemu-references/<prompt_uuid>/<sha256>.png` with `overwrite=false`; existing
input bytes are reused only after a SHA-256 probe. Unreferenced drafts and objects
are retained; this milestone performs no automatic deletion.

## Offline fallback

```sh
NEMU_RENDER_BACKEND=disabled nemu structural-nemu \
  --project-root ./project --direction-id <sha256>
```

The offline CLI, fixtures, legacy `--mode comfyui` workflow stub, and published
draft reads never import or open the optional network client. The full test suite
runs with sockets disabled; one smoke test is opt-in:

```sh
NEMU_COMFYUI_LIVE=1 NEMU_RENDER_BACKEND=comfyui \
NEMU_COMFYUI_LIVE_MODEL=<installed-checkpoint> \
python -m pytest -o addopts= --allow-hosts=127.0.0.1 -q tests/test_comfyui_live.py
```

The smoke counts one real `POST /prompt`, verifies the published PNG through the
normal reader, then repeats the exact options with the backend disabled and
asserts the same manifest/media and zero network activity. A changed seed on the
same draft ID must conflict without a request. If no compatible local server is
available, record the row as **NOT TESTED**; all mock-server, structural-only and
artifact checks are still required.

## Configuration

| Environment key | Default | Notes |
|---|---|---|
| `NEMU_RENDER_BACKEND` | `disabled` | `disabled` or `comfyui`. |
| `NEMU_COMFYUI_BASE_URL` | `http://127.0.0.1:8188` | HTTP loopback literal, explicit port, no credentials/path/query/fragment. |
| `NEMU_RENDER_CONNECT_TIMEOUT_SECONDS` | `3` | Bounded connect timeout. |
| `NEMU_RENDER_REQUEST_TIMEOUT_SECONDS` | `15` | Per-request bound. |
| `NEMU_RENDER_POLL_INTERVAL_SECONDS` | `1` | Observation/WS wait slice. |
| `NEMU_RENDER_TOTAL_WAIT_SECONDS` | `120` | Absolute command wait budget. |

## See Also

- [Workflow Runtime](workflow-runtime.md)
- [Structural Nemu](structural-nemu.md)
- [Project Format](project-format.md)
