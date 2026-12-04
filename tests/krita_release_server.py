#!/usr/bin/env python3
"""Local-only fixture render server for the native Krita acceptance run.

This helper is never a product entry point. It reuses the real ``LocalApiApp``
and loopback server with the offline ``FakeRenderJobBackend`` so an operator can
exercise panel rerender, additive draft attachment and receipt replay against a
disposable workspace without a ComfyUI GPU.
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import support  # noqa: E402

from nemu_graph.transport.local_api import (  # noqa: E402
    LocalApiApp,
    LocalApiServer,
    generate_token,
)


def build_server(
    project_root: Path,
    *,
    bindings_path: str,
    reviewer_id: UUID,
    port: int = 0,
    render: bool = True,
) -> tuple[LocalApiServer, str, support.FakeRenderJobBackend | None]:
    """Build one authenticated loopback server and its optional fake renderer."""

    token = generate_token()
    backend = support.FakeRenderJobBackend(support.make_png(64, 64)) if render else None
    app = LocalApiApp(
        project_root,
        token=token,
        port=port,
        commands=True,
        actor_id=reviewer_id,
        bindings_path=bindings_path,
        render_backend=backend,
    )
    server = LocalApiServer(app, port=port)
    app.set_port(server.port)
    return server, token, backend


def _summary(backend: support.FakeRenderJobBackend | None) -> dict[str, object]:
    if backend is None:
        return {"render_backend": "disabled", "submits": 0}
    return {
        "render_backend": "fixture",
        "submits": len(backend.submitted),
        "prompt_ids": list(backend.submitted),
        "calls": dict(sorted(backend.calls.items())),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local-only Krita fixture render server")
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--bindings", default="scripts/bindings.json")
    parser.add_argument("--reviewer-id", type=UUID, required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-render", action="store_true")
    parser.add_argument("--summary-out", type=Path, default=None)
    args = parser.parse_args(argv)

    server, token, backend = build_server(
        args.project_root,
        bindings_path=args.bindings,
        reviewer_id=args.reviewer_id,
        port=args.port,
        render=not args.no_render,
    )
    stop = threading.Event()
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    print(f"NEMUGRAPH_API_PORT={server.port}", flush=True)
    print(f"NEMUGRAPH_API_TOKEN={token}", flush=True)

    def _handle(_signum: int, _frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _handle)
    signal.signal(signal.SIGTERM, _handle)
    try:
        while not stop.wait(0.2):
            pass
    finally:
        server.shutdown()
        worker.join(timeout=5.0)
        summary = _summary(backend)
        if args.summary_out is not None:
            args.summary_out.parent.mkdir(parents=True, exist_ok=True)
            args.summary_out.write_text(
                json.dumps(summary, ensure_ascii=False, sort_keys=True), encoding="utf-8"
            )
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
