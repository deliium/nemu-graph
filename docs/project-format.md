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
| Workflow effects `user_version` | 5 | Runtime-only `.nemu/workflow-effects.sqlite3`; story-plan tables were added in v5. |
| `StoryPlan` artifact | 1 | Separate canonical JSON keyed by SHA-256; independent of project/storyboard versions. |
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
- `DesignVariant`, `DesignApproval`, `VisualBibleEntry`.
- `SourceRecord` for normalized Markdown imports.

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

## Errors

Stable categories:

- `invalid_data`: malformed/unknown schemas, bad references, unsafe paths,
  digest mismatches, illegal ownership transitions, non-regular committed files.
- `not_found`: missing project, revision, staged blob, or explicit source.
- `revision_conflict`: stale head, same-ID different payload, downgrade to v1
  under a v2 head, or orphan payload collision.
- `storage_error`: filesystem/SQLite failures, missing committed files, busy
  database, or writes attempted through an inspection-only store.

Logs at storage boundaries include event/category and non-secret IDs only. They
exclude document text, prompts, paths, source bodies, `.kra` data, and raw
exceptions.

## Rollout, backup, and recovery

1. Upgrade readers before publishing the first v2 head. Old readers cannot read
   a v2 manifest or its sidecars.
2. Back up `storyboard/`, `.nemu/assets/`, and `.nemu/state.sqlite3` together
   while writers are closed. Back up Markdown sources and `.kra` files
   separately.
3. To downgrade, restore a pre-v2 backup; there is no down-conversion.
4. On an unknown version, corruption, or missing sidecar, fail closed. Restore a
   known consistent backup and republish explicitly. Never reconstruct history
   by scanning revision directories.

## Fixtures

- `tests/fixtures/example-project/`: historical v1 JSON.
- `tests/fixtures/example-project-v2/`: two-page v2 authoring input with
  Markdown visual-bible sources and sidecar templates. The README explains how
  tests substitute staged blob/artifact IDs and digests.

Fixtures contain text only. No `.ora`, `.kra`, renderer, composer, Krita SDK, or
network access is involved.

## See Also

- [Architecture](architecture.md) — process model, boundaries, and publication.
- [Future Krita and Localhost Contract](krita-contract.md) — editor mapping and
  the future API.
- [README](../README.md) — install, CLI, and configuration defaults.
