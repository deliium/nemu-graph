[← Workflow Runtime](workflow-runtime.md) · [Back to README](../README.md) · [Krita Contract →](krita-contract.md)

# Project Format and Compatibility

This page defines the on-disk contract implemented by the domain and
persistence milestone (`v1-02`). It covers creative documents, sidecars,
version axes, serialization, source normalization, artifact paths, and artist
ownership.

## Version axes

Package version, creative schema, revision manifest schema, sidecar schemas,
SQLite `user_version`, and the future API major are independent.

| Axis | Supported now | Notes |
|---|---|---|
| `project.json` descriptor | 1 | Unchanged workspace identity. |
| `storyboard.json` | 1 read-only, 2 canonical | V1 is migrated in memory; v2 is written. |
| v2 `manifest.json` | 2 | Binds storyboard, assets, and editor map digests. |
| v1 `manifest.json` | 1 | Historical reads only; still published by the legacy writer. |
| `assets.json` / `editor-map.json` | 1 | Present only for manifest v2. |
| SQLite `user_version` | 1 | Creative `state.sqlite3`; no DDL change for v2 payloads. |
| Workflow effects `user_version` | 7 | Runtime-only `.nemu/workflow-effects.sqlite3`; v5 added story-plan tables, v6 continuity, v7 concept review and visual projections. |
| `StoryPlan` artifact | 1 | Separate canonical JSON keyed by SHA-256; independent of project/storyboard versions. |
| Continuity artifact | 1 | Runtime-only, recipe `1`; independent of project/storyboard versions. |
| Concept registry request | 5 | Run registration selector shape; earlier shapes remain read-only. |
| Concept input / package / projection | 1 | Canonical JSON documents keyed by SHA-256; projection payloads also schema `1`. |
| Future HTTP API | 1 | Additive fields tolerated; major 2 for breaking changes. |

Unknown or missing versions fail closed. Future breaking shapes require a new
explicit version, a pure sequential migration with validated inputs, real prior
fixtures, and a reader-first release.

## Revision directory

A v1 revision contains:

```
storyboard/revisions/<revision_id>/
  manifest.json      # schema v1
  storyboard.json    # schema v1
```

A v2 revision contains:

```
storyboard/revisions/<revision_id>/
  manifest.json      # schema v2
  storyboard.json    # schema v2
  assets.json        # schema v1
  editor-map.json    # schema v1
```

`manifest.json` is published first. Readers consult SQLite before opening any
file; a directory scan is not a publication listing.

## Creative document (v2)

`storyboard.json` is the sole canonical narrative/layout document. It contains:

- `Project`: project ID, locale `ja-JP`, title, ordered chapters.
- `Chapter`: title, ordered scenes and pages.
- `Scene` / `NarrativeBeat`: authorial intent and optional scene-space staging.
- `SpatialState` / `CharacterPlacement`: descriptive positions in scene space,
  separate from page pixels.
- `Page`: ordered panels, explicit `reading_order` (`direction: "rtl"` and the
  exact panel ID permutation), optional positive integer canvas.
- `Panel`: intent, optional beat reference, optional camera direction, optional
  integer geometry, ordered dialogue and SFX.
- `Dialogue` / `SFX`: stable IDs, verbatim text, optional speaker/meaning.

Every entity with an ID carries `SourceProvenance`:

- `authored`: optional opaque `source_id`, source digest, and JSON-pointer
  anchor. The source ID and digest appear together; an anchor requires both.
- `legacy_v1`: required raw input digest and non-empty JSON pointer. `/` means
  the document root.

IDs are allocated once and preserved across edits, moves, and reorders. Import
never regenerates source-supplied IDs. Uniqueness is enforced per entity kind
across the project.

Geometry uses top-left integer pixels and nonnegative `z_index` (ascending is
back-to-front). A draft may have no canvas or partial placement. Panels with
geometry require a canvas, in-bounds rectangles, and unique `z_index` on placed
panels. Coordinates are never flipped for RTL.

### Explicit Japanese reading order

Panel array order is storage order. `Page.reading_order.panel_ids` is the only
authority for reading sequence. It must be an exact permutation of the page's
panel IDs. A page may deliberately order the right panel first while storing the
left panel first, or deliberately override visual position.

## V1 migration

`decode_project` dispatches on the exact integer `schema_version`:

- v1: validated with the unchanged v1 `Storyboard` model, then migrated in
  memory.
- v2: validated strictly and required to name the descriptor's project ID.

Migration creates one chapter titled with the old storyboard title, no scenes or
geometry, preserves page/panel UUIDs, imports dialogue verbatim as
`kind="unspecified"`, and sets RTL order to the v1 array order. Dialogue IDs use
`uuid5(panel.id, "nemu:storyboard:v1:dialogue:<index>")`. Provenance points at
the original JSON pointers and hashes the supplied v1 bytes. The chapter ID is
`uuid5(project_id, "nemu:storyboard:v1:chapter")`. Same bytes and descriptor
produce byte-identical migrated v2; differently formatted v1 input keeps the
same IDs but records a different raw digest.

Reading a v1 revision never rewrites it. Importing a document or publishing a v2
child is the explicit migration boundary.

## Canonical serialization

V2 documents and sidecars are UTF-8 without BOM, sorted-key, compact JSON with
one trailing LF. Defaults and explicit nulls are included; semantic arrays keep
their order. Before serialization, a model is dumped to Python and revalidated,
so nested mutations (including non-finite floats) cannot silently become
`null`. Decoders reject duplicate keys at every depth, non-finite numbers,
unpaired surrogates, malformed UTF-8, and non-object roots.

A canonical v2 decode/encode cycle is byte-identical. The raw digest of a
historical v1 file is recorded separately from the canonical v2 bytes.

## Visual bible and Markdown sources

`assets.json` contains a cumulative, immutable catalog:

- `Character`, `AppearanceVariant`, `Location`, `ConceptBrief`.
- `DesignVariant`, `DesignApproval`, `VisualBibleEntry`, `ConceptAsset`.
- `SourceRecord` for normalized Markdown imports.

A structured `ConceptBrief` adds `track`, `subject`, ordered `sheet_kinds`,
source-pinned `facts`, `uncertainties`, and artist `constraints`; visually
approved briefs also carry a `design`. A `DesignVariant` carries the sheet
bindings (`kind → asset UUID@version`), optional manga `StyleGuide` guidance
(ink, contrast, screentone, mood), and legacy concept-asset references. A `VisualBibleEntry`
binds the active approved variant and its approval for exactly one subject;
`status` is `draft`, `approved`, or `retired`. `ConceptAsset` records
`origin: generated|artist`, an immutable blob reference, and generation
provenance for generated sheets. These records extend the existing catalog and
are not a second source of truth.

Each versioned record carries `id`, positive integer `version`, and provenance.
Historical versions are immutable. Pinned references (`VersionRef`) resolve an
exact version; a creative placement or dialogue reference without a version
resolves the latest logical entry in that revision's catalog. Approvals pin an
exact design variant. Only the latest entry version per logical entry ID
participates in the at-most-one-approved-entry rule for a subject.

An explicit Markdown source lives under `visual-bible/` or `knowledge/`:

````markdown
```json
{
  "schema_version": 1,
  "record_type": "character",
  "id": "80000000-0000-4000-8000-000000000001",
  "version": 1,
  "fields": {"name": "Aoi"}
}
```

# Aoi

Rain-soaked student.
````

The fenced JSON object supplies structured fields except `description`; the body
supplies the description. LF and CRLF are accepted. The original bytes are
hashed; normalized text is stored in the revision and later reads never reparse
a mutable file.

A new Markdown import returns both a normalized record and a `SourceRecord`.
Publication reopens the explicit path and requires both to match the submission
exactly. A new Character, Location, or ConceptBrief that claims its own Markdown
source must be paired with a newly introduced source record. Editing the file
requires a new version and a new import. Structured-only records are valid with
authored provenance lacking a source locator.

## Assets and immutable paths

- Generated render/layered/export references keep the kind-scoped paths under
  `renders/`, `pages/layered/`, and `pages/exported/`.
- Reference and concept blobs are stored under `.nemu/assets/<blob_id><suffix>`
  with `.png`, `.jpg`, `.jpeg`, or `.webp`.
- Paths are canonical project-relative POSIX paths. Absolute paths, traversal,
  backslashes, control characters, `:`, symlinked components, and
  non-canonical spellings are rejected.
- Every blob reference carries a SHA-256. Reads verify the returned bytes;
  streaming verification hashes without retaining large media.
- Generated provenance carries prompts, renderer/version, pixel dimensions,
  optional seed, scalar JSON parameters, and ordered pinned reference and
  visual-bible versions. It never carries credentials, SDK types, or pixels.

The catalog is cumulative across revisions. Parent source/catalog/artifact
records must be preserved with identical values. New logical IDs start at
version 1; versions append without gaps. A physical blob ID, artifact ID, or
path cannot be rebound to different bytes.

## Editor map and artist ownership

`editor-map.json` maps:

- A page ID to an exact layered page artifact and optional ORA `.ora` path.
- A page ID to an optional artist working `.kra` path under `krita/`, with an
  opaque artist revision ID.
- A panel ID to explicit tagged layer/group bindings with owner `generated` or
  `artist`.

Tags are UUIDs. A parent must be a group in the same document and panel; cycles
and mixed-owner parent chains are rejected. ORA bindings are generated-only.
Working and ORA documents have independent tag namespaces.

Generated publication preserves the whole working mapping byte-for-byte,
including absence, and cannot add or change a working document. An artist
publication may introduce a working mapping, add bindings, claim a generated
target, change path/bindings with a new artist revision ID, or advance the ID
alone to attest an external save. Protected artist bindings retain tag, panel,
owner, target kind, and parent.

Core never reads or writes `.kra` bytes. A newly registered or changed working
document must already be a safe regular file. Back up `.kra` files and Markdown
sources separately from Core-owned data.

## Publication and reads

Publication validates identities, references, ownership transitions, source
reimports, and artifact digests inside the existing `BEGIN IMMEDIATE` critical
section. It writes `manifest.json`, `storyboard.json`, `assets.json`, then
`editor-map.json` exclusively, and only then inserts the revision row and
advances the head. Partial files remain invisible. An identical retry may reuse
matching orphan bytes; a different payload with the same ID is a conflict.

`SQLiteProjectStore.open` is the initializing/write entrypoint.
`open_existing` requires an existing regular database, connects read-only, does
not bootstrap, and rejects writes. Reads require canonical v2 bytes and matching
digests, validate all cross-document links, and never fall back to an older head
or an empty sidecar.

## StoryPlan artifact

A story plan is a runtime artifact, not a creative revision. It lives in
`.nemu/workflow-effects.sqlite3` under its own schema version, content address,
and run association and is never written into a revision directory or
`state.sqlite3`. It may be read by plan ID or run ID without opening the
creative store, a checkpoint saver, the source file, or a provider.

The artifact carries exact explicit dialogue and source anchors, but no raw
chapter document. Its byte-level source provenance is the pinned Markdown
SHA-256 plus per-event spans/digests; publication re-checks those against the
pinned bytes. Sharing a plan across runs requires identical provenance and
identical canonical bytes. Reading validates the artifact digest, provenance
columns, and typed coverage/dialogue/page invariants before exposure. A corrupt
or misbound row is a `storage_error`, never an empty plan or an older version.

## Continuity artifact

A visual-continuity artifact is also a runtime artifact. Authored evidence is a
strict UTF-8 JSON document under `scripts/` (`schema_version: 1`) that names the
exact published StoryPlan SHA-256, declares characters/traits, named costumes,
recurring locations and props, then lists ordered observations and transitions
anchored to `(event_id, event_sha256, ordinal)`. Optional `panel_bindings` map a
real chapter panel UUID to one event; bindings are unique and nondecreasing along
v2 page/reading order. Free-form prose, headings, and page geometry never become
facts.

Observations record authored values. Transitions record an explicit source or a
decision UUID plus the same event anchor. Neither form claims that the engine
interpreted prose. The engine accepts commands (`set`, `clear`) and typed slots:
costume, presence, scene location, relative position, facing, prop custody, and
location-scoped environment values. Immutable traits live only in declarations;
changing one is a new document and a new run.

The published `ContinuityArtifact` (schema `1`, recipe `1`) carries project,
chapter, and base-revision IDs plus StoryPlan, storyboard, evidence, and catalog
digests. It has no run ID, timestamp, renderer, configuration, or path. Scene
entry/exit and bound-panel snapshots separate confirmed, missing, and disputed
slots, scope subjects, inferred `UUID@version` candidates, and optional exact
approved asset pins. Findings use fixed codes (for example
`unexplained_costume_change`, `prop_custody_conflict`, `spatial_conflict`,
`transition_precondition`, `panel_binding_missing`) with previous/current event
anchors and a fixed remediation. A valid authored contradiction produces
findings; malformed, stale, or oversized evidence never publishes.

Approved Visual Bible pins are resolved only from the pinned revision: the latest
entry per logical ID, status `approved`, an approved decision, and an exact
subject version. A disputed costume suppresses its character's pins; absence of
an approval is a valid text-only result; broken linkage is `storage_error`.
`RenderRequest.continuity_references` is empty unless a caller explicitly opts
in.

## Panel-direction artifacts

Panel direction is a runtime artifact family, not a creative revision and not
the storyboard `Panel` schema. It lives in `.nemu/workflow-effects.sqlite3`
(effects schema `8`) and is never written into a revision directory, a panel
prompt, or `state.sqlite3`. Three independent contracts are content-addressed:

| Artifact | Identity and content |
|---|---|
| Page seed (`DirectionPageSeedV1`) | Canonical bytes addressed by SHA-256. Carries exact project/chapter/base/visual revision IDs, StoryPlan and continuity IDs, one page's ordered beats/scene intersections, source excerpts, verbatim text ledger, one-based subject aliases, beat-end continuity snapshots, one depicted segment per beat/scene capture, and per-slot approved/design text evidence. Schema `2` adds explicit segments; canonical schema `1` still decodes and re-encodes byte-identically. |
| Page direction (`PageDirectionV1`) | Canonical bytes addressed by SHA-256. Carries ordered RTL panels with creative fields, one depicted segment per panel, blocking, eyelines, semantic regions, exact text allocations, the page seed evidence, and a page-turn/reveal flag. Schema `1` pages remain canonical and readable; schema `2` adds segments and per-segment visual bindings. |
| Chapter manifest (`PanelDirectionManifestV1`) | Ordered `(page_number, page_sha256, seed_sha256)` refs plus project/chapter/base/visual, StoryPlan, continuity, and optional parent/redirected-page lineage. Its canonical SHA-256 is the direction ID. A manifest may mix inherited schema-`1` sibling pages with a schema-`2` redirected page. |

Text allocations copy each source `StoryDialogue` payload and payload digest
verbatim. The exact author markers `SFX` and `Narrator` classify an anchored line
as `sfx` or `caption`; other speaker labels stay `dialogue`. Panels never store
rewritten prose, rendered prompts, image bytes, dimensions, overlap, or page
coordinates.

Each panel reserves exactly one `visual_focus` region and may reserve ordered
`dialogue`, `caption`, and `sfx` regions. Each text allocation must own a
distinct same-kind region and every non-focus region must be used. RTL order is
the panel tuple order, never derived from screen position; panel identity is
`uuid5(chapter_id, "nemu:panel-direction:v1:<story_plan_id>:<page>:<rtl_ordinal>")`.
A page may contain multiple beats and deliberate pacing variation; a silent or
reaction panel may echo exactly one adjacent story beat and has no text regions.

A schema-`2` panel also names exactly one depicted segment, and the page stores
one segment per verified `(beat, scene, capture event)` in narrative order. A
segment binds its visible character aliases, confirmed location, and the exact
approved/design fallbacks resolved for that capture. Staging therefore cannot
combine a character who left, a different costume, or another location from a
sibling segment. A schema-`1` page has no explicit selector; its renderer adapter
uses the first covered beat's first capture and only evidence that can be matched
to it. If the canonical page cannot disambiguate two approvals for one subject,
that reference is omitted and the grounded text is used instead.

Approved design evidence is pinned by exact entry/approval/variant versions and
asset digests. A slot without an approval falls back per slot to the exact
catalog description, then continuity declaration names/traits, then a source
label/excerpt. Disputed or missing state is never promoted to fact. The model
receives only a bounded alias projection; approved style `avoid` rules are the
only later renderer negative input.

Redirection creates a new immutable manifest. Exactly the selected page is
recomputed from the parent's verified seed and note; every sibling page reuses
the parent's verified page bytes and panel IDs. The parent and all earlier
directions remain readable. An inherited page can be redirected again from the
child; approvals are never rebased by a redirect. A redirected page may be
schema `2` while inherited siblings stay schema `1`. A canonical schema-`1`
parent seed is redirectable only when its stored beat/scene captures provide
exact segment evidence; otherwise the command returns a fixed `invalid_data`
and a fresh direction start is required. Page reads select the first
receipt-backed run link in canonical UUID order, skip still-pending links, and
verify the manifest, receipt, run link, page hash, seed digests, and provenance;
a missing table or mismatched digest is a `storage_error`.

## Structural Nemu exports (v1-09)

Structural Nemu is a derived, offline export of one completed panel direction.
It is not a creative revision, sidecar, prompt, or editable `.kra`. The command
and geometry contract are in [Structural Nemu](structural-nemu.md).

| Artifact | Content |
|---|---|
| Page input (`StructuralPageInputV1`) | Project/chapter/page IDs, preset, and ordered RTL panels with role, shot, camera, emphasis, blocking, eyelines, location placeholder flag, and exact verbatim text allocations. |
| Page layout (`StructuralPageLayoutV1`) | Template ID, integer trim/bleed/safe frames, reading UUIDs, `z_index`, panel/note/art/text rectangles with normalized edges, and display lines. |
| Chapter manifest (`StructuralManifestV1`) | Project/chapter/base revision, direction and StoryPlan digests, preset geometry, chapter fingerprint, and ordered page refs with source page/seed, input, layout, and SVG digests. |

Page fingerprints cover only the projected page input plus engine/SVG versions.
Direction identity and source page/seed digests stay in the chapter manifest, so
an unrelated redirect reuses unchanged siblings. The manifest is written last;
earlier manifests and every referenced page object remain immutable and
readable. Paths are fixed under `pages/exported/structural-nemu/`; callers never
choose output paths. Stable panel UUIDs and bboxes are reusable by later layered
export and `.kra` mapping, but a bbox belongs to its manifest revision because a
redirect may change the intended geometry of its page.

## Concept and visual-development artifacts

Concept review is opt-in and independent of the structural workflow. Artifacts
live in `.nemu/workflow-effects.sqlite3` (effects schema `8`) and immutable
media lives under `.nemu/assets/`; nothing about a concept review enters
checkpoint state or a revision directory.

| Artifact | Content |
|---|---|
| Registration (`ConceptRegistrationV1`) | Normalized seed, pinned StoryPlan/storyboard/catalog digests, reference fingerprints, optional artist media snapshot, and fixture replies digest. |
| Round input (`ConceptRoundInputV1`) | Bounded projection, template/schema digests, content cache key, and effect key. |
| Brief (`PlannedBriefV1`) | Structured `ConceptBrief` plus up to three planned alternatives. |
| Candidate package (`CandidatePackageV1`) | Round, brief, candidates, variants, assets, and exact media metadata. |
| Decision record (`ConceptDecisionRecordV1`) | Idempotency ID, review ID, interrupt ID, exact command, and applied result. |
| Visual projection (`VisualProjectionV1`) | Bounded scene/panel guidance, exact dependency fingerprints, and optional direction/render links. |

Inputs under `visual_bible/inputs/` are strict canonical JSON with
`schema_version: 1`; imported artist sheets are relative PNGs under
`visual_bible/media/`. All documents are content-addressed, length-bounded, and
decoded with exact-digest verification. A concept package is immutable; a round
may contain at most three alternatives and at most nine sheets, and a run may
contain rounds `0..2` (initial generation plus two revisions).

Schema upgrade is explicit. Opening effects storage migrates `7 → 8` by
installing the direction seed, manifest, page, redirect, and publication tables
and advancing `PRAGMA user_version`; it does not rewrite existing story-plan,
continuity, or concept rows. A v7 or earlier database is read-only until that
migration succeeds, and a v8 database missing a direction table fails closed.
`status` and `usage` never migrate or repair storage.

Approval is the only operation that changes the canonical catalog. It publishes
one immutable child revision whose ID is derived from the decision ID; the
child keeps the project, editor map, and all unrelated catalog records
byte-identical, has `origin: artist`, and records the approval plus the new
active entry. Every later reader that treats an approval-derived revision as a
valid visual base must present the stored decision and re-verify that
byte-exact proof; an equal-looking revision without an attestation is refused
as `concept_ancestry_unverified`. Rejection records a rejected decision without
moving the head. A replaced entry keeps its historical versions readable.

Derived freshness is computed, not stored: a projection pins each consumed
slot's fingerprint (project style, location, appearance, or prop), and a
revision change marks an artifact stale only when one of those exact slots
changed. Unrelated approvals never invalidate it. Because the attestation links
live in the effects database, back it up together with `storyboard/`,
`.nemu/assets/`, and `.nemu/state.sqlite3`; losing it makes prior approvals
unverifiable. A migrated database that fails verification is a `storage_error`;
restore a consistent backup instead of editing rows or reconstructing history.
Future renderer (`v1-10`) and editor (`v1-13`) integrations consume these
contracts; they do not add write routes to API v1.

## Render-only draft overlay (v1-10)

Rendering never edits a creative revision, approval, dialogue record, editor map,
or artist file. Each published generation is an immutable overlay:

```
.nemu/renders/live/
  objects/<png_sha256>.png          # scrubbed, pixel-verified PNG
  drafts/<draft_uuid>/manifest.json # canonical render manifest
```

The manifest binds the draft and prompt UUIDs, exact target selectors and request
fingerprints, source and prompt digests, recipe/model/version, seed and requested
dimensions, ordered consumed reference pins, the committed bound-workflow digest,
the sanitized PNG digest/media ID, the original response digest, size, media
type, expected head, and the panel art frame or brief/sheet. It contains no
timestamps, endpoint, raw graph, prompt text, source text, or backend filename.

`objects/<sha>.png` may be shared by multiple drafts when bytes are identical;
draft and manifest identities remain distinct. The render journal in
`.nemu/state.sqlite3` is an additive, versioned extension (`render_schema` and
`render_jobs`). A job is visible only after its local `published` link is
committed at the pinned head; `stale` and `cancelled` rows never link media.
Reads verify the journal link, manifest digest, PNG digest, and dimensions. An
orphan object, a manifest without a link, or a digest mismatch is
`storage_error`; it is never adopted or regenerated automatically.

## Incremental review ledger (v1-12)

Review state is an additive, versioned extension of `.nemu/state.sqlite3`:

```
revision_review_schema      # singleton version 1
revision_review_run         # thread, target, head, accepted parent, budget, status
revision_review_round       # review/candidate identity per round
revision_review_decision    # unique decision, canonical command, intent, outcome
revision_review_stage       # node content key, artifact, disposition
revision_review_attempt     # effect key, ordinal, credit, observed usage
revision_review_accepted    # per-chapter accepted incremental pointer
revision_review_generation  # deferred render requirements
```

Opening a pre-v1-12 project in read-only mode reports no review record and never
creates tables. The first explicit review command installs the tables under
`BEGIN IMMEDIATE`; an unrecognized review schema fails closed with
`storage_error`. Existing `PRAGMA user_version`, revision tables, and render
tables are unchanged.

Immutable candidate material lives outside the creative revision tree:

```
.nemu/revision-review/
  baselines/<sha256>.json           # verified round-zero snapshot
  candidates/<candidate_uuid>.json  # canonical candidate manifest
  members/<sha256>.bin              # preview, snapshot, overlays, media
```

A candidate manifest binds the run, round, project/chapter, creative head,
accepted parent, materialization parent, baseline digest, target, required/
reused/removed node labels, member digests, and ordered author overlays. Member
files are content-addressed and verified before every preview or acceptance.
Acceptance never rewrites a prior candidate, creative revision, editor map,
working binding, or `.kra`.

`.nemu/review-checkpoints.sqlite3` holds the official LangGraph saver state for
review threads. Checkpoint state contains only run/round/candidate/review IDs,
statuses, bounded node labels, retry state, and safe error codes — never edits,
prompts, documents, paths, or preview bytes.

## Errors

Stable categories:

- `invalid_data`: malformed/unknown schemas, bad references, unsafe paths,
  digest mismatches, illegal ownership transitions, non-regular committed files.
- `not_found`: missing project, revision, staged blob, or explicit source.
- `revision_conflict`: stale head, same-ID different payload, downgrade to v1
  under a v2 head, or orphan payload collision.
- `workflow_conflict`: stale review head/entry, an already-consumed review with
  a different decision, or an unreviewable candidate.
- `concept_media_required`: a revision round has no complete successor sheets.
- `concept_revision_limit`: a third revision was requested after round 2.
- `concept_ancestry_unverified`: a visual base lacks a verifiable
  approval-only attestation.
- `storage_error`: filesystem/SQLite failures, missing committed files, busy
  database, or writes attempted through an inspection-only store.

Logs at storage boundaries include event/category and non-secret IDs only. They
exclude document text, prompts, paths, source bodies, `.kra` data, and raw
exceptions.

## Rollout, backup, and recovery

1. Upgrade readers before publishing the first v2 head. Old readers cannot read
   a v2 manifest or its sidecars.
2. Back up `storyboard/`, `.nemu/assets/`, `.nemu/state.sqlite3`, and
   `.nemu/workflow-effects.sqlite3` together while writers are closed. The
   effects database holds StoryPlan, continuity, concept-review, approval
   attestation, and visual-projection records; the creative revision alone is
   not a complete backup. Back up Markdown sources, `visual_bible/` inputs, and
   `.kra` files separately.
3. Effects schema `6 → 7` is an in-place, additive migration under the existing
   project gate. Back up the effects database first. An interrupted or partial
   migration must be restored from that backup; do not hand-edit tables or
   re-run a partially applied version.
4. To downgrade, restore a pre-v2 backup; there is no down-conversion. An
   application that does not understand effects schema `7` cannot read concept
   or projection rows, and older readers must not be pointed at a migrated
   project.
5. On an unknown version, corruption, or missing sidecar, fail closed. Restore a
   known consistent backup and republish explicitly. Never reconstruct history
   by scanning revision directories or by re-deriving approval decisions.

## Fixtures

- `tests/fixtures/example-project/`: historical v1 JSON.
- `tests/fixtures/example-project-v2/`: two-page v2 authoring input with
  Markdown visual-bible sources and sidecar templates. The README explains how
  tests substitute staged blob/artifact IDs and digests.
- `tests/fixtures/visual_bible/v1/`: versioned concept samples. `inputs/` holds
  four track documents, matching fixture replies, artist media manifests, a
  review decision, and a future editor board example; `media/` holds distinct
  synthetic round-zero and revised PNG sheets. Copy `inputs/` and `media/` into
  a workspace's `visual_bible/` tree and replace the zero-filled StoryPlan
  digest. See the fixture README for the exact recipe.

Fixtures contain text and synthetic PNGs only. No `.ora`, `.kra`, renderer,
composer, Krita SDK, or network access is involved.

## See Also

- [Architecture](architecture.md) — process model, boundaries, and publication.
- [Future Krita and Localhost Contract](krita-contract.md) — editor mapping and
  the future API.
- [README](../README.md) — install, CLI, and configuration defaults.
