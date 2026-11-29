# Project Rules

> Short, actionable rules and conventions for this project. Loaded automatically by /aif-implement.

## Rules

- Keep `nemu_graph.domain` free of IO, frameworks, LangGraph, SQLite, and provider SDKs.
- Declare cross-boundary contracts as protocols in `services/` and inject implementations; never import `repositories`, `integrations`, or concrete providers from `domain`, `services`, or `workflows`.
- Keep every filesystem and SQLite access inside `repositories/`, and validate Core-owned paths with `repositories.workspace.owned_path`.
- Assemble runtime dependencies only in `transport/`; `cli.py` may import only `transport.workflow_runtime` for assembly and DTO re-exports.
- Raise `NemuError` subclasses with stable codes and fixed messages; never log or persist raw exception text, documents, prompts, URLs, paths, payloads, tokens, or secrets.
- Treat LangGraph `StateGraph` as the only workflow scheduler; do not add autonomous agent loops, background workers, or a custom checkpoint engine.
- Keep business artifacts out of graph checkpoint state; persist only stable IDs, selectors, statuses, bounded warnings, retry budget, and safe error codes.
- Make workflow effects idempotent by deriving keys from pinned identity and ordered upstream digests, and never resend an ambiguous external effect.
- Run tests offline with sockets disabled, using checked-in fixtures and the real verifier instead of live services.
- Stay on the configured base branch for plan, implement, verify, and commit work; do not create feature branches, worktrees, or implicit pushes.
