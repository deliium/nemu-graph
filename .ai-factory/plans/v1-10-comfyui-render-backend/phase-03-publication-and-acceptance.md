# Phase 3: Publish immutable drafts and verify end-to-end behavior

Plan: [v1-10-comfyui-render-backend](index.md)  
Tasks: 5–6  
Depends on: Phase 2 / Tasks 3–4 and Phase 1 / Tasks 1–2

## Objective

Expose optional one-target rendering with stable output references and verifiable stock-node and structural-only paths.

## Current-Code Evidence

| Path | Symbols | Why it matters |
|---|---|---|
| `src/nemu_graph/repositories/workspace.py`, `src/nemu_graph/repositories/filesystem.py` | `owned_path`, `publish_exclusive`, `stage_concept_blob`, `stage_visual_render` | Reuse the immutable file protocol; keep production artifacts in a separate namespace from fixtures and owned user media. |
| `src/nemu_graph/services/concept_projection.py`, `src/nemu_graph/domain/assets.py` | `publish_fixture_render`, `RenderArtifact`, `AssetManifest` | Existing derived overlay precedent; creative render records require a creative panel UUID, which direction slots do not guarantee. |
| `src/nemu_graph/cli.py`, `src/nemu_graph/transport/workflow_runtime.py` | `_structural_nemu`, `_workflow`, `export_structural_nemu` | CLI dispatch, fixed diagnostics and offline structural entry point. |
| `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/repositories/concept_sqlite.py` | `read_concept_package`, `SQLiteConceptStore.get_round` | `workflow concepts` exposes a candidate package ID; an exact planned-brief ID needs a distinct verified read. |
| `tests/support.py`, `tests/fixtures/chapter-story-plan-sfx.md` | `publish_structural_direction_fixture`, checked-in source lettering | Exercise real verified inputs and unchanged source/editor files. |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/repositories/render_artifacts.py`, `src/nemu_graph/domain/render_drafts.py`, `src/nemu_graph/services/ports.py` | Create/modify | Strict PNG handling, immutable verified manifests, stable references and media storage port. |
| `src/nemu_graph/services/render_jobs.py`, `src/nemu_graph/repositories/render_jobs.py` | Modify | Publish and recover staged results atomically with cancellation and head checks. |
| `src/nemu_graph/cli.py`, `src/nemu_graph/transport/workflow_runtime.py` | Modify | Inject optional adapter and expose explicit render commands, safe output and unchanged fallback. |
| `tests/test_render_artifacts.py`, `tests/test_render_cli.py`, `tests/test_comfyui_live.py`, `tests/support.py` | Create/modify | Artifact and CLI tests, fake backend, and one opt-in local ComfyUI smoke. |
| `README.md`, `docs/comfyui-rendering.md`, `docs/project-format.md`, `docs/workflow-runtime.md`, `docs/structural-nemu.md` | Modify/create | Set up, operate, troubleshoot and verify the optional path and preserved offline workflows. |

## Task 5: Publish immutable render drafts

### Intent

Expose a durable, independently verifiable reference while leaving artist files, revisions, approvals and lettering untouched.

### Implementation Steps

1. Add `RenderManifestV1` with schema version, project/draft/logical target/optional parent, exact source selectors and fingerprints, prompt UUID, positive/negative text digest, and the final canonical bound workflow SHA-256 committed by Task 3. Include recipe/model version, effective seed/dimensions, ordered consumed reference pins, stored PNG SHA-256, original response SHA-256, size, media type and stable media ID. Include the expected head and relevant panel placement frame or brief/sheet. No timestamps, server output filename, endpoint, raw graph, prompt, or source text.
2. Implement `RenderArtifactStore` and `FilesystemRenderArtifactStore` under `.nemu/renders/live/` via `owned_path` and `publish_exclusive`. Validate the bounded response is a non-animated PNG with actual dimensions equal to the requested dimensions. Verify/decode with the optional Pillow codec under pixel/byte bounds, copy pixels into a fresh RGB/RGBA image, and re-encode as PNG without any ancillary user/backend metadata (notably ComfyUI `prompt` and `workflow` text fields). Bind SHA-256 to the exact stored PNG and derive its media ID from that hash. Stage media at `objects/<sha256>.png` and its canonical manifest at `drafts/<draft_uuid>/manifest.json`, publishing the manifest last; manifest ID is SHA-256 of canonical bytes. Exact existing bytes are reused after verification; mismatches fail closed. Content deduplication may share a PNG between drafts; manifest/draft IDs still differ.
3. Re-read and verify the canonical candidate, including the exact workflow digest and provenance against the journal and the media digest against bytes. Commit a `published` link in one `BEGIN IMMEDIATE` that rechecks head and cancellation; never update the head, creative `AssetManifest`, `EditorMap`, Visual Bible, source dialogue or user media. No network inside the transaction. If a complete unpublished candidate exists, verify and adopt it before configuring a backend, only at the pinned head and without cancellation. If killed after PNG staging but before the manifest, the unlinked blob is not evidence of this draft: resume only by the pinned prompt/history and re-fetch; if history is unavailable, remain resumable without requeue. An existing invalid manifest or mismatching blob is corruption; no overwrite or fallback. After linking, verify the same journal binding and media on readback; corruption is a storage error, never regeneration.
4. Resolve public media by project + `draft_id` + returned media ID against the published ledger, never by arbitrary path or a path from ComfyUI. `read_manifest` and `read_media` independently verify the link and digest/size. Core no longer needs ComfyUI or its output directory after publication. Retain prior drafts and any unpublished files as unreferenced storage; no automatic deletion or user-art writes in this milestone.

### Required Interfaces and Contracts

- `stage_candidate(job, output_bytes)`, `verify_candidate(job)`, `read_published_manifest(job)` and `read_published_media(job, media_id)` have no settings or network dependencies. For readback without the rendering extra, validate the stored digest, canonical manifest, PNG signature/IHDR and dimensions with existing helpers; full pixel validation is mandatory at ingest.
- Result is a render-only draft overlay. Adoption into creative revisions/exports or editor replacement is a different operation.

### Requirement Evidence

- Cases F–I in [v1-10-comfyui-render-backend](index.md#requirements-reconciliation); `docs/architecture.md` publication protocol and `docs/project-format.md` asset identity rules.

### Error Handling and Logging

- `render_failed` for invalid image response; `storage_error` for corrupt/missing local candidates, immutable collisions or missing published members; stable `stale` outcome for changed head. DEBUG `render_candidate_verified` and INFO `render_draft_published` with approved IDs and digests; no paths, bytes, filenames or prompt text.

### Tests

- In `tests/test_render_artifacts.py`, cover dimension mismatch, truncated/animated/oversize PNG, metadata removal, stable digest/ID, a manifest with a different valid-looking bound-workflow digest, crashes after PNG only, after the manifest and after the local link, cancellation/head races, symlinks, same bytes with different draft IDs, and unchanged artist files. Assert an orphan PNG is never linked by scanning and that missing history never causes a resend. Use fixture PNGs and the real workspace/SQLite verifier.

### Acceptance Criteria

- `v1-10-comfyui-render-backend` yields an immutable, auditable, hash-verified media reference for each published generation and never overwrites existing art or creative/lettering records.

### Verification

- `python -m pytest tests/test_render_artifacts.py tests/test_render_jobs.py tests/test_project_persistence.py`; verify the store tests use the same code paths as CLI readers.

## Task 6: Wire explicit rendering and prove acceptance

### Intent

Make rendering usable without changing default workflows or requiring a live server for normal tests.

### Implementation Steps

1. Wire explicit `nemu render panel`, `nemu render concept`, `nemu render status`, `nemu render resume`, `nemu render cancel`, and `nemu render media` through `transport/workflow_runtime.py`. Starts take `--project-root`, caller-supplied `--draft-id`, `--recipe` (default `baseline-v1`), `--model`, `--model-version`, `--seed`, `--width`, `--height`, and optional `--regenerate-from <draft_uuid>`. Panel additionally requires `--direction-id`, `--structural-manifest-id`, `--page`, `--panel-id`; concept requires `--brief-id`, `--brief-version`, `--sheet`, and either `--visual-revision-id` or the complete `--concept-run-id` / `--round` / `--planned-brief-package-id` group. `status`, `resume` and `cancel` take only project root and draft ID; `media` also requires `--media-id` and streams verified binary to stdout. Start and resume wait until the configured deadline or a terminal outcome; they print safe JSON. Use exit 0 for published/known status and confirmed cancellation, 2 for pending/unresolved deadline or Ctrl-C via existing CLI convention where applicable, and existing NemuError mapping for validation/failure. Return IDs and safe status on pending; never include backend paths or payload.
2. Add `nemu workflow concept-brief --project-root <path> <run_id> --round <0|1|2>`, backed by a transport `read_planned_concept_brief` that shares Task 1's verified planned-package read. Return only the exact package ID, brief ID/version, round and permitted sheet names; never substitute the candidate package ID or silently pick the latest round. Missing/corrupt/unpublished briefs use fixed lookup errors. For render commands, consult the journal and verify completed/local candidates before loading or validating live settings; `status`, `media`, local cancellation, completed replay and complete-candidate adoption run without the render extra. Construct the adapter lazily only when the chosen action needs network. Disabled new renders return fixed `render_unavailable` pointing to `nemu structural-nemu`. Preserve existing offline stub, LangGraph, structural, approval and editor behavior.
3. Add injected `FakeRenderJobBackend` to `tests/support.py`, implementing the durable port with scripted observations, fixed fixture bytes and call counters. Test the real CLI/composition/repositories with this fake for a complete panel and concept render and one explicit regeneration of each. Assert unaffected siblings' manifests/output IDs and prior draft hashes remain unchanged, and exactly one new submission per regeneration. Snapshot revision, Visual Bible, text and editor/art ownership before and after. With backend disabled or unreachable, produce the identical structural SVG from the checked-in Japanese dialogue/SFX fixture; fail-on-use ports ensure the offline path never opens a socket.
4. Add a single opt-in live test in `tests/test_comfyui_live.py`. Skip only when `NEMU_COMFYUI_LIVE` is not `1`; when requested, fail clearly for missing model, incompatible server or connection failure. Use a loopback instance at the pinned upstream revision, an installed `NEMU_COMFYUI_LIVE_MODEL`, the published fixture panel, `baseline-v1`, fixed seed and 512×512 output. Assert the reserved prompt ID and a valid immutable media hash, then verify readback with the backend disabled and fail-on-network transport. Record the operator-verified upstream revision, reported server version and smoke result without publishing private media. If infrastructure is unavailable, report the live gate as outstanding.
5. Complete the `/aif-docs` checkpoint. Document API-format export/binding examples including optional LoRA/ControlNet/IP-Adapter, local setup and compatible upstream contract, input-upload/output retention and ComfyUI metadata vs scrubbed Core copies, model-version semantics, draft regeneration, offline fallback, local journal backup/reader compatibility, job states, timeouts and non-resubmission after uncertain dispatch. Document `status` for inspecting a lost ACK and that absent backend history cannot prove cancellation or permit blind resubmit. Link the rendering guide from README and update workflow/project-format docs to distinguish fixture and real drafts.

### Required Interfaces and Contracts

- Fake backend is injected for tests only. Default installs, config checks, fixtures and existing workflows neither import the optional clients nor make a request. `media` emits bytes only on success; diagnostics go to stderr. CLI stays a presentation layer over transport.

### Requirement Evidence

- Cases A–I in [v1-10-comfyui-render-backend](index.md#requirements-reconciliation); mandatory original acceptance and predecessor contracts.

### Error Handling and Logging

- Preserve sanitized CLI errors and no raw exceptions. INFO `render_command_result` with operation/target/status IDs; DEBUG `render_backend_selected` with backend enum; avoid success messages on media stdout.

### Tests

- `tests/test_render_cli.py` obtains a real planned-brief selector through the new CLI read, uses it to render a draft, and rejects the candidate package ID as a substitute. Cover invalid selectors, one-target regeneration for both types, untouched siblings and art, local cancellation, completed/staged replay with invalid live settings and imports of optional dependencies blocked, and actual structural fallback. `tests/test_comfyui_live.py` skips without opt-in and executes exactly one live baseline workflow when requested.

### Acceptance Criteria

- `v1-10-comfyui-render-backend` passes mock server, offline fixture, immutable reference, retry/resume and isolation checks. The opt-in workflow produces a traceable verified PNG on the compatible local server; absent live infrastructure is explicitly reported.

### Verification

- Offline (install dev and optional rendering extras for this gate): `python -m pytest`; `python -m ruff check .`; `python -m ruff format --check .`; `python -m mypy`.
- Live only: `NEMU_COMFYUI_LIVE=1 NEMU_RENDER_BACKEND=comfyui NEMU_COMFYUI_LIVE_MODEL=<installed-checkpoint> python -m pytest --force-enable-socket tests/test_comfyui_live.py`. Use the configured loopback endpoint and a scratch fixture project. The normal full suite remains sockets-disabled and skips this smoke.

## Phase Risks and Mitigations

- A ComfyUI PNG can embed the submitted prompt. The public media object is sanitized and hash-verified; ComfyUI's own local output directory is outside Core ownership.
- A renderer failure must not touch layout or stall chapter planning. Rendering is a discrete explicit command, while structural previews remain independently available.

## Phase Completion Checklist

- Tasks 5–6 acceptance criteria and verification are recorded; report live-smoke status separately.
- Complete the docs checkpoint and update only the corresponding checkboxes in [v1-10-comfyui-render-backend](index.md).
