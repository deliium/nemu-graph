# v1-02-domain-models-project-persistence — Phase 2: Visual bible, assets, and editor ownership

Plan: [v1-02-domain-models-project-persistence](index.md)  
Tasks: 4–6  
Depends on: [v1-02-domain-models-project-persistence Phase 1](phase-01-creative-schema.md), Tasks 1–3.

## Objective

Define reproducible visual-bible and artifact metadata, optional source normalization, and explicit artist-owned editor associations without extending the storyboard schema into those responsibilities.

## Current-Code Evidence

| Path | Symbols / sections | Why it matters |
|---|---|---|
| `src/nemu_graph/domain/revisions.py` | `ArtifactRef`, `RevisionManifest` | v1 metadata already owns generated asset kind, digest and file identity; retain those references. |
| `src/nemu_graph/repositories/{workspace,filesystem}.py` | `WORKSPACE_DIRECTORIES`, `owned_path`, `FilesystemArtifactStore` | Existing protected paths and immutable generated file conventions are reusable. |
| `docs/architecture.md`, `docs/krita-contract.md` | Data ownership; layered fetch and explicit import | `.kra` is artist-owned; only a layered artifact selected by the artist is eligible for future import. |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/domain/{values,visual_bible,assets,editor_map}.py` | create/extend | Shared path and version refs, structured catalog, persisted asset and editor schemas. |
| `src/nemu_graph/repositories/{visual_sources,filesystem,workspace}.py` | create/extend | Explicit source normalization input, immutable reference/concept blobs, safe resolution. |
| `src/nemu_graph/services/ports.py` | extend | Independent v2 streaming verifier protocol. |
| `tests/{test_visual_bible,test_visual_sources,test_asset_manifest,test_editor_map}.py` | create | Standalone offline contract and ownership tests. |

## Task 4: Define the visual bible and normalize editable sources

### Intent

Provide stable entity/version/status contracts for `v1-07` and a deterministic source import that never mutates artist files.

### Implementation Steps

1. Add `VersionRef(id: UUID, version: positive strict int)` and `WorkspacePath` to `domain/values.py`. A `WorkspacePath` is a nonempty canonical POSIX relative path: reject `.`/`..`, empty segments, control characters, `:`, backslashes, absolute paths and alternate drive spellings. Create IO-free models in `domain/visual_bible.py`. Except for `SourceRecord`, each record below carries `id`, positive integer `version`, and `source: SourceProvenance`. Introduce `VisualBible` as tuples of `characters`, `appearances`, `locations`, `briefs`, `variants`, `approvals` and `entries`, all empty by default. IDs identify a logical entity of its kind; exact payload of a `(kind, id, version)` is immutable. Latest version for an ID is the largest number; never substitute it for a pinned version.
2. Normalize optional artist-authored files through new `repositories/visual_sources.py::load_visual_source(workspace, relative_path) -> NormalizedVisualSource`. An explicit UTF-8 `.md` input in `visual-bible/` or `knowledge/` is passed through `WorkspacePath` and `owned_path`. The first line is a ` ```json ` fence, followed by a strict JSON object (`schema_version: 1`, `record_type: character/location/brief`, `id`, `version`, `fields`), then a standalone closing fence. `fields` contains that record’s structured fields below except `description`; the remaining Markdown body supplies `description`. Accept LF and CRLF delimiters, preserve the body and hash the original bytes. No name-based IDs, implicit directory scan, YAML parser, or LLM. Bind source UUID to the supplied entity ID, raw-byte digest, and `/` anchor; return the record and a `SourceRecord` for the caller to submit together. Same input yields the same output. Missing explicitly selected file is `not_found`; absent optional source is represented by no import. Structured-only entry is valid with authored provenance lacking source locator; an edited file is explicitly reimported with a bumped version.
3. Index within the visual catalog; reject duplicate versions, variant/appearance lineage errors, approvals against missing exact versions, impossible entry status/approval combinations and duplicate active entries for a subject. At the bundle boundary (Tasks 5 and 8), pair a new Markdown source with the matching new Character, Location or ConceptBrief version, while allowing other records to cite that source as provenance. Keep this distinction explicit in `NormalizedVisualSource` by returning `record: Character | Location | ConceptBrief` and `source_record: SourceRecord`.

### Required Interfaces and Contracts

| Model | Additional fields and semantics |
|---|---|
| `Character` | `name`, `description`. |
| `AppearanceVariant` | `character: VersionRef`, `label`, `description`. |
| `Location` | `name`, `description`. |
| `ConceptBrief` | `kind: style/concept`, optional tagged `subject` (`character`, `appearance`, `location` + pinned ref; required for concept, absent for project-wide style), `title`, `description`, ordered `constraints` strings. |
| `DesignVariant` | pinned `brief`, `label`, ordered unique `concept_assets: VersionRef` (may be empty in draft). |
| `DesignApproval` | pinned `variant`, `decision: approved/rejected`, `reviewer_id: UUID`, optional `note`; immutable decision per exact variant version. An approved variant must have at least one concept asset. |
| `VisualBibleEntry` | tagged `subject` (`project_style` with no ref, or same tagged pinned subject as a brief), `status: draft/approved/retired`, optional `approval: VersionRef` (required for approved, forbidden for draft, optional for retired; if present must pin an approved decision for a variant of a matching subject). Only the latest version of each entry participates in the at-most-one-approved check per logical subject kind and ID. |
| `SourceRecord` | `source_id`, `sha256`, `path: WorkspacePath`, `kind: character/location/brief`; identity is `(source_id, sha256)`. File is mutable; historical revisions retain normalized text, source path and source digest and never reparse it. |

Use exact subject refs for all catalog links. Panel dialogue and spatial character/location/appearance refs are IDs (not automatic version pins); resolve to the latest entry of that logical kind within the specific immutable revision catalog. An appearance placement must refer to a variant of its character ID. A generated input pins exact visual-bible versions (Task 5).

### Requirement Evidence

Original Request 1, 4, 9; architecture “Workspace ownership.” Test Markdown-backed and structured-only projects and a failed reimport; old catalog snapshots remain self-contained.

### Error Handling and Logging

Domain validators do not log. Source loader DEBUG `visual_source_normalized`, with kind and entity ID; WARN `visual_source_invalid` with code and optional safe kind. Exclude paths, Markdown/body, prompt and raw parse errors.

### Tests

`tests/test_visual_bible.py`: exact version selection, dangling or incorrect catalog refs, duplicate active approvals and rejected approval used as current. Placement and cross-sidecar links are tested in Task 5. `tests/test_visual_sources.py`: character, location and both brief kinds, strict metadata, UTF-8 body, hash change across versions, unsafe/missing path and no file writes.

### Acceptance Criteria

- `v1-02-domain-models-project-persistence`: `v1-07` can resolve certified subject/variant versions without reparsing Markdown or assuming the latest variant was approved.

### Verification

`python -m pytest -q tests/test_visual_bible.py tests/test_visual_sources.py`.

## Task 5: Specify immutable artifact metadata and safe paths

### Intent

Connect generated output to exact inputs and content without mixing a provider object, prompt or binary blob into creative models.

### Implementation Steps

1. In `workspace.py`, reuse Task 4’s `WorkspacePath` validator for new typed references before `owned_path` containment/static-symlink checks; keep v1 paths and serializers backward-compatible. Require regular files for reads. Artist folders may exist as symlinks per foundation; selected v2 source or working-file references through those symlinks are rejected without modifying the folders.
2. Create `domain/assets.py::AssetManifest` (`schema_version: Literal[1]`, exact integer; `project_id`, `revision_id`, tuples `sources`, `references`, `concepts`, `renders`, `pages`; `visual_bible`, default empty). Define typed values below; models contain references and text/JSON-safe parameters only.
3. Keep generated paths using existing `ArtifactRef` kind/UUID/suffix policy. Introduce `FilesystemArtifactStore.put_catalog_blob(data: bytes, suffix: str) -> CatalogBlobRef`, `read_catalog_blob(ref: CatalogBlobRef) -> bytes`, and `verify_catalog_blob(ref: CatalogBlobRef) -> None` in `filesystem.py` with raw storage in `.nemu/assets/<blob_id><suffix>`; allow `.png`, `.jpg`, `.jpeg`, `.webp` with exact lowercase suffix. All reads share kind-specific path/ID and regular-file checks. The byte-returning method checks the digest of exactly the returned bytes; the verify-only method streams SHA-256 without retaining bytes. Create the owned directory explicitly on staging and publish exclusively. Reference materials are imported as immutable copies; never index mutable Markdown or `.kra` as generated blobs. Add `verify(ref)` for generated refs with the same path/digest contract as `read`; retain `read` API. Expose a separate `ArtifactVerifier` port for v2, keeping legacy `ArtifactStore` doubles intact; Phase 3 injects this verifier explicitly.
4. Define `validate_asset_links(project, manifest, *, parent_assets: AssetManifest | None = None, check_new_targets: bool = False) -> None` for model-level resolution. Validate catalog subject, design, appearance, creative and source refs, and exact asset/bible version refs. Each pinned concept asset in a `DesignVariant` must refer to that variant's exact brief ID **and** version. Authored provenance with a source pair resolves in `sources` within that revision; legacy provenance is recorded directly, without a catalog lookup. When `check_new_targets=True`, require current creative targets only for records absent from the parent catalog. Active mapping checks run separately in the editor validator.

### Required Interfaces and Contracts

| Model | Fields beyond logical `id`, `version`, `source` |
|---|---|
| `ReferenceAsset` | `blob: CatalogBlobRef(blob_id, path, sha256)`, `label`. |
| `ConceptAsset` | `blob`, pinned `brief`, `origin: artist/generated`; generation provenance is required for `generated` and forbidden for `artist`. |
| `RenderArtifact` | `panel_id`, existing `artifact: ArtifactRef` of kind `render`, required generation provenance. |
| `PageArtifact` | `page_id`, existing `artifact` of kind `layered` or `export`, ordered unique pinned `input_renders`, `composer` and `composer_version` nonblank. For new page artifacts, every input render must belong to a panel on that page. |
| `GenerationProvenance` (value) | Separate `VisualPrompt` (`positive`, optional `negative`), renderer/model ID and version strings, integer positive width/height and optional nonnegative integer seed, optional additional scalar JSON parameters (`str`, strict int, finite float, bool or null), ordered pinned reference assets and visual-bible entry versions; no credentials, SDK types or pixels. |

Each generated version has a fresh physical `artifact_id`. No two records claim the same physical generated ID/path in a snapshot; repeated logical references share one record. Blob reuse is allowed only for identical blob path, ID and hash. Preserve semantic order of input refs. Incompatible schema changes require a new sidecar version; add no mutable manifest aliases.

### Requirement Evidence

Original Request 2, 4–5, 8; v1 artifact store path rules; architecture “Data ownership.” Distinguish safe managed blobs, legacy generated refs, normalized sources, and artist working paths.

### Error Handling and Logging

Use `invalid_data` for scope, digest and reference errors, `not_found` for absent staged bytes, `storage_error` for I/O. DEBUG `artifact_verified` with kind and artifact ID, WARN for invalid manifest at repository API; no file path, prompt, exception body or rendering parameter values.

### Tests

`tests/test_asset_manifest.py`: unsafe lexical paths, sidecar duplicate/dangling refs, appearance registered to a different character, wrong concept brief or brief version, concept origin/provenance mismatch, v2 static symlinks, byte-returning and streaming reads rejecting a tampered blob, input render from wrong page, wrong kind, non-finite params (including a parameter mutated after construction), type coercion, and generated paths rejected under `krita/`. Existing `tests/test_workspace.py` remains green.

### Acceptance Criteria

- `v1-02-domain-models-project-persistence`: artifacts are metadata-only, safely located, independently verified and tied to exact generation inputs.

### Verification

`python -m pytest -q tests/test_asset_manifest.py tests/test_workspace.py`.

## Task 6: Define tagged editor mappings and ownership transitions

### Intent

Give future ORA/Krita tooling explicit associations and a fail-closed guard for manual artwork.

### Implementation Steps

1. Create `domain/editor_map.py::EditorMap` (`schema_version: Literal[1]` exact integer; `project_id`, `revision_id`, ordered `pages`). A `PageEditorMapping` has `page_id`, optional `ora: OraLink(page_artifact: VersionRef, layers)`, optional `working: WorkingDocument(path, artist_revision_id, layers)`. Require at least one. ORA pin must resolve to that page’s current mapped `PageArtifact` of kind `layered` with `.ora` suffix in `pages/layered/`. Working path is `.kra` strictly below `krita/`; it is mutable only in the external editor. `artist_revision_id` is an opaque artist-issued UUID independent of the Core revision.
2. Each `LayerBinding` has `panel_id`, `tag_id: UUID`, `target_kind: layer/group`, `owner: generated/artist`, optional `parent_tag_id`. Multiple bindings per panel are valid. In a document, tags are unique; parent must be a group of the same panel, be acyclic and be present in the same document. Reject a generated target under an artist group or an artist target under a generated group; do not emit fallback matches. Tag resolution is future adapter work: the adapter must attach a tag or record an explicit import association; layer names and indexes are display details only. Working and ORA documents have independent tag namespaces; repeated tags across the two have no implicit association. ORA bindings are generated-only; working bindings can have either owner.
3. Implement `validate_editor_map(project, assets, mapping) -> None` for snapshot checks and `validate_editor_transition(project, assets, before, after, origin) -> None` for publication; the latter calls the former on `after`. Require unique page entries, each working path owned by one page (reject case-folded collisions), bindings restricted to panels on the mapped page, and no shared ORA artifact across different pages. `origin: generated` preserves the whole working mapping byte-for-byte (including absence) for every page; only its ORA reference or generated bindings in the ORA may change. `origin: artist` may introduce a working mapping, add bindings, and claim generated working tags for manual ownership. It may change document path or bindings only with an `artist_revision_id` different from the parent's; it may advance that ID alone to attest an external save. A protected artist binding must retain the same tag, panel, ownership, target kind and parent tag. Forbid detaching a registered working document or dropping its page in this milestone. Phase 3 verifies safe paths for any new or changed working registration, including an ID-only change, never writes or parses `.kra` and validates the parent transition under CAS. A trusted local caller declares origin; no authentication/UI is introduced here.

### Required Interfaces and Contracts

`editor-map.json` is a revision sidecar; a missing editor feature is an empty map. Generated regeneration means new immutable ORA and a new mapping revision, never patch-in-place, never changes to working metadata or files. No tag extraction, OpenRaster construction, rendering or SDK imports are implemented. `ReviewDecision` in Phase 3 captures human review independently from editor ownership.

### Requirement Evidence

Original Request 2, 6–9; `docs/krita-contract.md` “First-client handshake” and “Operational assumptions.” Test ORA-only draft, first artist registration, generated refresh that preserves working metadata, and forbidden reassignment.

### Error Handling and Logging

Model/reference errors are `invalid_data`; stale CAS is `revision_conflict`. No domain log. At the store boundary use event/category and page/revision IDs only; never log paths, layer text or `.kra` data.

### Tests

`tests/test_editor_map.py`: duplicate tag/path/page, wrong-page panel/ORA, invalid parent/cycle and mixed ownership ancestors, stale artist token on mapping edit, generated attempt to add/modify/drop a working binding, artist claim, and attempts to demote, reparent or change the kind of a protected binding even with a new token.

### Acceptance Criteria

- `v1-02-domain-models-project-persistence`: a two-page sidecar identifies specific `.ora`, `.kra` and tagged layer/group associations by stable IDs; generated revisions cannot overwrite artist-owned targets.

### Verification

`python -m pytest -q tests/test_editor_map.py tests/test_boundaries.py`.

## Phase Risks and Mitigations

- File-format layer identifiers may not survive import: keep tag-to-document binding an explicit adapter responsibility; reject conflict or missing tag instead of guessing.
- Mutable sources and working files drift by design: snapshots record normalized content and artist revision tokens, without silently following their latest on-disk data.

## Phase Completion Checklist

- Sidecar models and transition tests pass; update Tasks 4–6 only in [the plan index](index.md).
