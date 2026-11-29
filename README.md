# NemuGraph

NemuGraph is a local-first, AI-assisted manga nemu (storyboard) harness. The
Core is a standalone Python process that owns creative structure, revisions,
generation boundaries, and future composition. Krita remains the editor; the
Core does not embed a canvas or GUI.

This repository currently contains the foundation milestone: an installable
offline Core, typed configuration, JSON/SQLite local storage, a read-only
LangGraph status workflow, and a replaceable DeepSeek adapter. There is no
renderer, localhost server, Krita plugin, export pipeline, or custom UI yet.

## Requirements

- Python 3.12 or newer (3.12 and 3.13 are tested)
- A local filesystem with hard-link support for exclusive publication
- SQLite 3.35 or newer (from the standard library)

## Install

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
```

## CLI

```sh
nemu --help
nemu --version
nemu config-check --env-file .env.example
python -m nemu_graph --help
```

`config-check` validates configuration shape and precedence only. It does not
create a project, touch SQLite, bind a port, or contact a provider.

Exit codes: `0` success, `2` usage or configuration failure.

## Offline by default

No provider, renderer, project, or database is used unless code explicitly
selects one. Defaults are:

| Environment key | Default | Notes |
|---|---|---|
| `NEMU_WORKSPACE_ROOT` | `./workspaces` | Relative to the invocation directory; never created by the CLI. |
| `NEMU_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, or `ERROR`. |
| `NEMU_LLM_PROVIDER` | `disabled` | `disabled` or `deepseek`. |
| `NEMU_DEEPSEEK_API_KEY` | unset | Required only when DeepSeek is selected. |
| `NEMU_DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | HTTPS, no credentials, query, or fragment. |
| `NEMU_DEEPSEEK_MODEL` | `deepseek-chat` | Nonblank. |
| `NEMU_RENDER_BACKEND` | `disabled` | `comfyui` is reserved and rejected in this milestone. |

Process environment values override an explicit `--env-file`. Unknown keys in
an explicit dotenv file are rejected. The checked-in example is
[.env.example](.env.example).

Logs are JSON Lines on stderr with a fixed allowlist of contextual fields. They
never include prompts, responses, URLs, paths, credentials, document text, or
raw exceptions.

## Example project data

Storage uses an explicitly selected project root:

```
project/
  project.json                     # workspace identity/display title
  scripts/                         # artist-authored input
  knowledge/                       # artist-authored references
  visual-bible/                    # notes
  visual-bible/concepts/           # concept assets
  storyboard/revisions/<id>/       # Core-owned immutable snapshots + sidecars
  renders/                         # generated render files
  pages/layered/                   # generated layered SVG/OpenRaster assets
  pages/exported/                  # generated exports
  krita/                           # artist-owned .kra working files (never written)
  .nemu/state.sqlite3              # publication and head state
```

Creative structure lives in `storyboard/revisions/<revision_id>/storyboard.json`.
Sidecar `manifest.json` files own revision identity, parent linkage, checksums,
and generated asset references. SQLite owns publication and head state. Artist
`.kra` files are never written, replaced, deleted, or synchronized by Core.

A small valid fixture lives in
[tests/fixtures/example-project](tests/fixtures/example-project).

## Development

```sh
python -m pytest -q
python -m ruff check .
python -m ruff format --check .
python -m mypy src/nemu_graph
```

Tests run with sockets disabled. Provider tests use `httpx.MockTransport`; no
credentials, model downloads, services, or live AI requests are required.

## Documentation

- [Architecture](docs/architecture.md)
- [ADR 0001: standalone Core](docs/adr/0001-standalone-core.md)
- [Future Krita/localhost contract](docs/krita-contract.md)

## License

CC0 1.0 Universal. See [LICENSE](LICENSE).
