# Architecture: Explicit Architecture (Technical Layer)

## Overview

NemuGraph is a local-first, single-process Python Core that owns creative
structure, versioned project persistence, and durable orchestration for
AI-assisted manga storyboards. The architecture centers on a pure domain and
explicit port/adapter boundaries: the domain and application contracts never
import SQLite, filesystems, LangGraph, or provider SDKs; adapters live in
`repositories/` and `integrations/`; and one composition root in `transport/`
wires concrete implementations for the CLI and the authenticated loopback editor API.

The project keeps a single bounded context (one manga project and its chapters)
expressed as technical-layer packages rather than per-context folders. This is
the adapted form of Explicit Architecture: dependency inversion and package
boundaries are enforced today by `tests/test_boundaries.py`, while the folder
layout reflects the existing codebase. The authoritative operational detail —
workspace ownership, publication protocol, error mapping, storage layout — lives
in [`docs/architecture.md`](../docs/architecture.md).

## Decision Rationale

- **Project type:** local-first creative tooling and orchestration Core for a
  Krita plugin.
- **Tech stack:** Python 3.12+, Pydantic v2 schemas, standard-library `sqlite3`,
  LangGraph `StateGraph`, installed as a `nemu` CLI.
- **Key factor:** hard module boundaries and testable ports matter more than
  framework convenience, because provider, renderer, and editor integrations are
  expected to be replaceable and must never leak into the Core.

## Folder Structure

```text
src/nemu_graph/
├── domain/          # Pure creative/revision schemas, values, codecs (no IO)
├── services/        # Ports and reusable use cases (projects, workflow DTOs,
│                    # effect contracts) — transport-neutral
├── repositories/    # Filesystem and SQLite adapters, revision publication,
│                    # workflow runtime storage, render journal and artifacts
├── workflows/       # LangGraph graphs, checkpoint state, nodes, run service
├── integrations/    # Replaceable external adapters (DeepSeek, ComfyUI)
├── transport/       # Composition root; in-process assembly, render commands,
│                    # authenticated loopback editor API
├── layout/          # Pure structural input projection, templates, validation
├── composition/     # Deterministic structural SVG and bounded RGBA page assembly
├── export/          # Deterministic OpenRaster, PNG, and PDF encoders
├── settings.py      # Typed configuration boundary
├── logging.py       # JSON Lines allowlisted logging
├── errors.py        # Stable NemuError taxonomy
├── cli.py           # Installed entry point (thin presentation)
└── __main__.py      # Module entry point delegating to cli
plugins/krita/       # Host-only PyQt5/PyQt6/LibKis plugin (never imported by Core)
tests/               # Offline tests, fixtures, boundary enforcement
docs/                # Architecture, project format, workflow runtime, API contract
```

## Dependency Rules

Dependencies point inward. The allowlist is executable, not aspirational:
`tests/test_boundaries.py::ALLOWED` parses every import with `ast`.

- ✅ `domain` → nothing (standard library and Pydantic models only)
- ✅ `services` → `domain`, `generation`
- ✅ `repositories` → `domain`, `services.ports`, `services.workflow_effects`
- ✅ `workflows` → `domain`, `services`
- ✅ `integrations` → `domain`, `generation`, `services.ports`, `settings`
- ✅ `transport` → `settings`, `domain`, `generation`, `services`, `workflows`,
  `repositories`, `integrations`, `layout`, `composition`, `export`
- ✅ `cli.py` → `settings`, `transport` (assembly and DTO re-exports only)
- ✅ `plugins/krita/` → host Python, PyQt5/PyQt6, LibKis only; no Core imports at runtime
- ✅ `errors` and `logging` are shared leaves importable from any package
- ❌ `domain`, `services`, or `workflows` importing `repositories`,
  `integrations`, or concrete providers
- ❌ Any Core module importing `krita`, PyQt, or PySide
- ❌ SQLite, HTTPX, LangGraph, or filesystem access inside `domain`

## Layer/Module Communication

- Ports are declared as `typing.Protocol` interfaces in `services/` (for example
  `ProjectStore`, `RenderBackend`, `LLMProvider`, `WorkflowEffectStore`,
  `WorkflowProjectReader`).
- Concrete adapters implement those protocols in `repositories/` (filesystem,
  SQLite) and `integrations/` (providers).
- `transport/` constructs adapters and injects them into services and graphs.
  Workflow graphs receive a `StageDeps` bundle and never import adapters.
- Cross-boundary values are Pydantic schemas or frozen dataclasses; LangGraph,
  SQLite rows, and provider payloads never appear in public DTOs.
- Failures cross boundaries as `NemuError` subclasses with stable codes and
  fixed, sanitized messages.

## Key Principles

1. **Pure domain:** creative schemas, validation, and codecs are IO-free and
   framework-free; corruption and version drift are handled by explicit codecs.
2. **Ports and adapters:** every external concern — storage, providers,
   renderers, workflows — enters through an injected interface.
3. **One composition root:** only `transport/` knows concrete implementations;
   the CLI is a thin presentation layer.
4. **Explicit failure taxonomy:** `NemuError` codes (`invalid_data`,
   `not_found`, `storage_error`, `workflow_busy`, `workflow_conflict`,
   `workflow_interrupted`, provider codes) are part of the contract.
5. **Durable artifacts outside schedulers:** revision publication is
   authoritative in `.nemu/state.sqlite3`; workflow checkpoints carry only IDs,
   selectors, statuses, bounded warnings, retry budget, and safe error codes.
6. **Offline by default:** no provider, renderer, server, or database is used
   unless explicitly selected, and tests run with sockets disabled.
7. **Replaceable boundaries:** layout and composition implement the pure
   structural Nemu path; `composition` adds bounded page rasters and `export`
   encodes OpenRaster/PNG/PDF. Backend `.kra` writes and editor automation stay in the
   host plugin, outside Core.
8. **Optional rendering is a discrete command:** ComfyUI drafts live in a
   versioned render-only journal and immutable overlay, never in graph
   checkpoints, creative revisions, or artist files. `domain/render_drafts.py`
   and `domain/render_recipes.py` are IO-free; `services/render_inputs.py` and
   `services/render_jobs.py` are transport-neutral; `integrations/comfyui.py`
   holds the loopback adapter; `transport/render_runtime.py` assembles it.
9. **Editor API is a separate process boundary:** `transport/local_api.py` and
   its typed/read/command companions serve one explicitly opened workspace over
   authenticated loopback HTTP. The Krita plugin is an HTTP client only; it
   never imports Core, LangGraph, SQLite, or repository code.

## Code Organization Note

- **New Features:** follow the dependency rules and package placement above.
- **Existing Code:** the current package layout is documented as-is; do not
  force a rewrite of unrelated modules purely for structural alignment.
- **Interoperability:** when new code must call existing code, prefer a port or
  a narrow service function over reaching into another package's internals.

## Code Examples

### Port declared in the application layer

```python
# src/nemu_graph/services/workflow_effects.py
from typing import Protocol
from uuid import UUID

from nemu_graph.domain.revision_bundle import ProjectRevision
from nemu_graph.domain.revisions import ProjectDescriptor


class WorkflowProjectReader(Protocol):
    """The narrow published-revision read path used by graph nodes."""

    def descriptor(self) -> ProjectDescriptor: ...

    def load_project_revision(self, revision_id: UUID) -> ProjectRevision: ...
```

### Adapter in the repository layer, injected at the composition root

```python
# src/nemu_graph/transport/workflow_runtime.py
from pathlib import Path

from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.workspace import Workspace


def open_reader(project_root: Path) -> WorkflowProjectReader:
    workspace = Workspace(project_root)
    return SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
```

### Forbidden: workflow importing a concrete adapter

```python
# ❌ Do not do this in workflows/
from nemu_graph.repositories.sqlite import SQLiteProjectStore
```

## Anti-Patterns

- ❌ Importing `repositories`, `integrations`, or provider SDKs from `domain`,
  `services`, or `workflows`.
- ❌ Doing filesystem or SQLite work outside `repositories/`, or constructing
  paths without `repositories.workspace.owned_path`.
- ❌ Returning LangGraph objects, SQLite rows, or provider payloads from public
  DTOs and service contracts.
- ❌ Storing business payloads, documents, prompts, or paths in checkpoint state.
- ❌ Logging raw exception text, credentials, URLs, paths, or user content.
- ❌ Building a second scheduler, autonomous agent loop, or custom checkpoint
  engine beside LangGraph `StateGraph`.
