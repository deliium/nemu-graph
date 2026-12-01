# Phase 1: Extend the versioned Visual Bible

Plan: [v1-07-concept-art-visual-development](index.md) · Tasks: 1–2 · Depends on: v1-02 and v1-05.

## Objective

Represent all four design tracks in the existing catalog and exchange reviewable concept packages without changing historical revision bytes.

## Current-Code Evidence

| Path under `src/nemu_graph/` | Existing contract |
| --- | --- |
| `domain/visual_bible.py` | `ConceptBrief`, `DesignVariant`, `DesignApproval`, `VisualBibleEntry`, `_catalog_is_consistent`, `_validate_entry` |
| `domain/values.py`, `domain/assets.py` | `VersionRef`, `SourceProvenance`, `WorkspacePath`, `ConceptAsset`, `CatalogBlobRef`, `GenerationProvenance`, `AssetManifest`, `validate_asset_links` |
| `domain/project_codec.py`, `repositories/sqlite.py` | Canonical JSON, normalized legacy `AssetManifest`, `_catalog_collections`, cumulative immutable records, verified revision reads |
| `domain/story_plan.py`, `domain/continuity.py` | `SourceEventAnchor`, `VisualRequirement`, `PropDeclaration`, `ScopeSubjectV1` |

## Files to Change

| Path | Action |
| --- | --- |
| `src/nemu_graph/domain/visual_bible.py`, `src/nemu_graph/domain/values.py`, `src/nemu_graph/domain/assets.py` | Extend catalog records and validators |
| `src/nemu_graph/domain/concepts.py` | Add source, review and dependency contracts, canonical codecs |
| `src/nemu_graph/domain/project_codec.py`, `src/nemu_graph/repositories/sqlite.py` | Preserve legacy encoding and extend cumulative validation |
| `src/nemu_graph/services/workflow_runs.py` | Define the new recipe selectors and stage types before producers use them |
| `tests/test_visual_bible.py`, `tests/test_asset_manifest.py`, `tests/test_project_codec.py`, `tests/test_project_persistence.py` | Legacy and canonical catalog cases |
| `tests/test_concepts.py` | New concept contract and codec cases |

## Task 1: Extend canonical catalog records

### Intent

Publish exact approved concept versions in `AssetManifest.visual_bible`, where v1-06 already resolves approved designs.

### Implementation Steps

1. Extend `VisualBible` with `props: tuple[Prop, ...]`, following `Location` (`id`, `version`, `source`, `name`, `description`). Add `prop` to `SubjectRef` and `EntrySubject` kinds, exact subject validation and repository cumulative ordering; no new subject ID from LLM output. Props must already be cataloged at start (fixture or explicit artist-authored v2 catalog publication). Project style remains the existing singleton subject with no `ref`.
2. Extend `ConceptBrief` with optional `design: BriefDesignV1` and `DesignVariant` with optional `style_guide: StyleGuide`. Put these value types in `visual_bible.py` to avoid a domain cycle. `BriefDesignV1` has `schema_version=1`, track, sheet kinds, `facts`, `uncertainties`, `proposals`, typed pinned `sources` and `planner_digest`. Each sourced fact preserves a validated fact ID and source pointer; each uncertainty/proposal has its own text and zero or more allowed source IDs. Keep artist constraints in the existing `ConceptBrief.constraints` tuple verbatim. Use the existing summary fields and asset links. `StyleGuide` has required `ink`, `contrast`, `screentone`, `mood` and optional `avoid`, each up to eight nonblank rules (256 UTF-8 bytes per rule); require it for new structured style variants and forbid it on other structured tracks.
3. Extend `SourceProvenance.kind` with `concept_planned` and `concept_generated`, requiring the existing `source_sha256` to be the canonical input/request digest, with null `source_id` and `anchor`. Restrict their use to structured briefs and Core-generated variants/concept assets in the v1-07 service and repository publication validation; approval/entry use `authored` without synthetic source IDs. Artist-imported variants/assets use `authored`; provider suggestions retain their attribution even after approval.
4. Reuse `DesignApproval` as the persisted `ApprovalDecision` for `approved` and `rejected` (expose `ApprovalDecision = DesignApproval` in `visual_bible.py`). Keep revise commands and notes outside canonical approval records. Keep the existing `VisualBibleEntry` statuses for legacy reads; `superseded` is a historical view of an older approved entry version, never a destructive edit. Extend `_validate_entry` so newly structured records must match the brief's **exact** subject version; retain legacy logical matching for old records. The canonical slot remains `(subject kind, subject UUID or null)`, with one active approved entry and immutable history.
5. Keep creative project, revision and asset schema version axes unchanged. The new feature's subdocuments are version 1. Make the serializers for `VisualBible.props`, `ConceptBrief.design` and `DesignVariant.style_guide` omit only the empty/absent new fields, regardless of validation/dump round trip; use a targeted wrap serializer at these owning models with the existing `model_dump(mode="json")`/`encode_json` pipeline. Preserve all other old defaults, array order and hash behavior. Do not backfill historical records or expand Markdown front matter in `domain/visual_sources.py`. Older binaries may reject enhanced catalogs; document that explicitly.
6. Add `DesignVariant.sheets: tuple[DesignSheetV1, ...]`, omitting the field when empty by the same legacy serializer. Each item is `(kind, asset: VersionRef)`. For a variant referencing a structured brief, entries are unique, in track order, contain only requested kinds, and their ordered asset refs equal `concept_assets`. An approved structured variant must cover every requested kind; a draft may have fewer. Validate these relationships against the exact brief and asset records, including imported records, in the existing catalog/manifest validators. Persist this association in the canonical catalog so future reference selection does not require the review database. Legacy variants without sheets remain valid.

### Required Interfaces and Contracts

| Track | Exact subject | Ordered allowed sheet kinds |
| --- | --- | --- |
| `character` | `character` or exact `appearance` with existing owner | `turnaround`, `expressions`, `costume` |
| `location` | `location` | `environment` |
| `prop` | `prop` | `object` |
| `style` | `project_style` | `style_sample` |

A structured brief needs 1–3 distinct valid sheet kinds, each explicitly selected at start; style also has typed textual guidance. All approvable variants still have at least one exact `ConceptAsset` (one for each requested sheet kind in the new path). Comparisons display the same brief and subject, never a guessed entity by name. Props are ordinary Core catalog entities; no requirement to invent prop IDs from script text.

### Requirement Evidence

Original Request §§1–5 and 10–11; index cases A–C and F; v1-02 catalog and v1-06 pin resolution.

### Error Handling and Logging

Pure codecs/validators are silent. Write boundary maps malformed or mismatched new links to `invalid_data`, read corruption to `storage_error`; reuse fixed revision event names and safe ID/status/error fields.

### Tests

Golden normalized bytes/hashes from the existing v2 fixture and synthesized v1 sidecars; unchanged legacy Markdown parse and creative publishing; existing accepted approval records; all four structured tracks; bad track/subject, exact versions, missing style rules, missing/duplicate/mismatched sheet refs, unresolved props and immutable cumulative prop history. A canonical approval loaded with no review DB still identifies its primary sheet.

### Acceptance Criteria

`v1-07-concept-art-visual-development` extends the existing canonical sidecar and leaves prior canonical bytes and version semantics intact.

### Verification

`python -m pytest -q tests/test_visual_bible.py tests/test_asset_manifest.py tests/test_project_codec.py tests/test_project_persistence.py tests/test_visual_sources.py tests/test_boundaries.py`

## Task 2: Define review packages and dependency identities

### Intent

Make alternatives, decisions and downstream freshness deterministic, independently of renderer and editor availability.

### Implementation Steps

1. Define strict frozen `ConceptInputV1` in `domain/concepts.py` and its shared source-reference value `ConceptSourceRefV1` alongside `BriefDesignV1` in `domain/visual_bible.py`. One run selects one track/subject. The authored input pins `story_plan_id`, track/subject and contains sorted unique fact IDs and constraints (max 24 facts, 12 constraints, 256 UTF-8 bytes each). Fact sources are typed: `catalog` (exact subject ref and allowed field), `world` (exact SHA-256 of the owned JSON plus fact ID), or `story_event` (StoryPlan ID, event ID and event digest). The authored document carries fact IDs/text and optional event IDs; the binder constructs the digest references, rather than asking the document to self-hash. The compact brief also retains bounded uncertainty and proposals (max 8 each), with provenance distinct from explicit facts. Never promote model free text to fact.
2. Define `DesignCandidate` with exact `ref`, `brief`, `variant`, optional `revises_candidate`, zero-based `round`, and `alternative_key`. Store sheet bindings on the linked variant only. For artist mode the alternative key is a caller-assigned UUID declared with an artist label and description before dispatch (1–3 per planned round); for fixture media derive the key from the normalized suggestion slot after planning. Treat these keys as comparison identities, distinct from the candidate version and review IDs. Persist candidate payload once; derive `draft` from missing requested sheets, `candidate` from a complete open round, `approved` from an applicable canonical entry, `superseded` from a later canonical version or closed unselected complete candidate, and `rejected` from a recorded reject. Derive status using the reader's explicit visual revision or its captured current HEAD, independently of the historical round selector. The review set contains 1–3 complete alternatives sorted by stable ref. Only a candidate from that exact review set is selectable.
3. Define `ConceptReviewCommandV1(decision_id, review_id, expected_head, expected_entry, candidate, action, reviewer_id, note)`; exact version refs and strict integers; `approve`/`reject` require candidate, `revise` requires candidate and note, `reject` closes the round/run without a replacement, and note is optional for the other actions. `expected_entry=None` means the selected slot had no approval. Use one shared validator for CLI and future editor requests.
4. Define `ConceptDependencyV1` as `(slot, subject: VersionRef | None, fingerprint: Sha256)`, with `slot` the logical catalog key, `subject` the exact requested version (`None` only for style). Fingerprint canonical JSON of `{applicable_entry, approval, variant, media: [{asset, blob_id, sha256}], style_guide}` or the tagged `absent` result for that requested slot. The reader compares the stored fingerprint to re-resolution, including absent tokens. Separate dependency envelopes (Phase 4) identify a visual consumer; no concept data enters narrative artifacts.
5. Encode versioned input/package/command/dependency DTOs using stable UTF-8, sorted keys, compact JSON, strict unknown-key rejection and SHA-256 verification on stored reads. Reject input bytes over 64 KiB before parse; server-side canonical package cap 256 KiB. Derive IDs with UUIDv5 and namespaced canonical keys (fixed namespace `898528b6-9749-50a6-a167-a23aaee22fd3`); UUIDs supplied by the human for decisions are caller idempotency keys. UUID collisions with unequal canonical bytes are conflicts, never updates.
6. Define runtime selectors in `services/workflow_runs.py` before Task 3 uses them: add `GenerationMode="visual-development"`, `ConceptRunInputsV1` on `StartWorkflow`, and stage names `concept_brief`, `concept_candidates`, `concept_review`. Require structural mode, reject legacy concept flags, and validate `structured|fixture` planner, `artist|fixture` media, StoryPlan ID/base, review revision (existing `revision_id`), canonical structural digest, exact track/subject/sheets, input/media/fixture digests and sorted selected reference fingerprints. Require a fixture reply digest only for the fixture planner and an artist manifest digest only for artist media. Leave SQLite codecs, graph stage order, interrupts, and the existing chapter `ApprovalDecision` literal to their existing owners in Tasks 5 and 7; do not alias the domain approval record into the workflow namespace.

### Required Interfaces and Contracts

`ApprovalDecision` is an alias, not a second catalog record. `DesignCandidate` is operational comparison data around a `DesignVariant`; `ConceptAsset` retains its existing blob and `GenerationProvenance` fields. Keep round and decision IDs separate from content hashes.

### Requirement Evidence

Original Request §§1–5, 8–9 and 11; index cases B–E.

### Error Handling and Logging

No logging from pure DTOs. Invalid caller data fails `invalid_data`; invalid stored payload, schema, reference or digest fails `storage_error`; an unequal command under an existing decision UUID fails `workflow_conflict`. Never include free text in error diagnostics.

### Tests

Strict schema/version and size checks, malformed/duplicate anchors and alternative keys, distinguishing authored constraints and inferred uncertainty, compare order, asset-kind coverage, invalid actions, deterministic bytes/IDs, absent and changed dependency fingerprints; validate each planner/media selector and reject foreign recipe flags.

### Acceptance Criteria

`v1-07-concept-art-visual-development` represents alternatives, exact selections and dependency pins without duplicating catalog approvals or treating an unreviewed variant as canonical.

### Verification

`python -m pytest -q tests/test_concepts.py tests/test_visual_bible.py tests/test_boundaries.py`

## Phase Risks and Mitigations

- New default fields can perturb historical catalog hashes. Verify normalized hashes and canonical serialization with existing fixtures before adding workflow code.

## Phase Completion Checklist

- Tasks 1–2 meet acceptance criteria; run their verification commands and update only the [v1-07-concept-art-visual-development index](index.md).
