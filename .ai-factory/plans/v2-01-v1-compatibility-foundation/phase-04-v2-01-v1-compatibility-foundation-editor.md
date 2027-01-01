# Phase 4: v2-01-v1-compatibility-foundation — Editor negotiation and release gates

Plan: [v2-01-v1-compatibility-foundation](index.md)  
Tasks: 6–7  
Depends on: Phase 2 / Task 3 for Task 6; Task 7 requires Tasks 4, 5 and 6.

## Objective

Negotiate an explicit optional compatibility extension in the existing editor handshake, then verify upgrade and rollback with the real V1 journey.

## Current-Code Evidence

| Path | Symbols / sections | Why it matters |
|---|---|---|
| `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/cli.py` | `serve_local_api`, `_serve` | Existing composition root; no public CLI change |
| `src/nemu_graph/transport/local_api.py`, `local_api_reads.py`, `local_api_models.py` (same package) | `LocalApiApp._capabilities`, `openapi_document`, `LocalApiReads.capabilities`, `CapabilitiesV1` | Version major 1 and an open map of integer extension versions |
| `plugins/krita/nemugraph/controller.py`, `plugins/krita/nemugraph/docker.py` | `NemuController.connect`, `_on_capabilities`, `can_mutate`, `NemuGraphDocker._render_state` | Async epoch guard, negotiation failure, control admission |
| `docs/openapi/krita-local-v1.json`, `tests/test_local_api_contract.py`, `tests/test_krita_plugin_contract.py` | generated spec and offline protocol suite | Versioned runtime/contract evidence |
| `tests/test_krita_api_end_to_end.py`, `docs/krita-smoke.md` | `test_export_import_sync_and_package`; recorded build | Fake host and historical host evidence are separate |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/transport/local_api.py`, `src/nemu_graph/transport/local_api_reads.py` | modify | Freeze startup flag and emit optional extension without adding a route |
| `docs/openapi/krita-local-v1.json` | regenerate only if `openapi_document` changes | Maintain byte-for-byte generated spec parity |
| `plugins/krita/nemugraph/client.py`, `plugins/krita/nemugraph/controller.py`, `plugins/krita/nemugraph/docker.py` | modify | Preserve handshake HTTP status through Qt, invalidate stale connection admission, and show fixed remediation |
| `tests/test_local_api_contract.py`, `tests/test_krita_plugin_contract.py`, `tests/test_krita_api_end_to_end.py` | modify | Include on/off/read-only/commands and asynchronous version negotiation cases |
| `tests/test_v1_compatibility.py` | modify | Full flags-off parity after migration, restoration and release gate cases |
| `docs/krita-contract.md`, `docs/krita-install.md`, `docs/v2-compatibility.md`, `docs/v1-mvp.md`, `README.md` | modify | Explain compatibility table, unchanged V1 contract, rollout/restore and evidence |

## Task 6: Negotiate the editor compatibility extension

### Intent
Allow the V2 foundation to identify a recognized opt-in protocol while preserving V1 wire behavior by default and rejecting incompatible startup cleanly.

### Implementation Steps
1. In `serve_local_api`, read Task 3's `load_v2_feature_settings()` once, before binding or printing the token. Thread keyword-only `v2_krita_sync: bool = False` through `LocalApiApp.__init__` and `LocalApiReads.capabilities(*, commands: bool, v2_krita_sync: bool = False)`. Store on the app; `_capabilities` passes it to the reads facade. True adds exactly `extensions["v2_krita_sync_negotiation"] = 1`. This key identifies the negotiation contract only; never advertise sync as executable. No route, enum, core version, health response, `editor_commands` or established capability change. Do not change OpenAPI schema semantics for keys already covered by the extension map; verify generated parity.
2. In host-only `NemuController`, add `ControllerState.v2_krita_sync_negotiated: bool = False` (use Python 3.9-compatible syntax consistent with plugin). Before each handshake clear capability/negotiation state; honor epoch guards. In `_on_capabilities`, require an integer (not bool) major exactly 1 and `editor_reads` exactly integer 1 before project fetch. Set the new boolean only on an exact integer `v2_krita_sync_negotiation == 1`; missing, malformed and unknown optional extension versions leave the V1 session connected. Require exact integer 1 for `editor_commands` before writes. Revalidate on reconnect, clear negotiated boolean on disconnect/teardown, do not reissue stale writes.
3. In `ApiClient._request` add opt-in `capability_handshake: bool = False`, passed only by `capabilities()`. For that call, a positive HTTP 404 maps to `ClientError("incompatible_api", ...)` whether `QtTransport.on_finished` sets `ok=True` or `False`; use the numeric status, not the peer-supplied `error.code`. A complete 401/403 stays an auth rejection, and status 0, timeout, truncation or size errors stay transport errors. Do not reclassify other requests. `NemuController._on_capabilities` sets `unsupported` for that error; no other API major is probed.
4. In `_render_state` show `"Incompatible Core API; connect to a Core that serves local API v1"` for `incompatible_api` and retain unsupported state. In `_update_actions` derive session readiness from the current controller's `status == "connected"`; inhibit Core-dependent actions while negotiating or unsupported, even when old selections remain. At those action handlers, recheck session readiness and workspace project binding before requesting artifacts or admitting save/sync; require `can_mutate()` for API commands. Invalidate reuse of a workspace binding when the connection changes until the newly negotiated project UUID matches it; preserve local documents and do not auto-save them. Keep V1 selection restoration after successful reconnect and do not disable standalone artist work in Krita.

### Required Interfaces and Contracts
`GET /v1/capabilities` remains authenticated and exact by default. Old Core ↔ new plugin and new flag-off Core ↔ old plugin rely on the V1-only contract. New flag-on Core ↔ old plugin ignores the additive key. New flag-on Core ↔ new plugin records the extension intersection; all writes remain V1 and conditioned on V1 commands with actor. Unknown mandatory version blocks connection before reads/mutation. No `/v2` route, no change to V1 authorization or wire shapes beyond the opted-in key.

### Requirement Evidence
Original Request 4 and 7; `CapabilitiesV1.extensions`, `NemuController._on_capabilities`, `docs/v1-mvp.md` Serve, health, and recovery. Table in index gives full supported combinations.

### Error Handling and Logging
Keep `incompatible_api` and `editor_reads_unavailable`, map only capabilities-route 404 into the incompatibility path, preserve unauthorized/network distinction and avoid data disclosure. Invalid setting returns `invalid_config` before creating a listener. Use existing allowlisted API startup telemetry and fixed UI codes; no credentials, request data, raw exceptions or workspace paths.

### Tests
In `test_local_api_contract.py`, assert exact default payload/route set, opted-in one-key diff with both commands modes, auth, unchanged health and generated OpenAPI parity. In `test_krita_plugin_contract.py`, cover V1-only, negotiated, unknown optional, unsupported major/missing route, booleans, stale replies and reconnect downgrade with delayed callbacks. Include Qt-style `(ok=False, status=404, error_code="network_error")`, genuine status-0 failure, and an authenticated 401 response. Retain stale page selection and workspace binding in the failure case; assert no project/artifact/command requests or local save, and test successful reconnect to both matching and different projects. In `test_krita_api_end_to_end.py`, use socket-free dispatcher + fake plugin/host for opt-in connection with unchanged V1 bytes and metadata-only sync. No Core import in plugin.

### Acceptance Criteria
Cross-version V1 clients still interoperate; incompatible major startup fails with a specific message before project data or edits. The extension enables zero new writes.

### Verification
`python -m pytest -q tests/test_local_api_contract.py tests/test_krita_plugin_contract.py tests/test_krita_api_end_to_end.py tests/test_boundaries.py`; `python plugins/krita/package_plugin.py --output "<temporary-directory>/nemugraph.zip"` (substitute an existing scratch directory). Expected: tests pass and the ZIP includes `client.py`, `controller.py`, `docker.py`, and all imported host modules. Use the supported-host package/connect smoke in Task 7 to verify the UI.

## Task 7: Gate rollback and release documentation

### Intent
Prove a real V1 project survives installation, opt-in extension materialization and rollback, and make unsupported cases actionable.

### Implementation Steps
1. In `tests/test_v1_compatibility.py`, start two copies of the pinned MVP fixture, populate both via the public V1 journey, and compare flag-off outputs against the Task 2 oracle: storyboard, assets, approval proofs and mapping digests, fixed CLI behavior, SVG, ORA, layer/text metadata, PNG, PDF and export IDs. Include the historical fixture from `tests/test_project_fixture.py`; avoid requiring legacy workspaces without compatible published layout to magically export.
2. With fake ports, copy a quiesced V1 project and its complete journal/store set. Materialize the V2 pin on one copy and inject pre-publication failure on another; verify both from the V2 installation with flags disabled. Then restore the original backup to a distinct path and use Task 2's isolated V1 runner to open it and perform CLI reads, status and deterministic export against the oracle. Also read the successfully materialized copy with the predecessor to prove it ignores the additive sidecar. Verify creative and accepted heads, stable manifest/byte digests and sentinel `.kra`/overlay. Assert no unrelated effect/remote retries; cover operator guidance for restored jobs with incomplete evidence. Add an adapter wire test only for a request/response shape missed by existing suites.
3. Through the `/aif-docs` checkpoint, finalize `docs/v2-compatibility.md`, link it from README and V1 operator docs and update the editor pages: document the compatibility matrix, flags, recovery procedure and version negotiation, scope boundaries, observed measurement method, predecessor SHA and real-host status. Do not silently bless the documented V1 OpenAPI binary-schema drift; point to the predecessor blocker and pin the accepted V1 wire/contract after owner correction. Compare performance with the same fixture and report environment/digests/attempt counts, tokens, missing pricing and V1-to-V2 differences; live-provider fields stay `not measured` without live runs. Release decisions are based on parity and safe failure, not timing thresholds.

### Required Interfaces and Contracts
No new production interface in this task. Acceptance covers matching environments for exact artifact bytes and preserves approved values and artist-owned bytes on all fixtures.

### Requirement Evidence
Original Request acceptance, 1–8 and exclusions; `docs/v1-mvp.md` security, ownership and metrics; `docs/krita-smoke.md` recorded host limitations. Required tests exercise real fixtures and the normal Core/adapter entry points.

### Error Handling and Logging
Verification mismatches report scenario, stable code, IDs and expected/actual hashes. Record prior revision and measurement scope without raw payloads or environmental secrets. No new product logging.

### Tests
Run `tests/test_v1_compatibility.py`, `tests/test_v2_extensions.py`, `tests/test_v1_checkpoint_compatibility.py` and the full suite; require fresh isolated loopback and flags-off replay/export evidence. Perform a target-host package/start/connect smoke for supported interactive workflows before claiming host acceptance; if unavailable, record the unverified rows and release scope explicitly.

### Acceptance Criteria
No V1 command, published byte, ID or artist byte changes in the disabled case; V2 compatibility and failed migration restore are demonstrated offline; docs identify recovery steps and separate mock and actual live observations.

### Verification
`python -m pytest -q`; `python -m ruff check .`; `python -m ruff format --check .`; `python -m mypy src/nemu_graph`; `NEMU_MVP_LOOPBACK=1 python -m pytest -o addopts= --allow-hosts=127.0.0.1 -q tests/test_mvp_loopback.py`; `NEMU_MVP_BASELINE=1 python -m pytest -q -s tests/test_mvp_baseline.py`; pinned V1-source run from Task 5. Expected: required gates pass and evidence documents only observed results.

## Phase Risks and Mitigations

- Inline fake replies conceal handshake races: explicitly delay and reorder responses in protocol tests.
- A healthy API does not prove native Krita save/reopen: keep GUI evidence separate and validate the packaged Docker on the accepted host before claiming support.

## Phase Completion Checklist

- Both task criteria and required commands pass; docs checkpoint is complete.
- Update progress only in [v2-01-v1-compatibility-foundation](index.md).
