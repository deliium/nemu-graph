# Phase 3: Orchestration, provider boundaries, and editor handoff — v1-01-project-foundation-architecture

Plan: [v1-01-project-foundation-architecture](index.md)  
Tasks: 7–9  
Direct prerequisites outside this phase: Tasks 2 and 3 in [Phase 1 — v1-01-project-foundation-architecture](phase-01-installable-core.md); Tasks 5 and 6 in [Phase 2 — v1-01-project-foundation-architecture](phase-02-workspace-revisions.md). See the [task ledger](index.md#tasks) for dependencies per task.

## Objective

Prove Core can orchestrate local project work and substitute a generation adapter. Document the future editor/process and composition contracts, then verify installed Core and its import boundaries.

## Current-Code Evidence

| Path | Symbols / evidence | Why it matters |
|---|---|---|
| `src/nemu_graph/services/ports.py`, `domain/storyboard.py`, `repositories/sqlite.py` | Phase 2 introduces `ProjectStore`, `Storyboard`, `SQLiteProjectStore.open` | Graph uses the port and can be tested against a real local revision without provider work. |
| `src/nemu_graph/settings.py`, `cli.py` | Phase 1 introduces `Settings`, local-only `config-check` | Provider creation is opt-in; no CLI provider or HTTP commands are added here. |
| Repository root and `.ai-factory/config.yaml` | No docs, plugin, renderer or server at baseline; detailed docs configured at `docs/` | Add ADR and contract at that path; there is no existing plugin or API to migrate. |

## Files to Change

| Path | Action / responsibility |
|---|---|
| `src/nemu_graph/services/ports.py`, `src/nemu_graph/generation/__init__.py`, `src/nemu_graph/generation/models.py`, `src/nemu_graph/integrations/__init__.py`, `src/nemu_graph/integrations/deepseek.py`, `src/nemu_graph/integrations/providers.py`, `tests/test_providers.py` | Extend the ports and add provider-neutral types, DeepSeek HTTP adapter, explicit factory and offline tests. |
| `src/nemu_graph/services/projects.py`, `src/nemu_graph/workflows/__init__.py`, `src/nemu_graph/workflows/project_status.py`, `tests/test_project_workflow.py` | Add provider-free Core graph and service for a read-only project status flow. |
| `src/nemu_graph/layout/__init__.py`, `src/nemu_graph/composition/__init__.py`, `src/nemu_graph/export/__init__.py`, `src/nemu_graph/transport/__init__.py`, `tests/test_boundaries.py`, `README.md`, `docs/architecture.md`, `docs/adr/0001-standalone-core.md`, `docs/krita-contract.md` | Add reserved package boundaries, dependency checks, setup docs, architecture decision and future API contract. |

## Task 7: Define replaceable providers

### Intent

Demonstrate provider substitution via explicit injection while keeping optional image generation out of the default installation path.

### Implementation Steps

1. In `generation/models.py`, define frozen dataclasses `LLMRequest(prompt: str)`, `LLMResult(text: str)`, `RenderRequest(prompt: str, width: int, height: int, seed: int)`, and `RenderResult(png: bytes)`. Require nonblank prompts and positive dimensions at construction; renderer output is single-image PNG bytes and must be validated by its adapter when implemented. No provider-specific options enter storyboard JSON.
2. Extend `services/ports.py` with structural protocols `LLMProvider.generate(request: LLMRequest) -> LLMResult` and `RenderBackend.render(request: RenderRequest) -> RenderResult`. Sync blocking interfaces run only in Core; no plugin thread invokes providers directly.
3. Implement `DeepSeekProvider` in `integrations/deepseek.py`; constructor accepts an injected `httpx.Client`, API base URL, model and `SecretStr` key. POST to `base_url.rstrip("/") + "/chat/completions"` with one `user` message, `model`, bearer header from the key, and `stream: false`. Pass `auth=None` and `follow_redirects=False` per request so client auth and redirect defaults cannot override these choices. Use a 30-second HTTPX phase timeout, not an overall deadline. Call the client once with no adapter retry or provider fallback. Check 2xx and require nonblank string `choices[0].message.content`; ignore supplementary fields. No adapter-level prompt retention.
4. In `integrations/providers.py`, add `build_llm_provider(settings: Settings, client: httpx.Client) -> LLMProvider | None`. Return `None` for disabled; for configured DeepSeek use the validated values and injected client, owned and closed by the caller. Document the caller contract: use a dedicated `httpx.Client(trust_env=False)` with default TLS verification, no cookies, request-mutating hooks, or retrying transport; tests use `MockTransport`. Creating the object performs no request. No ComfyUI client, dependency, capability probe, or downloaded model in this milestone. A future `integrations/comfyui.py` can implement `RenderBackend` without changing domain, storage, or editor payloads.

### Required Interfaces and Contracts

`services.ports` imports `domain`, `generation.models`, and stdlib only. Provider-agnostic request/result models depend on stdlib only. Integration adapters depend inward and may import HTTPX and settings. No real application command or graph node invokes `generate` in this milestone.

### Requirement Evidence

Original Request Architecture line and items 5, 7. Verify disabled and explicitly configured modes and prove one caller can accept an alternate `LLMProvider`; verify deferred renderer through Phase 1.

### Error Handling and Logging

Translate `httpx.RequestError` and 429/5xx to `ProviderUnavailableError`, other non-2xx or malformed successful replies to `ProviderResponseError`. At DEBUG emit `provider_request` and `provider_response` (backend, operation, duration as available); emit `provider_failed` at WARNING with safe error code. Never log URLs, HTTP bodies/headers, model text, or raw exception messages.

### Tests

`tests/test_providers.py` uses a fake implementing `LLMProvider` and `httpx.MockTransport` (no socket). Cover disabled factory, configured factory with zero requests before generation, exact method/path/body/auth with a fake key, success, malformed or blank result, redirect refusal, 401, 429, 500, transport timeout, single attempt and safe logs. Supply `BasicAuth` and `follow_redirects=True` at the client level in override tests and assert the outgoing request still has only the expected bearer header and a redirect response results in no second call. Include a fake `RenderBackend` exercising the port's typed request/result with fixture bytes and no ComfyUI process.

### Acceptance Criteria

`v1-01-project-foundation-architecture` Task 7: DeepSeek and a fake can satisfy the same port; renderer integration is optional and default startup is offline.

### Verification

`python -m pytest -q tests/test_providers.py tests/test_settings.py` — all tests pass under disabled sockets.

## Task 8: Prove the standalone LangGraph boundary

### Intent

Give later workflows an explicit Core-owned entry point and demonstrate LangGraph without a provider, server, or GUI.

### Implementation Steps

1. In `services/projects.py`, add `ProjectStatus` (frozen dataclass: `project_id: UUID`, `head_revision_id: UUID | None`, `page_count: int`) and `inspect_project(store: ProjectStore) -> ProjectStatus`. Read descriptor and capture head once. For an empty project return count 0; otherwise load the captured immutable snapshot and return `len(storyboard.pages)`, even if head advances in the meantime.
2. In `workflows/project_status.py`, implement `run_project_status(store: ProjectStore) -> ProjectStatus`. Use a `StateGraph` with a `TypedDict` state containing optional `status: ProjectStatus`, one node closing over the injected store that updates `status` via `inspect_project`, and `START → inspect → END`. Compile without checkpointer; invoke with empty state and return the `status` value. `store` stays outside graph state and no SDK, connection or raw asset bytes appear in outputs.
3. Exercise the entry point with a fake store and with `SQLiteProjectStore` using the checked-in example pair from Phase 2. Keep CLI unchanged; this Python callable is the executable workflow integration proof. Future callers construct concrete stores/providers at the entry boundary, invoke the graph, and use revision transactions explicitly for writes.

### Required Interfaces and Contracts

Workflow depends on typed service/port interfaces and LangGraph; only service decides which project data to read. It is synchronous, process-local, read-only, and has no autonomous loop, background service, or persistent graph checkpoint. SQLite snapshot publication remains independent of LangGraph state.

### Requirement Evidence

Original Request Architecture line and items 1, 5, 7. Verify initialized empty and published project combinations plus error propagation in both graph and service.

### Error Handling and Logging

Propagate `NemuError` from the injected store; no retries or shadow graph history. On success emit DEBUG `project_inspected` with operation, project ID and optional head ID; failures are logged once at the caller boundary.

### Tests

`tests/test_project_workflow.py`: fake store confirms no `load_revision` for empty project, fails on storage error, and verifies the captured ID is used exactly once even if the fake head changes; real SQLite example confirms count, IDs and unchanged head through the graph. Run with sockets disabled by pytest.

### Acceptance Criteria

`v1-01-project-foundation-architecture` Task 8: An actual LangGraph invocation yields typed project status without network or writes and depends only on the project store interface.

### Verification

`python -m pytest -q tests/test_project_workflow.py tests/test_revisions.py` — typed graph, real fixture, and storage behavior pass.

## Task 9: Record architecture and future editor compatibility

### Intent

Ship a precise architecture and version boundary that later editor and composition work can use independently of Core release cadence.

### Implementation Steps

1. Add docstring-only packages `layout`, `composition`, `export`, `transport`, with their respective responsibilities: layout computes geometry from structured inputs; composition assembles deterministic SVG/OpenRaster; export flattens or converts a composed asset; transport translates a local API request into a Core use case. In `docs/architecture.md`, record the import table in the [plan](index.md#architecture-and-decisions), the workspace tree, JSON and SQLite ownership, file-level publication and retry order, supported local filesystem assumptions and backup procedure.
2. In the architecture docs, define downstream deterministic composition invariants: layout uses integer pixel coordinates, positive page dimensions, and explicit back-to-front layer order; identical persisted layout/asset inputs under the same composer version yield byte-identical SVG/ORA (stable element/entry order and IDs, normalized ZIP timestamps/metadata and fixed compression settings); only persisted image inputs, no random state, wall clock or provider calls. SVG carries no scripts or external references; ORA is a separate generated layered asset. Krita imports generated layers into separately saved `.kra`; rerender/export creates a new artifact ID and does not mutate working files. Document a future golden-bytes test for both formats; do not add renderer/composer implementations in `v1-01`.
3. In `docs/adr/0001-standalone-core.md`, record status Accepted, context, standalone Core decision vs embedding orchestration in Krita, project-wide revision ancestry/optimistic concurrency consequences, no implicit recovery after DB loss, and provider substitution vs a direct SDK dependency. Explain explicit local-provider opt-in and possible transmission of prompts to DeepSeek only on explicit invocation; no project-wide upload, credentials in env or explicit local file only, no secret/asset logging, no listener now. Document cost of two runtimes and eventual localhost auth.
4. In `docs/krita-contract.md`, specify future-only API v1 (JSON over HTTP, loopback `127.0.0.1`, no server or plugin in this milestone). First client target is Krita 5.2+ Python scripting on a locally verified build; no tested Krita version claim now. Use only host-side Python and HTTP/JSON, no Core import, Core wheel or matching Python version requirement. Future acceptance must record exact tested Krita/host-Python combinations. API, storyboard schema, SQLite schema and package version are independent.
5. In the same contract, define future authenticated `GET /v1/capabilities` returning `{"api_version":1,"core_version":"<version>","storyboard_schema_versions":[1],"artifact_kinds":["layered"],"layered_media_types":["image/openraster","image/svg+xml"]}`; the client checks major compatibility before project calls and tolerates additive response fields. Define `GET /v1/projects/{project_id}/revisions/{revision_id}/layered-artifacts` returning `{"artifacts":[{"artifact_id":"<uuid>","media_type":"image/openraster","sha256":"<digest>"}]}` in manifest order (empty list allowed). `GET /v1/projects/{project_id}/revisions/{revision_id}/layered-artifacts/{artifact_id}` streams immutable bytes with advertised media type and `Content-Length`; only IDs in that revision's manifest can be fetched. The client verifies the digest before an explicit artist import; no absolute workspace paths or file-write parameters are exposed. HTTP errors use `{"error":{"code":"<stable_code>"}}`: malformed IDs 400 `invalid_data`, missing/invalid token 401 `unauthorized`, missing or inaccessible IDs 404 `not_found`, internal storage error 500 `storage_error`. Refuse incompatible API major in the client before import.
6. Document future localhost controls: bind only `127.0.0.1`, require an out-of-band session bearer token on all routes, exact loopback Host allowlist for the bound port, reject requests with an `Origin` header, no unauthenticated health route, no wildcard bind and no automatic network discovery. Explicitly opened projects only. For the first client, the artist explicitly selects a published revision in the Core-side flow and supplies the loopback port, token, project ID, and revision ID to the Krita client out of band. The handshake checks capabilities, lists that revision's artifacts, and fetches only the artifact the artist selects; no project discovery, latest-head route, or import on failed negotiation. A future client has no write route; writes to its own working `.kra` stay in Krita. Explain operational assumptions and limitations in the ADR.
7. Write `README.md` with installation, CLI examples, default offline mode, `.env.example`, test commands and docs links. Add boundary regression tests scanning `src/nemu_graph` imports with `ast` against the index table, including absolute/relative package imports and forbidden `krita`, `PyQt*` or `PySide*` imports anywhere in Core. Ensure the domain/storage/workflow layers cannot import concrete provider adapters.

### Required Interfaces and Contracts

Core requires Python `>=3.12`; verify on 3.12 and 3.13, declare newer interpreters eligible by metadata without claiming tested support. Verify stdlib SQLite version >= 3.35 in tested environments, using only basic transactions, constraints and PRAGMAs (no extensions). Future v1 API clients ignore additive fields and require major 1; breaking contracts require `/v2`. No user-facing server commands, UI, real renderer, PDF/PNG exporter, plugin SDK, or Docker setup is part of the foundation.

### Requirement Evidence

Original Request items 1, 4, 6–8 and Acceptance; `.ai-factory/config.yaml` `paths.docs` / `workflow.plan_docs`. Installed wheel proves entry point and runtime deps; the ADR and contract explain the unsupported/mismatched plugin case without conflating it with a tested plugin.

### Error Handling and Logging

No runtime logging from reserved packages or boundary checks. Document stable Core error mapping, and safe future localhost logging limited to route template, status, elapsed time, and non-secret IDs. Avoid token, request query, paths and payload contents.

### Tests

`tests/test_boundaries.py` checks package topology, dependency direction and Core's absence of Krita/Qt imports. Run all tests and Ruff/mypy on the dev install; perform wheel smoke separately outside the repository on 3.12 and suite on 3.13. Review README links, documented environment keys, ADR decisions and future-only route semantics against Tasks 2 and 4–8.

### Acceptance Criteria

`v1-01-project-foundation-architecture` Task 9: The installed wheel provides the CLI; offline tests, lint, format and types pass; ADR, ownership rules and future API are explicit and enforceable at Core's import boundary.

### Verification

From the repository root on `main`, using the Python 3.12 development environment:

```sh
(
  set -eu
  python -m pytest -q
  python -m ruff check .
  python -m ruff format --check .
  python -m mypy src/nemu_graph
  python -c 'import sqlite3; assert sqlite3.sqlite_version_info >= (3, 35)'
  python3.13 -m venv .venv313
  .venv313/bin/python -m pip install -e '.[dev]'
  .venv313/bin/python -m pytest -q
  .venv313/bin/python -c 'import sqlite3; assert sqlite3.sqlite_version_info >= (3, 35)'
)
```

Wheel smoke from a clean environment on 3.12 (use the system temp directory outside the checkout; package/dependency installation may use a local cache or index):

```sh
(
  set -eu
  repo="$PWD"
  smoke="$(mktemp -d)"
  python -m pip wheel --no-deps --wheel-dir "$smoke" .
  python3.12 -m venv "$smoke/venv"
  "$smoke/venv/bin/python" -m pip install "$smoke"/nemu_graph-*.whl
  (
    cd "$smoke"
    "$smoke/venv/bin/nemu" --help
    "$smoke/venv/bin/nemu" --version
    "$smoke/venv/bin/nemu" config-check --env-file "$repo/.env.example"
  )
  test "$(git branch --show-current)" = main
  git diff --check
  git diff --cached --check
)
```

Expect version `nemu 0.1.0` and `configuration valid`. Branch, test, type, format, lint and whitespace checks must exit successfully. Use a shell with no inherited `NEMU_` overrides for the wheel smoke.

## Phase Risks and Mitigations

- Integrations could drag SDKs or HTTP execution into package import; keep factories explicit, check imports and use offline transport in tests.
- A future client could confuse generated layers with editable files; the contract streams immutable artifacts by ID and keeps `.kra` paths out of the API.
- Future version drift is independent at each boundary; support no schema migration yet, enforce capabilities major before use, and record the verified runtime matrix when actual plugin work ships.

## Phase Completion Checklist

- Tasks 7–9 for `v1-01-project-foundation-architecture` meet their acceptance criteria.
- Complete the configured docs checkpoint, run the verification commands, and update only the verified tasks in [the plan ledger](index.md#tasks).
