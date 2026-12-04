# NemuGraph

NemuGraph is a local-first, single-process Python Core for AI-assisted manga
nemu (storyboard) production. It owns creative structure, versioned project
persistence, and durable workflow orchestration for the Krita plugin.

## Stack

- Python 3.12+
- Pydantic v2 schemas and pydantic-settings
- Standard-library `sqlite3` and filesystem storage
- LangGraph `StateGraph` for durable chapter workflows
- `httpx` for replaceable provider adapters
- stdlib `http.server` for the authenticated loopback editor API
- A separate host-side Krita PyQt5/PyQt6 plugin under `plugins/krita/`
- `pytest` (offline, sockets disabled), `ruff`, and strict `mypy`
- Optional `page-export` extra: Pillow and fontTools

## Architecture

Explicit Architecture with inward dependencies enforced by
`tests/test_boundaries.py`:

- `domain` — pure creative/revision schemas, values, and codecs
- `services` — ports and transport-neutral use cases
- `repositories` — filesystem and SQLite adapters, revision publication
- `workflows` — LangGraph graphs and checkpoint state
- `integrations` — replaceable provider and renderer adapters
- `layout` — pure structural input projection and validation
- `composition` — deterministic structural SVG and bounded page rasters
- `export` — deterministic OpenRaster, PNG, and PDF encoders
- `transport` — the only composition root; wires concrete implementations
- `cli.py` — thin installed `nemu` entry point
- `plugins/krita/` — host-only plugin; never imported by Core

## Storage and ownership

- Creative state lives in versioned project revisions under `.nemu/state.sqlite3`.
- Workflow effects and checkpoints are durable and idempotent.
- Render drafts live in a render-only journal with immutable published media.
- Page export is a derived, content-addressed artifact; it never mutates
  creative revisions, `editor-map.json`, or artist `.kra` files.
- The Krita plugin owns explicit editor import/save and working tags; Core only
  stages metadata receipts and never reads `.kra` bytes.
- The loopback API is authenticated, loopback-only, and read-only unless the
  operator explicitly enables the negotiated command extension.

## Conventions

- Keep `domain` free of IO, frameworks, LangGraph, SQLite, and provider SDKs.
- Declare cross-boundary contracts as protocols in `services/`.
- Keep filesystem and SQLite access inside `repositories/` and validate paths
  with `repositories.workspace.owned_path`.
- Raise `NemuError` subclasses with stable codes and fixed messages.
- Run tests offline against checked-in fixtures; no live services are required.
- Stay on the configured base branch; do not create feature branches or push
  implicitly.
