# Phase 1: Installable Core and offline CLI — v1-01-project-foundation-architecture

Plan: [v1-01-project-foundation-architecture](index.md)  
Tasks: 1–3  
Depends on: none.

## Objective

Install Core in a clean Python environment and invoke `nemu` without creating a project, loading a Krita SDK, or contacting a service.

## Current-Code Evidence

| Path | Evidence | Implication |
|---|---|---|
| `LICENSE` | Only tracked file at planning baseline | Preserve it; no packaging metadata or CLI to migrate. |
| `.ai-factory/config.yaml` | `workflow.plan_testing`, `workflow.plan_logging`, `workflow.plan_docs` | Write offline tests, include DEBUG diagnostics, and deliver docs. AI Factory config is not Core runtime config. |
| Repository root | No `pyproject.toml`, `src/`, `tests/`, or `README.md` | Introduce these paths; local editor/agent files are not app inputs. |

## Files to Change

| Path | Action / responsibility |
|---|---|
| `pyproject.toml`, `.gitignore`, `src/nemu_graph/__init__.py`, `tests/conftest.py`, `tests/test_packaging.py` | Create build metadata, package root, ignore policy and offline test bootstrap. |
| `src/nemu_graph/settings.py`, `src/nemu_graph/errors.py`, `src/nemu_graph/logging.py`, `.env.example`, `tests/test_settings.py`, `tests/test_logging.py` | Create typed settings, shared errors and safe JSON diagnostics. |
| `src/nemu_graph/cli.py`, `src/nemu_graph/__main__.py`, `tests/test_cli.py` | Create console and module entry points and subprocess checks. |

## Task 1: Establish package and offline tooling

### Intent

Create the installable project and a test harness that fails on unintended network use.

### Implementation Steps

1. In `pyproject.toml`, use setuptools (`setuptools>=68`) via PEP 517, `src/` discovery for `nemu_graph*`, distribution `nemu-graph`, initial version `0.1.0`, and `requires-python = ">=3.12"`. Use distribution metadata as the only application version source. Register the `nemu` script in Task 3 alongside its target.
2. Declare `pydantic>=2,<3`, `pydantic-settings>=2,<3`, `langgraph>=1,<2`, and `httpx>=0.28,<1` as Core dependencies. Define `dev` extras `pytest>=8,<10`, `pytest-socket>=0.7,<1`, `ruff>=0.11,<1`, and `mypy>=1.15,<2`. Configure pytest `testpaths = ["tests"]` with `--disable-socket`; Ruff lint/format and mypy target Python 3.12, with mypy checking `src/nemu_graph` using strict mode. Use stdlib `sqlite3`. No lock manager, service containers, or provider SDK.
3. In `.gitignore`, add `.venv*/`, Python/tool caches, `*.egg-info/`, `build/`, `dist/`, `.env`, `.env.*` (except `!.env.example`), and root `/workspaces/`. Leave existing editor/agent files alone.
4. Add an autouse fixture in `tests/conftest.py` that clears inherited `NEMU_`, `LANGSMITH_`, and legacy `LANGCHAIN_` keys using `monkeypatch` before application calls; tests explicitly inject needed settings. Use a derived environment with the same exclusions for subprocesses, preserving keys needed for the active virtual environment. The pytest socket guard applies to the test process, not spawned interpreters: use the installed executable for entry-point smoke and in-process `cli.main()` for the offline contract with a configured remote provider.

### Required Interfaces and Contracts

- Import `nemu_graph`; `importlib.metadata.version("nemu-graph")` returns the installed version. Package import performs no configuration, provider construction, DB writes, or logging setup.
- Dependency installation may use an index or cached wheels; tests and CLI smoke checks run without provider credentials, models, or daemons.

### Requirement Evidence

Original Request items 1–2 and Acceptance; AI Factory `workflow.plan_testing`. Verify editable package import and the socket guard under pytest.

### Error Handling and Logging

Build/installation failures surface through pip. Package import and fixture setup emit no application logs; the fixture never prints environment values.

### Tests

`tests/test_packaging.py` verifies import plus metadata and asserts a direct socket creation is rejected by the test guard. Run `python -m pytest -q tests/test_packaging.py`.

### Acceptance Criteria

`v1-01-project-foundation-architecture` Task 1: A fresh Python 3.12 venv installs `.[dev]`; packaging and socket-guard tests pass.

### Verification

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pytest -q tests/test_packaging.py
```

## Task 2: Define typed settings and structured errors

### Intent

Agree on one configuration boundary shared by CLI and later Core entry points, with diagnostics safe for local logs.

### Implementation Steps

1. In `settings.py`, define `Settings(BaseSettings)` with `env_prefix="NEMU_"`, no implicit dotenv file, and explicit `load_settings(env_file: Path | None = None) -> Settings`. Status is derived from validated configuration, never by probing an endpoint. Default process environment overrides an explicitly supplied dotenv file; the file overrides defaults. Reject an explicit missing/unreadable file and unknown keys in the explicit dotenv file (`extra="forbid"`); unrelated process environment variables are ignored by Pydantic Settings.
2. In `.env.example` set disabled defaults and document commented optional values as in the table. Validate provider settings before construction, with `SecretStr` for credentials. Parse URLs with Pydantic and constrain host/scheme as below; blank credentials count as missing.
3. In `errors.py`, define `NemuError` with a stable `code` and sanitized message, and subclasses `ConfigError` (`invalid_config`), `InvalidDataError` (`invalid_data`), `NotFoundError` (`not_found`), `RevisionConflictError` (`revision_conflict`), `StorageError` (`storage_error`), `ProviderUnavailableError` (`provider_unavailable`), and `ProviderResponseError` (`provider_response`). Map configuration validation and explicit dotenv IO failures to `ConfigError`; report only known field names and safe reason codes. Never forward Pydantic input values, exception text, or tracebacks from user-controlled sources.
4. In `logging.py`, add `configure_logging(level: str, stream: TextIO | None = None) -> None` owning the `nemu_graph` logger and writing JSON Lines to stderr by default. Repeated setup replaces its handler and does not duplicate messages; leave other libraries' loggers alone. Emit `ts` (UTC ISO 8601), `level`, `event` and only contextual values from a fixed allowlist: `command`, `error_code`, `backend`, `project_id`, `revision_id`, `operation`, `duration_ms`. Event is a code constant. Never log prompts, responses, URLs, local paths, secrets, raw exceptions or dotenv contents.

### Required Interfaces and Contracts

| Field / environment key | Default | Validation |
|---|---|---|
| `workspace_root` / `NEMU_WORKSPACE_ROOT` | `Path("./workspaces")` | Relative to invocation CWD, not dotenv location; no creation or writability probe. |
| `log_level` / `NEMU_LOG_LEVEL` | `INFO` | Literal `DEBUG`, `INFO`, `WARNING`, `ERROR`. |
| `llm_provider` / `NEMU_LLM_PROVIDER` | `disabled` | `disabled` or `deepseek`. |
| `deepseek_api_key` / `NEMU_DEEPSEEK_API_KEY` | unset | Nonblank secret required only for `deepseek`. |
| `deepseek_base_url` / `NEMU_DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | HTTPS; no URL credentials, query, or fragment; allow a base path. |
| `deepseek_model` / `NEMU_DEEPSEEK_MODEL` | `deepseek-chat` | Nonblank string. |
| `render_backend` / `NEMU_RENDER_BACKEND` | `disabled` | Only `disabled` in this release; `comfyui` is a future option and is rejected. |

Explicit remote provider selection is opt-in; unused but supplied fields still undergo their type validation. Provider calls, if later invoked through the adapter, are not implicit fallbacks. `DEBUG` enables extra safe events; normal runtime default is `INFO`.

### Requirement Evidence

Original Request items 2, 5 and Acceptance. The settings matrix in the [plan](index.md#requirements-reconciliation) defines defaults, enabled provider validation, and deferred renderer selection.

### Error Handling and Logging

Settings load with no side effects beyond reading an explicit file and environment. It raises safe errors for the caller to report once; no fallback after an invalid configured value. Test redaction for malformed URL and unknown dotenv keys containing secrets, including at DEBUG.

### Tests

`tests/test_settings.py`: defaults, explicit example file, override precedence, valid DeepSeek token, missing/whitespace token, malformed/unsafe URL, missing/unreadable dotenv (inject permission error), unknown dotenv key, and deferred renderer rejection. `tests/test_logging.py`: JSON encoding, severity filtering, repeated setup, only allowed fields, and secret/raw exception omission. Use `tmp_path`, `StringIO` and isolated environment.

### Acceptance Criteria

`v1-01-project-foundation-architecture` Task 2: Default and explicit example settings validate without a project or credentials; invalid configurations fail with redacted diagnostics.

### Verification

`python -m pytest -q tests/test_settings.py tests/test_logging.py` — all configuration and logging cases pass under the socket guard.

## Task 3: Expose the nemu entry point

### Intent

Provide an installed and offline user entry point, including a check of configuration shape and precedence.

### Implementation Steps

1. Implement `cli.main(argv: Sequence[str] | None = None) -> int` with `argparse`, `prog="nemu"`. Add `-h/--help`, `--version`, and the `config-check` subcommand with optional `--env-file PATH`. No arguments prints top-level help and succeeds. Help and version never load settings.
2. Use `nemu_graph.cli:main` in `[project.scripts]`; in `__main__.py` use the same `main()` via `SystemExit`. Version comes from distribution metadata and prints `nemu 0.1.0` at the initial version.
3. On `config-check`, load settings once, set up stderr logging after validation, and print a single stdout line `configuration valid`. On `ConfigError`, set up at default INFO, write one safe structured error to stderr, print nothing to stdout, and return 2. Leave argument usage errors to argparse (exit 2).

### Required Interfaces and Contracts

`nemu --help`, `nemu --version`, `nemu config-check [--env-file PATH]`, and `python -m nemu_graph ...`; success exit 0, usage/configuration failures exit 2. `config-check` does not instantiate an adapter, inspect credentials remotely, bind a port, or touch project/SQLite state.

### Requirement Evidence

Original Request item 3 and Acceptance; exercise the checked-in `.env.example` via the installed command.

### Error Handling and Logging

Emit `config_validated` at DEBUG and `config_invalid` at ERROR, with `command="config-check"` and the error code when applicable. Usage output uses argparse; help and version produce no structured logs.

### Tests

`tests/test_cli.py`: smoke-test installed `nemu` for help, no args, version, config-check with repository `.env.example`, invalid config, and unknown flag; bound subprocesses with a timeout. Resolve the script in the active interpreter's scripts directory, and run the module entry point with `sys.executable`. Separately, call `main(["config-check"])` in-process with the socket guard active, using DeepSeek settings with a synthetic token and an HTTPS `.invalid` host. Monkeypatch `integrations.providers.build_llm_provider` to fail if called before importing the CLI for this case; assert validation succeeds without building a provider. Run both paths from `tmp_path`, confirm no project or DB is created, and check stdout, stderr, exit status and redaction. Reinstall the editable project after adding the console script.

### Acceptance Criteria

`v1-01-project-foundation-architecture` Task 3: Both entry points operate in a fresh environment and configuration validation never reaches a provider.

### Verification

```sh
python -m pip install -e '.[dev]'
nemu --help
nemu --version
nemu config-check --env-file .env.example
python -m nemu_graph --help
python -m pytest -q
```

## Phase Risks and Mitigations

- Editable installs can hide wheel packaging mistakes; Phase 3 verifies a wheel in a fresh venv from outside the checkout.
- A local `.env` or shell key could make smoke checks non-reproducible; use explicit file selection, isolated test environments, and no auto-discovery.

## Phase Completion Checklist

- Tasks 1–3 for `v1-01-project-foundation-architecture` meet their acceptance criteria.
- Run the phase commands and update only the verified tasks in [the plan ledger](index.md#tasks).
