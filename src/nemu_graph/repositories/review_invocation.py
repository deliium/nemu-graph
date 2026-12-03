"""Project-scoped serialization for native incremental review invocations.

The checkpoint database is owned by LangGraph, but the review graph is still
invoked from two independent commands (CLI and the loopback API).  A small
project-local SQLite gate serializes those invocations without opening or
modifying the checkpoint database itself.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from nemu_graph.errors import StorageError, WorkflowBusyError
from nemu_graph.repositories.workspace import owned_path

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS review_invocation_gate (id INTEGER PRIMARY KEY CHECK (id = 1))"
)


@contextmanager
def review_invocation_gate(project_root: Path) -> Iterator[None]:
    """Hold one exclusive review-invocation slot for the workspace."""

    path = owned_path(project_root, ".nemu/review-invocation.sqlite3")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, isolation_level=None, timeout=5)
    except OSError:
        raise StorageError("review invocation gate could not be opened") from None
    except sqlite3.Error:
        raise StorageError("review invocation gate could not be opened") from None
    try:
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute(_SCHEMA)
        try:
            connection.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as error:
            message = str(error).lower()
            if "locked" in message or "busy" in message:
                raise WorkflowBusyError("review invocation is busy") from None
            raise StorageError("review invocation gate could not be opened") from None
        try:
            yield
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise
    finally:
        connection.close()


__all__ = ["review_invocation_gate"]
