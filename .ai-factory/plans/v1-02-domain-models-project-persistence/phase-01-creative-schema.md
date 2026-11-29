# v1-02-domain-models-project-persistence — Phase 1: Creative schema and compatibility codec

Plan: [v1-02-domain-models-project-persistence](index.md)  
Tasks: 1–3  
Depends on: `v1-01-project-foundation-architecture` (implemented on `main`).

## Objective

Read historical storyboards without mutation and define an unambiguous v2 creative document whose persisted identity and reading order survive repeated serialization.

## Current-Code Evidence

| Path | Symbols / sections | Why it matters |
|---|---|---|
| `src/nemu_graph/domain/storyboard.py` | `Storyboard`, `Page`, `Panel` | v1 allows empty drafts, orders panels by array, uses UUIDs and forbids extra fields. |
| `src/nemu_graph/domain/revisions.py` | `ProjectDescriptor` | Existing `project_id` is authoritative; descriptor display title and narrative title may differ. |
| `tests/fixtures/example-project/{project,storyboard}.json` | checked-in v1 project and Japanese dialogue | Real migration input; preserve both IDs and text exactly. |
| `docs/architecture.md` | Workspace ownership, Version compatibility, Reserved deterministic composition invariants | Use integer pixel geometry and separate version axes. |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/domain/{values,project,project_codec}.py` | create | Shared metadata types, v2 creative schema and version-dispatched codec. |
| `tests/{test_project_domain,test_project_codec}.py` | create | Strict model and migration tests alongside v1 tests. |

## Task 1: Define stable creative entities

### Intent

Make IDs and source provenance independent of names, order, paths, and downstream generation.

### Implementation Steps

1. In new `domain/values.py`, define `DomainModel` (`extra="forbid"`, reject non-finite floats), shared UUID, exact positive integer, nonblank text, and lowercase SHA-256. Require strict integers for numeric fields and canonical UUID serialization via Pydantic JSON mode. Retain original text without trimming; `Dialogue.text` permits blank lines to preserve v1, while other required creative text rejects blanks.
2. Define `SourceProvenance` as a tagged value: `authored` (optional `source_id`, `source_sha256`, and `anchor`; source ID and digest appear together, anchor requires both) or `legacy_v1` (required raw input `source_sha256` and nonempty JSON Pointer `anchor`, including `/` for the root by this contract). `source_id` is an opaque UUID; path locators belong in source manifests. Do not invent an author, locator, or ID for missing source metadata. Add explicit provenance on every creative entity with an ID.
3. In new `domain/project.py`, define the fields below; use ordered tuples for sequences in Python and arrays in JSON. Defaults for optional refs are `None` and for optional collections are empty; fields marked required have no default. Keep `domain/storyboard.py` and `domain/revisions.py` v1 classes available unchanged for historical callers.
4. Validate locally typed references after indexing chapter-owned scenes, beats, pages and panels. Validate catalog refs against the visual bible at bundle boundaries (Phase 3) so a creative draft can be decoded independently.

### Required Interfaces and Contracts

| Model | Required fields beyond `id: UUID` and `source: SourceProvenance`, unless noted |
|---|---|
| `Project` | `schema_version: Literal[2]` with exact-integer guard; `id` equals `ProjectDescriptor.project_id`; `title`, ordered `chapters`; `locale: Literal["ja-JP"] = "ja-JP"`. |
| `Chapter` | `title`, ordered `scenes`, ordered `pages`; those collections may be empty. |
| `Scene` | `intent`, ordered `beats`; optional `location_id`. |
| `NarrativeBeat` | `intent`; optional `spatial_state`. |
| `SpatialState` (value) | Optional `location_id`; ordered `placements` of `{character_id, appearance_variant_id?, position, facing?}` with unique character IDs; position and facing are descriptive phrases in scene space, separate from page coordinates. |
| `Page` | `panels`, `reading_order`, optional `canvas` (positive integer `width_px`, `height_px`). |
| `Panel` | `intent` (v1 description), optional `beat_id`, optional `camera`, optional `geometry`; ordered `dialogue` and `sfx`. |
| `Dialogue` | `text` (verbatim), `kind: speech/narration/unspecified`, optional `speaker_id` valid only for speech or unspecified. |
| `SFX` | `text` (nonblank), optional `meaning`. |
| `CameraDirection` (value) | Required `framing: establishing/wide/medium/close/detail/unspecified`; optional `angle` and `movement` text. No visual prompt or layout fields. |

- New IDs are allocated once as UUID4 by the writer and preserved on edits, moves and reorders. Import does not regenerate source-supplied IDs. Enforce uniqueness per entity kind across the project; all unqualified IDs are type scoped by their field. `beat_id` must resolve within the panel’s chapter; multiple panels may point to the same beat. Core remains IO-free.

### Requirement Evidence

Original Request 1–2, 4; architecture “Data ownership.” New draft and migrated draft share the same creative model without putting prompts, media or page files in it.

### Error Handling and Logging

Model construction returns Pydantic errors with field locations and stable reasons. No domain logging; repository callers normalize errors and log sanitized codes, never text or validation inputs.

### Tests

`tests/test_project_domain.py`: empty draft, repeated title with different UUIDs, rename/reorder preserves identity, duplicate IDs, cross-chapter or unknown beat, duplicate placement, and forbidden prompt/media/editor fields.

### Acceptance Criteria

- `v1-02-domain-models-project-persistence`: every creative entity has stable typed identity and traceable provenance; narrative and camera values contain no generated or editor state.

### Verification

`python -m pytest -q tests/test_project_domain.py tests/test_storyboard.py` — model checks and unchanged v1 tests pass.

## Task 2: Specify explicit Japanese page reading order

### Intent

Make authorial reading sequence explicit and independent of array order and drawing order.

### Implementation Steps

1. In `domain/project.py`, define `ReadingOrder` (`direction: Literal["rtl"]`, required ordered `panel_ids`) and `LayoutGeometry` (`x_px`, `y_px`, `width_px`, `height_px`, `z_index` integers). `x_px`, `y_px`, `z_index` are nonnegative, sizes positive. Coordinates start at the top left; RTL never flips coordinates.
2. Validate `panel_ids` as an exact permutation of the page’s panel IDs: reject duplicates, omissions, and foreign IDs. `Page` array position determines page sequence within a chapter; `ReadingOrder.panel_ids` alone determines panel sequence. Expose `Page.panels_in_reading_order() -> tuple[Panel, ...]`; do not infer intent from positions.
3. Permit a draft with no canvas and no geometry, or a canvas with partially placed panels. With geometry, require a canvas, bounds `x + width <= canvas.width`, `y + height <= canvas.height`, and unique `z_index` on placed panels (ascending = back-to-front; legal overlap). Geometry remains optional for canonical drafts. A fully placed page needs no different schema version.

### Required Interfaces and Contracts

RTL only in this release; unsupported or missing direction is invalid. The visual list may disagree with reading order deliberately. No layout generator or geometry-based lint is introduced here.

### Requirement Evidence

Original Request 1–2, 9; architecture integer pixel and z-order rules. Test ordinary right-to-left and an intentional geometric exception.

### Error Handling and Logging

Reject invalid geometry or permutation at page validation, with the offending field/category. No logging in model methods.

### Tests

In `tests/test_project_domain.py`, use two same-row panels where input list is `[left, right]`, explicit order `[right, left]`, and z-order differs. Assert accessor order, test an author override, empty draft, partial placement, bounds and type errors, duplicate z-index, missing/foreign IDs and `ltr` rejection.

### Acceptance Criteria

- `v1-02-domain-models-project-persistence`: an explicit Japanese RTL order is persisted and used independently of geometry and z-order.

### Verification

`python -m pytest -q tests/test_project_domain.py` — order and geometry cases pass.

## Task 3: Define deterministic versioned JSON and v1 migration

### Intent

Support old projects and new writers without retconning existing revisions or silently dropping keys.

### Implementation Steps

1. Implement pure `decode_project(data: bytes, descriptor: ProjectDescriptor) -> Project` and `encode_project(project: Project) -> bytes` in new `domain/project_codec.py`. Share strict `decode_json_object(data)` and canonical `encode_json(model)` with new sidecars. Decode UTF-8 only; reject duplicate keys at every depth, unsupported numeric constants, unpaired surrogates in decoded keys or string values (including escaped ones), and non-object roots. Dispatch on exact integer `schema_version` (reject bool, float, missing, zero or future). Validate v1 with the unchanged v1 `Storyboard`; validate v2 with `Project` and check descriptor ID.
2. Migrate v1 into one chapter titled after the old storyboard, with no scenes or geometry. Chapter ID is `uuid5(descriptor.project_id, "nemu:storyboard:v1:chapter")`; retain the v1 page and panel UUIDs, original title, descriptions as intent and dialogue verbatim (including empty lines) with `kind="unspecified"`. Reading order is RTL and preserves the v1 array order; never infer camera, speaker, position, or story beats. Dialogue ID is `uuid5(panel.id, f"nemu:storyboard:v1:dialogue:{index}")` with zero-based index. Compute provenance from SHA-256 of the supplied v1 bytes and original pointers for pages, panels and dialogue; root and synthetic chapter use root anchor. The persisted v2 provenance remains unchanged on subsequent reads.
3. Add `validated_for_write(model)` in `domain/project_codec.py`: dump to plain Python data with `model_dump(mode="python", round_trip=True, warnings="error")`, then call the expected model class's `model_validate` on that data so nested model instances are rechecked. Use the validated result for serialization and subsequent reference checks. Do this before JSON-mode dumping, which can turn a non-finite value into `null`; keep the v1 byte encoder unchanged. Apply this boundary to the creative document, sidecars, and submitted review/legacy artifact records.
4. Encode validated models using `model_dump(mode="json")`, `json.dumps(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)` and one LF, UTF-8 without BOM; include defaults and nulls. Semantic arrays keep order. Reject a lone Unicode surrogate rather than replacing it or letting an untyped encoding failure escape. Document raw historical digest vs canonical new bytes; no rewrite on load and no down-conversion. Future shape changes require a new explicit version, pure sequential migration with validated inputs, real prior fixtures, and reader-first release; future unknown versions fail closed.

### Required Interfaces and Contracts

V1 public model entrypoints still parse v1 only. `decode_project` is the read-through upgrade entrypoint; `encode_project` writes v2 only. Descriptor bytes and the SQLite schema have independent version numbers. Same exact input and descriptor produce byte-identical migrated v2; differently formatted v1 inputs may have different provenance hashes but produce the same IDs. A canonical v2 decode/encode cycle is byte-identical.

### Requirement Evidence

Original Request 1, 3, 8–9; `tests/fixtures/example-project/`; architecture “Version compatibility.” Historical reads retain original stored hashes and ordering.

### Error Handling and Logging

Pure codec raises `ValueError` subclasses for decoding, version, descriptor mismatches and Pydantic validation failures. Translate Pydantic serialization errors in `validated_for_write` to a sanitized `ValueError`; safe event/error mapping belongs to the repository. Failed migration yields no replacement document.

### Tests

`tests/test_project_codec.py`: migrate real v1 fixture twice and compare exact bytes, stable IDs and Japanese text; verify provenance digest/pointers, no v1 input mutation, v2 round-trip, equivalent formatting with unchanged IDs, unknown/future/type-skewed version, duplicate key, malformed UTF-8/JSON, a lone surrogate, extraneous fields, mismatched descriptor, and a nested field made invalid after construction.

### Acceptance Criteria

- `v1-02-domain-models-project-persistence`: the checked-in v1 fixture yields a deterministic v2 rendition, and the canonical v2 rendition round-trips byte-for-byte.

### Verification

`python -m pytest -q tests/test_storyboard.py tests/test_project_domain.py tests/test_project_codec.py` — both schema generations pass offline.

## Phase Risks and Mitigations

- Assigning IDs from titles or positions breaks edits: only initial legacy dialogue import uses its fixed positional anchor; persisted IDs are subsequently authoritative.
- Guessing a grid for older pages would change creative intent: migrated layout remains unplaced.

## Phase Completion Checklist

- All three task gates pass and only [the plan index](index.md) is updated for progress.
