[← Project Format](project-format.md) · [Back to README](../README.md)

# Future Krita and localhost API Contract (v1)

## Status

**Future-only.** No server, route, plugin, or Krita SDK code ships in the
foundation milestone. This document defines the narrow contract that later
editor work must implement and test.

## Client target

- First client target: Krita 5.2+ Python scripting on a locally verified build.
- No Krita version is claimed as tested yet. Any future acceptance record must
  name the exact tested Krita version and host Python combination.
- The client uses only host-side Python and HTTP/JSON. It does not import Core,
  install the Core wheel, or require a matching Python version.
- API major, storyboard schema version, SQLite schema version, and package
  version are independent.

## API v1 surface

JSON over HTTP on `127.0.0.1` only. The API is read-only for project data in v1.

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

## Operational assumptions and limitations

- The server is loopback-only and short-lived; remote access is unsupported.
- Tokens are per session and supplied out of band; there is no token recovery
  endpoint.
- Generated layers are immutable references, never editable project state.
- Rerendering creates a new artifact ID; it does not mutate an imported layer or
  any `.kra`.
- Future work must add the server, plugin, authentication tests, and recorded
  compatibility matrix before this contract is claimed as implemented.

## See Also

- [Architecture](architecture.md) — process and storage boundaries.
- [Project Format](project-format.md) — editor-map schema, ownership transitions,
  and portable paths.
- [README](../README.md) — configuration and offline defaults.
