# Phase 1: Lossless source and StoryPlan contract

Plan: [v1-05-script-narrative-planning](index.md)

Tasks: 1–2

Depends on: v1-02, v1-03, v1-04

## Objective

Define one source ledger that can prove complete coverage and one versioned output that can be checked independently of the LLM and the storyboard.

## Current-Code Evidence

| Path | Symbol or contract | Why it matters |
| --- | --- | --- |
| `src/nemu_graph/repositories/script_inputs.py` | Owned, bounded script read | The new recipe should use the existing workspace safety and byte-limit checks. |
| `src/nemu_graph/services/generation_context.py`, `src/nemu_graph/generation/stage_outputs.py` | Existing structured parse and narrative outputs | These are v1-04 contracts; the new parser and `StoryPlan` need separate version axes. |
| `src/nemu_graph/domain/project_codec.py`, `docs/project-format.md` | Canonical document encoding and version axes | Keep StoryPlan bytes independent of project document versions. |
| `tests/fixtures/chapter-script.txt`, `tests/fixtures/example-project-v2/` | Existing script and published catalog examples | Use their existing character, location and Japanese dialogue cases for compatibility evidence. |

## Files to Change

| Path | Action | Required change |
| --- | --- | --- |
| `src/nemu_graph/domain/story_plan.py` | Create | Typed source ledger, options, findings and StoryPlan schema plus validation and canonical codec. |
| `src/nemu_graph/services/script_markdown.py` | Create | Pure bounded Markdown scanner and explicit boundary validation. |
| `src/nemu_graph/repositories/script_inputs.py` | Modify | Expose validated original bytes to the new recipe using the existing owned-read implementation; preserve legacy entry points. |
| `tests/test_script_markdown.py`, `tests/test_story_plan.py`, `tests/fixtures/chapter-story-plan.md` | Create | Test exact source accounting and artifact compatibility. |

## Task 1: Parse Markdown into a lossless event ledger

### Intent

Give segmentation and scene planning a deterministic, bounded inventory; no provider output can change what counts as a source event.

### Implementation Steps

1. Add `parse_chapter_markdown(raw: bytes, options: StoryPlanOptions) -> ParsedChapter` in `services/script_markdown.py`. Use a scanner for the grammar below. Decode strict UTF-8; accept LF or CRLF, reject a BOM, NUL, bare CR and empty/eventless input with fixed diagnostics. Split bytes first so no newline or Unicode normalization shifts offsets.
2. Scan a fenced block before classifying any of its content. Recognize openers with zero to three leading spaces and at least three identical backticks or tildes; close only with the same character, at least the opening length, and trailing horizontal whitespace only. Emit one opaque event including both fence lines; reject unclosed fences. Outside fences, recognize column-one `# ` on the first nonblank line as an optional chapter title and column-one `## Scene:` as a reserved heading. Require a space and a nonblank title after `## Scene:` and a body event before the next heading or end. For dialogue, reserve only column-one `**<speaker>:**` or `> <speaker>:` prefixes, where the speaker contains 1–80 characters, begins with a Unicode letter, and otherwise contains Unicode letters, marks, numbers, spaces, apostrophes, periods or hyphens. Once the prefix matches, require one ASCII space and a nonblank payload; retain every payload byte after that one separator up to the line ending. Lines outside those forms (including ordinary blockquotes without that prefix, bold emphasis, lists, or plain prose) remain opaque events. Do not parse Markdown inside dialogue or interpret HTML or links.
3. Write half-open original UTF-8 byte offsets and inclusive, one-based line ranges for every event, plus the dialogue payload subspan and speaker label where explicit. Number events in source order with 1-based IDs. Keep title, hard-boundary syntax and blank lines in a structural-span ledger; prove the ledger and event spans account for all bytes (including terminators) with no overlap. Opaque text never disappears merely because the parser cannot classify it.
4. Accept `boundary_mode=hybrid|explicit` and repeatable boundary-line overrides. An override names the first line of a ledger event and must be unique and increasing; reject structural lines, the first event of an existing headed scene, and interior fence lines. Each heading or override starts a hard scene; an override within a headed scene starts a new hard scene without inheriting the heading label. In `hybrid`, only the unmarked prefix before the first hard scene (or the entire chapter if there are no markers) is eligible for segmentation. In `explicit`, that prefix is one scene. A first-event override is valid for an unheaded chapter and suppresses segmentation of that scene.
5. Add a recipe-specific call path in `repositories/script_inputs.py`: validate `.md` beneath `scripts/`, use the same symlink and ownership rejection and existing bounded read, and return bytes and SHA-256 from the same read. Keep current `.txt`/`.md` behavior through the existing legacy interface.

### Required Interfaces and Contracts

- In memory, `ParsedChapter` contains source digest and length, structural spans, ordered `SourceEvent`s, and `SourceSegment`s with event ranges, optional heading and explicit/unheaded origin. `SourceSpan` has `byte_start`, `byte_end`, `line_start`, `line_end`. A parsed event carries exact source bytes decoded as text (including original line terminator, if any); a dialogue record carries raw speaker token, exact payload string and subspan. The persisted anchor variant excludes event text, carries its digest, and stores explicit dialogue only in the final typed StoryPlan.
- `StoryPlanOptions` is immutable, serializable and versioned through the run binding: `boundary_mode` defaults to `hybrid`; `boundary_lines` defaults to empty; `max_pages` is a strict integer `1..100`, default `12`. Recipe v1 admits at most 256 events and 64 scenes in addition to existing source and gateway limits. Exceeding a limit fails explicitly with a split/scope diagnostic before affected dispatch; no truncation.

### Requirement Evidence

- Original Request: deterministic syntax, configured scene boundaries, traceable coverage, dialogue fidelity. Manifest cases A–C, F. `docs/workflow-runtime.md` § Structured generation constrains owned reads and old callers; `docs/project-format.md` § Version axes motivates separate formats.

### Error Handling and Logging

- Map input and option failures to stable `NemuError` handling and safe structured findings (`invalid_markdown`, `invalid_scene_boundary`, `source_limit`, `empty_script`); no raw parse exceptions. Pure code emits no logs. At the workflow seam record DEBUG event/segment counts on success and WARN safe failure code; line numbers may be returned to the caller, without source excerpts or file names in logs.

### Tests

- `tests/test_script_markdown.py`: multibyte/CRLF and final-no-newline slice round trips; explicit Japanese dialogue with inline Markdown; opaque ordinary blockquotes and bold prose versus reserved prefixes with empty/missing-space payloads; heading/override combinations in both modes; nested-looking markers and mismatched closing fences; and encoding/empty/bounds failures. Add `tests/fixtures/chapter-story-plan.md` with an unmarked multiparagraph prefix, two explicit scenes, explicit Japanese dialogue and a reveal candidate; preserve the legacy fixture. Cover owned-read compatibility in `tests/test_script_markdown.py`.

### Acceptance Criteria

- `v1-05-script-narrative-planning` yields a deterministic, byte-accounted event ledger; unsupported syntax is visible as an opaque event, and explicit dialogue substrings round-trip exactly.

### Verification

- `python -m pytest tests/test_script_markdown.py tests/test_boundaries.py` — all cases pass with the repository socket restrictions.

## Task 2: Define the versioned StoryPlan and invariants

### Intent

Make absence of traceable coverage and divergence from the source detectable at publication and at readback.

### Implementation Steps

1. In `domain/story_plan.py` define immutable, strict `StoryPlan` v1 with project/chapter/base revision IDs, source digest and length, source anchor ledger (structural spans and event span/digest pairs), effective options, ordered scenes, beats and pages, findings and visual requirements. A scene has its ID, covered event interval, label and origin. Each beat contains ordered event IDs, source spans, emphasis (`low|normal|high`), and no free-form rewrite. Beat and scene IDs are derived from chapter ID, exact local source digest and same-digest occurrence ordinal in the chapter; beat identifiers add the 1-based local beat ordinal. Sequence/position and global offsets are rebuilt during assembly, never part of provider IDs.
2. Add `CoverageFinding(code, event_ids, spans, severity)` for unsupported suggestions, uncertain segmentation, missing/duplicated/reordered events, and explicitly dropped or mutated dialogue. A finding that undermines completeness or fidelity is blocking; a rejected optional inference is advisory. Do not produce a valid `StoryPlan` if a blocking finding exists.
3. Persist event kind on the anchor ledger. On encode and decode require exact event IDs `1..N`, a gap-free byte partition with structural spans, scene and beat ranges that flatten to `1..N` in order, and copied beat spans that exactly match the ledger. Flatten page beat IDs and compare to the ordered beat list; require nonempty pages numbered consecutively from 1 and a count within budget. Require exactly one dialogue record for each explicit dialogue event and none for opaque events; its payload subspan must be inside the event, byte length and digest must match the stored verbatim UTF-8 payload. Keep opaque speech anchored and mark ambiguity. Verify the whole-source digest, anchor digests and copied dialogue slices against the pinned bytes at publication. Standalone decode checks internal consistency, while the store verifies the digest of the entire artifact; neither needs the live source file.
4. Define a page as ordered beat references plus optional `reveal_beat_id` and its evidence event IDs: these must occur together; the revealed beat must open a non-first page and its evidence must fall within that beat. Define `VisualRequirement(kind, label, source_event_ids, origin, catalog_ref?)` for `character|location|prop|style`; require ordered, nonempty existing event IDs for all claims and all event-anchored findings, and restrict catalog references to matching character/location/style kinds. Persist reveal and mention evidence accepted by Task 3. At publication validate literals against source and references against the pinned projection. Merge duplicates by `(kind, exact label, full pinned reference or null)`, taking the ordered union of evidence and retaining first occurrence order.
5. Provide `encode_story_plan(plan) -> bytes` and `decode_story_plan(data) -> StoryPlan` using deterministic UTF-8 canonical JSON and strict version dispatch. Reject malformed content, conflicting IDs, noncontiguous coverage and unknown versions. This is a new artifact codec, independent of project/storyboard schemas, DB schema versions and v1-04 stage payloads.

### Required Interfaces and Contracts

- `StoryPlan` carries its own `schema_version=1`; source indices and page numbers are integers, with bounds checked on read; `StoryPlanOptions` and stable finding codes are shared by parser, stage and workflow.
- Include complete span/digest traceability and verbatim explicit dialogue inside the artifact; do not retain a raw chapter document or model request in the runtime ledger. Checkpoints and receipts carry only opaque IDs/digests and fixed codes. Content-bearing records are accessed only through typed artifact reads.

### Requirement Evidence

- Original Request: validated scenes, beats, source spans, ordering, dialogue fidelity, emphasis, reveal, page count and v1-07 visual handoff. Manifest cases A, C–F, H. `docs/project-format.md` §§ Version axes, Canonical serialization and Visual bible and Markdown sources guide codec and pinned reference semantics.

### Error Handling and Logging

- Reject invalid artifacts on load as sanitized data/storage errors per repository precedent. Keep pure validation free of logging; callers log schema version and bounded counts or a stable error code, never serialized documents or names.

### Tests

- `tests/test_story_plan.py`: canonical Unicode round trip and stable IDs; reject version mismatch, amended source digest against original bytes, gapped/duplicate/reordered event coverage, pages with complete coverage in the wrong order, missing/duplicated dialogue records, altered payload/digest/subspan, and reveal/visual/finding references to absent or wrong-beat events. Exercise decode without the script present.

### Acceptance Criteria

- `v1-05-script-narrative-planning` cannot encode or decode a valid StoryPlan with untraced source events, rewritten explicit dialogue, or out-of-budget pages. Visual handoff includes only source-bound or pinned evidence.

### Verification

- `python -m pytest tests/test_story_plan.py tests/test_boundaries.py` — codec and invariants pass offline.

## Phase Risks and Mitigations

- Markdown renderers may normalize text. Derive byte spans from original bytes and test both common newline styles.
- Two identical scenes may otherwise collide. Distinguish artifact IDs with occurrence ordinals; keep cache IDs independent of occurrences.

## Phase Completion Checklist

- Verify Tasks 1–2 and update only the checkboxes in the `v1-05-script-narrative-planning` manifest.
