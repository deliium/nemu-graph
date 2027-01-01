# Phase 2: v2-01-v1-compatibility-foundation — Flags, schema and storage

Plan: [v2-01-v1-compatibility-foundation](index.md)  
Tasks: 3–4  
Depends on: Phase 1 / Task 2; Task 4 depends on Task 3.

## Objective

Establish default-off configuration and an additive, immutable V2 extension pin without altering a V1 publication or default entry point.

## Current-Code Evidence

| Path | Symbols / sections | Why it matters |
|---|---|---|
| `src/nemu_graph/settings.py` | `Settings`, `load_settings`, `_safe_validation_message` | Typed `NEMU_*` settings and precedence |
| `src/nemu_graph/domain/revision_bundle.py`, `src/nemu_graph/domain/revisions.py` | `ProjectRevision`, `ProjectDescriptor`, `RevisionManifest`, `ArtifactRef` | Established canonical revision identity and references |
| `src/nemu_graph/domain/visual_bible.py`, `src/nemu_graph/domain/assets.py` | `VisualBible`, `DesignApproval`, `AssetManifest` | Approved facts and versioned assets must retain their serialized form |
| `src/nemu_graph/repositories/workspace.py` | `owned_path`, `encode_json`, `publish_exclusive` | Reuse canonical bytes and exclusive atomic publication |
| `src/nemu_graph/repositories/sqlite.py` | `SQLiteProjectStore.open_existing`, `load_project_revision` | Verified existing revision read before materializing anything |
| `docs/v1-mvp.md` | Configuration precedence; Data ownership and backup | Existing operator behavior |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/settings.py`, `.env.example` | modify | Typed, strictly parsed and documented default-off flags |
| `src/nemu_graph/domain/v2_extensions.py` | create | Immutable pin and extension envelope contracts |
| `src/nemu_graph/repositories/v2_extensions.py` | create | Read-through and exclusive materialization on validated pins |
| `src/nemu_graph/repositories/sqlite.py` | modify | Expose a verified manifest digest from the same inspection read |
| `src/nemu_graph/logging.py` | modify | Allowlist Task 4 events with bounded fields |
| `tests/test_v2_settings.py`, `tests/test_v2_extensions.py` | create | Flags, read-old/write-new, failure, retry and rollback coverage |
| `docs/v2-compatibility.md` | modify | Flag scopes and extension compatibility/backup matrix |

## Task 3: Define default-off feature flags

### Intent
Make each V2 capability opt in independently without commandeering an existing V1 setting.

### Implementation Steps
1. Define `V2FeatureSettings(BaseSettings)` in `settings.py` with the existing `NEMU_` configuration and `v2_creative_development`, `v2_retrieval`, `v2_visual_qa`, `v2_advanced_rendering`, `v2_krita_sync`, all `bool = False`; make existing `Settings` inherit it. Add a before-validator shared across these five fields: accept actual `bool` and case-insensitive strings `true`, `false`, `1`, `0`; reject other scalars, empty and whitespace-only values. Keep explicit env precedence for `Settings`; new `load_v2_feature_settings() -> V2FeatureSettings` uses process env only for `serve`, which has no `--env-file` and must not start validating unrelated provider settings. Reuse sanitized settings error handling. Document names as `NEMU_V2_CREATIVE_DEVELOPMENT`, `NEMU_V2_RETRIEVAL`, `NEMU_V2_VISUAL_QA`, `NEMU_V2_ADVANCED_RENDERING`, `NEMU_V2_KRITA_SYNC`.
2. Treat these values as permissions to activate an implemented V2 adapter, never as evidence the adapter exists. No feature implementations, default alias changes, CLI flags/subcommands, implicit provider switches, media downloads, workspace writes or automatic migrations on settings load. Only the Krita sync setting reaches Task 6's optional discovery key; it never enables V1 commands or a new editor write.

### Required Interfaces and Contracts
The five `Settings` attributes and env keys above. Creative Development governs future authoring extensions; retrieval governs context lookup; visual QA governs assessment; advanced rendering governs nonbaseline recipes; Krita sync governs future V2 editor sync negotiation. V1 concept review, ComfyUI settings and V1 `--commands` stay independent. Settings do not mutate an already pinned run.

### Requirement Evidence
Original Request 4 and exclusions; `docs/v1-mvp.md` Configuration precedence. Test unset, explicit false, single enabled and all enabled; none changes any V1 default, and only enabled Krita flag adds the optional discovery key in Task 6.

### Error Handling and Logging
Invalid values fail through `load_settings` with `invalid_config`, sanitized location/type only. Do not add per-environment logging or dump settings.

### Tests
`tests/test_v2_settings.py`: defaults, explicit dotenv, env-over-dotenv, invalid values and unchanged V1 provider/render defaults. Parameterize all five keys and use `tests/test_v1_compatibility.py` for CLI and artifact equality.

### Acceptance Criteria
Flags are discoverable in `.env.example`, parse predictably and do not cause I/O, provider dispatch or CLI drift.

### Verification
`python -m pytest -q tests/test_v2_settings.py tests/test_v1_compatibility.py`. Expected: all default/explicit-off contract assertions pass.

## Task 4: Materialize versioned extension pins safely

### Intent
Support V2 reads of existing projects and a deterministic V2 first write while retaining V1 as the canonical source of approvals and IDs.

### Implementation Steps
1. Create `V1RevisionPin` (`project_id: UUID`, `revision_id: UUID`, `manifest_sha256: str`) and `ProjectExtensionsV2` (`schema_version: Literal[2] = 2`, `source: V1RevisionPin`) in `domain/v2_extensions.py`. Use existing frozen domain conventions and validate the digest as exactly 64 lowercase hex characters; reject bool/float or missing schema version on wire and unknown fields. No synthetic entries, approvals, defaults for creative data, paths or binary members. New feature-specific payload formats later get separate versioned members and source pins; don't reserve unconstrained JSON.
2. Create `ProjectExtensionRepository(workspace: Workspace)` in `repositories/v2_extensions.py` with `read(revision_id: UUID) -> ProjectExtensionsV2` and `materialize(revision_id: UUID) -> ProjectExtensionsV2`. Open `SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))`, which already checks creative DB `user_version=1` in read mode. Add `SQLiteProjectStore.load_project_revision_with_manifest_digest(revision_id: UUID) -> tuple[ProjectRevision, str]`: carry the raw manifest bytes from `_read_manifest` through `_StoredBundle` for both layouts, run existing publication/bundle validation once, and return its SHA-256, never a re-encoding of historical manifest data. Have the existing `load_project_revision` delegate and return only the `ProjectRevision`. Derive the extension pin from that digest and validated IDs. Permit explicit historical IDs without consulting or updating live head. Unsupported creative SQLite layout already fails on open; preserve the stable error code and surface the recovery guidance below in the docs. No new DB, DDL or database writes for extensions.
3. At `.nemu/v2/revisions/<canonical UUID>/extensions.json`, resolve using `owned_path`, verify a regular file before opening (reject directories, pipes and links), read at most 4097 bytes and reject if over 4096. Parse strict versioned JSON, verify the source pin and compare exact canonical bytes. Only absence at a valid path returns the virtual projection; invalid parent type, permission error or malformed data fails closed. Only `materialize` creates owned directories and writes using `publish_exclusive`; revalidate path ownership after directory creation. On collision, re-read through the same verification path; changed bytes never overwrite. On supported POSIX targets fsync the destination directory and ancestors up through `.nemu` from leaf to parent before reporting success, also on an identical retry (which may be recovering a previous sync failure). A sync failure returns `storage_error` without deleting a potentially committed file. Reader ignores exclusively named publication temporaries. Do not integrate this write into `init`, `plan`, `serve`, or flags evaluation.
4. Publish the operator procedure in `docs/v2-compatibility.md`: stop admitting new work and reconcile external IDs, then stop all Core writers and save/close Krita before copying. If external work is unresolved, preserve the original identity and leave the restored copy inspection-only for that operation until explicit reconciliation. Back up the whole project including SQLite state/checkpoint sidecars and arrange a separate operator backup of artist-owned files if their real storage is external to the workspace. Verify restoration on a separate workspace path before opting in. Disabling flags leaves the V2 installation and its sidecars intact. Downgrading the executable is a separate path: open a verified restored copy with the pinned V1 executable, leaving the original and any newer artist saves intact. For V2 data integrity failure quarantine only the Core-owned V2 subtree on a stopped scratch copy. Never resume a remote effect merely because it is absent from a restored snapshot.

### Required Interfaces and Contracts
Repository dual-reader: absence = virtual V2 pin over verified V1; supported V2 = read as stored; foreign/unsupported/corrupt = explicit failure before writes. `materialize` is the internal opt-in writer for future callers; no new user command or HTTP mutation. Immutable V1 artifacts, manifest member order/hashes and frozen approval provenance never rewritten. Atomic publication only of the V2 sidecar; no multi-store commit and no head CAS required for a historical immutable pin.

### Requirement Evidence
Original Request 2, 3, 8; `docs/v1-mvp.md` Data ownership and backup; `repositories/workspace.py` ownership and canonical encoding. The revision verification path must use a copy of the existing MVP V1 project, not only hand-authored JSON.

### Error Handling and Logging
Use existing `invalid_data` for unsupported envelope (`"unsupported extension schema; use a compatible Core"`) or malformed/noncanonical data, `workflow_conflict` for a validated but different source pin (`"extension pin conflicts; verify the selected revision and backup"`), `storage_error` for unavailable storage, and `not_found` for missing requested revision. For the existing unsupported SQLite schema error, document: back up and inspect with the matching Core; restore a verified copy if damaged. A valid-sidecar collision with identical bytes is success. Allowlisted DEBUG `extension_read` and INFO `extension_materialized` with revision UUID and schema/status; WARNING `extension_conflict` with code and revision UUID. Never log payload, raw exception or filesystem location.

### Tests
In `tests/test_v2_extensions.py` use Task 2 copies to cover both storyboard/manifest schemas (`tests/test_project_fixture.py` has a historical V1 fixture path), unsupported creative DB layout, missing extension, exact virtual vs persisted round-trip, unsupported future schema, corrupt and oversized bytes, non-regular paths and symlinks, missing and foreign publication, exclusive concurrent writes, interruption before link and fsync failure after link, and identical retry. Include a valid historical manifest with noncanonical whitespace and assert its pin hashes the original bytes. Assert V1 published bytes, IDs and head do not change; compare DB hashes with stores closed. Task 7 owns whole-project restoration under the actual predecessor executable.

### Acceptance Criteria
Reading old data is deterministic and side-effect-free or provides an actionable error. Retries and concurrent writes cannot rewrite V1 or a committed extension file. Rollback/restore preserves the V1 fixture and operator-owned content.

### Verification
`python -m pytest -q tests/test_v2_extensions.py tests/test_v1_compatibility.py tests/test_mvp_restart.py tests/test_boundaries.py`. Expected: read-through, collision and rollback assertions pass with sockets disabled.

## Phase Risks and Mitigations

- Creative publication inspection and workflow effects migration are distinct: use read-only `open_existing` for the former; do not open runtime stores in the extension reader.
- Extension paths are new only under the Core-owned `.nemu/v2` prefix; protect path boundaries and do not ship a destructive rollback command.

## Phase Completion Checklist

- Both task criteria and required commands pass.
- Update progress only in [v2-01-v1-compatibility-foundation](index.md).
