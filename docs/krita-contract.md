[← Project Format](project-format.md) · [Back to README](../README.md)

# Krita and localhost API contract (v1)

## Status

**Implemented baseline.** The authenticated loopback server, typed read
projections, verified artifact routes, and the opt-in editor command extension
ship in v1-13. The command extension is negotiated through
`GET /v1/capabilities` and is absent when Core starts without `--commands`.
Krita support is limited to the matrix recorded in
[krita-install.md](krita-install.md); the read-only v1 baseline remains valid for
older clients.

The plugin source lives in `plugins/krita/`; it is never imported by Core.

## Client target

- First client target: Krita 6.0.5 Linux x86-64 (Qt 6/PyQt6) Python scripting on
a locally verified build. Krita 5.2.x remains a PyQt5 compatibility target.
- The current acceptance build is KDE Krita 6.0.5; other rows are unverified
  until smoked.
- The client uses only host-side Python and HTTP/JSON. It does not import Core,
  install the Core wheel, or require a matching Python version.
- API major, storyboard schema version, SQLite schema version, and package
  version are independent.

## API v1 surface

JSON over HTTP on `127.0.0.1` only. The API is read-only for project data by default; the opt-in `--commands` extension adds authenticated editor commands.

### Capabilities

`GET /v1/capabilities`

```json
{
  "api_version": 1,
  "core_version": "0.1.0",
  "storyboard_schema_versions": [1, 2],
  "artifact_kinds": ["layered"],
  "layered_media_types": ["image/openraster", "image/svg+xml"]
}
```

The client checks major compatibility before any project call and tolerates
additive fields. A mismatched API major prevents import.

### Layered artifact listing

`GET /v1/projects/{project_id}/revisions/{revision_id}/layered-artifacts`

```json
{
  "artifacts": [
    {
      "artifact_id": "66666666-6666-4666-8666-666666666666",
      "media_type": "image/openraster",
      "sha256": "<64 lowercase hex characters>"
    }
  ]
}
```

- Entries are returned in manifest order.
- An empty `artifacts` list is valid for a revision with no published layers.
- Only IDs present in the revision manifest appear.

### Layered artifact bytes

`GET /v1/projects/{project_id}/revisions/{revision_id}/layered-artifacts/{artifact_id}`

- Streams immutable bytes with the advertised media type and `Content-Length`.
- Only IDs in that revision's manifest can be fetched.
- The client verifies the SHA-256 digest before an explicit artist import.
- No absolute workspace paths or file-write parameters are exposed.

### Editor mapping sidecar

A published v2 revision may include `editor-map.json`. It is data, not a naming
convention:

- A page ID maps to an exact layered page artifact ID/version with an `.ora`
  path under `pages/layered/`, and optionally to an artist working `.kra` path
  under `krita/` with an artist-issued revision ID.
- A panel ID maps to one or more explicit tagged layer or group bindings. Each
  binding carries an opaque tag UUID, a target kind, and an owner
  (`generated` or `artist`). Layer names and indexes are display details only.
- Parent bindings must be groups of the same panel and document, must be
  acyclic, and cannot mix generated and artist ownership.
- A generated refresh may replace the ORA artifact and its generated bindings,
  but it preserves the whole working mapping byte-for-byte. It cannot add,
  detach, or modify a working document.
- An artist transition may introduce a working document, add bindings, claim a
  generated tag, change the path or bindings with a new artist revision ID, or
  advance that ID alone to attest an external save. A protected artist binding
  keeps its tag, panel, owner, target kind, and parent.
- Core never reads, parses, writes, or deletes `.kra` bytes. A newly registered
  or changed working document must already be a safe regular file.

### Errors

HTTP errors use:

```json
{"error": {"code": "stable_code"}}
```

| Condition | Status | Code |
|---|---|---|
| Malformed IDs or request data | 400 | `invalid_data` |
| Missing or invalid token | 401 | `unauthorized` |
| Missing or inaccessible project/revision/artifact ID | 404 | `not_found` |
| Internal storage failure | 500 | `storage_error` |

## Security controls

- Bind only `127.0.0.1`; no wildcard bind and no automatic network discovery.
- Require an out-of-band session bearer token on every route.
- Enforce an exact loopback Host allowlist for the bound port.
- Reject requests carrying an `Origin` header.
- No unauthenticated health route.
- Only explicitly opened projects are reachable.
- Safe request logging is limited to route template, status, elapsed time, and
  non-secret IDs. Tokens, query strings, paths, and payload contents are never
  logged.

## First-client handshake

1. The artist explicitly selects a published revision in the Core-side flow.
2. The artist supplies the loopback port, session token, project ID, and
   revision ID to the Krita client out of band.
3. The client checks `GET /v1/capabilities`; an incompatible major aborts before
   any project call.
4. The client lists that revision's layered artifacts.
5. The client fetches only the artifact the artist selects and verifies its
   digest.
6. On failed negotiation or digest mismatch, nothing is imported.

There is no project discovery, latest-head route, or import on failed
negotiation. The v1 client has no write route; writes to its own working `.kra`
stay in Krita.


## Layered page export import (v1-11)

`nemu page-export` now publishes a derived OpenRaster document plus a
`PageLayerMapV1` sidecar (`*.layers.json`). This is not a v1-02 creative artifact
and does not update `editor-map.json`. It is an immutable historical export that
a Krita client imports explicitly.

The import sequence is:

1. Verify the ORA SHA-256 and the manifest entry before opening anything.
2. Read the layer map and match every stack/layer ID; reject unmatched,
   duplicated, or ambiguous IDs rather than guessing from layer names.
3. Resolve exact structural-to-creative IDs before any revision registration.
   Structural page/panel IDs and render draft UUIDs are not catalog or creative
   IDs.
4. Import the verified ORA into a new artist-selected working `.kra` inside
   Krita. Core never reads, writes, or replaces `.kra` files.
5. Verify the imported tree against the map, then issue host-side opaque working
   tags for verified counterparts only. A user rename after import must not be
   used for identity.
6. Store the artist working revision and working tags through the opt-in
   page-sync command's authorized transition. Generated refresh may replace only
   explicitly selected generated tags and must preserve artist groups, manual
   lettering, and author overlays.

Dialogue/SFX are rasterized in v1-11. Native editable text layers in Krita are
not promised until independently verified. ORA and its mapping remain immutable
historical references; re-export creates new content-addressed members instead
of mutating an imported document.

## Operational assumptions and limitations

- The server is loopback-only and short-lived; remote access is unsupported.
- Tokens are per session and supplied out of band; there is no token recovery
  endpoint.
- Generated layers and exported ORA documents are immutable references, never
  editable project state.
- Rerendering creates a new artifact ID; it does not mutate an imported layer or
  any `.kra`.
- The command extension (`editor_reads` + `editor_commands`) covers jobs, page
  sync receipts, concept snapshots, and native decisions. Read-only mode omits
  those routes entirely.
- Real GUI/layer acceptance is tracked in [krita-smoke.md](krita-smoke.md) and is
  not implied by offline tests.

## Future concept-board exchange (v1-13)

`ConceptBoardExchangeV1` is a local exchange document, independent of the
read-only HTTP API v1. Its `schema_version` is `1`. A client should reject
unknown versions and validate every exact reference before importing an image.

| Field | Contract |
|---|---|
| `project_id`, `chapter_id`, `run_id`, `round` | Exact scope of a single review, with rounds `0`–`2`. |
| `review_id`, `interrupt_id` | Domain review UUID and the separate active LangGraph interrupt ID. Historical packages may omit an active interrupt and cannot drive a new decision. |
| `expected_head`, `expected_entry` | Exact creative revision and prior entry version shown to the artist. `null` entry means the slot had no active approval. |
| `candidates` | Ordered by candidate ID and version. Each row binds the alternative key and exact candidate/variant refs, artist label and description, and ordered sheet rows. |
| `sheets` | Sheet kind, asset `{id, version}`, blob UUID, SHA-256, byte count, media type `image/png`, and an opaque stable tag UUID for candidate-plus-sheet identity. |
| `constraints`, `advisory_notes` | Author constraints and model advice are separate fields. Advice has no authority to approve, rename or replace art. |

The v1-07 preview is `nemu workflow concept-media RUN_ID --project-root PATH
--round N --asset UUID --asset-version N`. Verify the whole PNG against the
exchange digest before explicit import and display the revision and candidate
versions. An export may name only explicit workspace-relative snapshots.
Bad version, size, hash or ownership means aborting the import; the exchange
does not accept absolute paths or arbitrary write parameters. Snapshot
registration publishes `visual_bible/inputs/<command_id>-media.json` once,
returns its relative `media_input` and `media_sha256`, reuses identical retry
bytes, and rejects changed or pre-existing different bytes without deleting
them.

The working board stays in Krita under an artist-issued save revision UUID.
Opaque layer and group tags use the same `generated` and `artist` owners as
`editor-map.json`. A refresh may add generated layers or replace only those the
artist explicitly marked replaceable. It must preserve artist groups, tags
and descendants, and must never move, replace or overwrite a `.kra` document.
An artist may claim a generated layer; a later generation offers a separate
immutable reference. Manual edits enter v1-07 only via an explicit PNG export
and snapshot import. Core does not open or write the `.kra` bytes.

After confirmation, the editor exports `ConceptReviewCommandV1`; the CLI uses
the separate interrupt ID to route it:

```json
{
  "schema_version": 1,
  "decision_id": "10000000-0000-4000-8000-000000000001",
  "review_id": "10000000-0000-4000-8000-000000000002",
  "expected_head": "10000000-0000-4000-8000-000000000003",
  "expected_entry": null,
  "candidate": {"id": "10000000-0000-4000-8000-000000000004", "version": 1},
  "action": "approve",
  "reviewer_id": "10000000-0000-4000-8000-000000000005",
  "note": null
}
```

Use `concept-decide --interrupt-id ID --decision-file PATH`. A revise action
requires a note; approval and rejection have an optional note. An identical
retry reuses the decision ID, review ID and interrupt ID. On a stale conflict,
reload and require a fresh selection and confirmation; do not resubmit
automatically. The CLI accepts the supplied reviewer UUID for local attribution.
The transport establishes the actor independently. Editing a board or
its embedded data cannot confer approval.

## See Also

- [Architecture](architecture.md) — process and storage boundaries.
- [Project Format](project-format.md) — editor-map schema, ownership transitions,
  and portable paths.
- [README](../README.md) — configuration and offline defaults.
