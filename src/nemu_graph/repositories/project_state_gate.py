"""Project-state write gate shared by accepted-review export and acceptance.

The accepted-review pointer and the published creative head live in the same
``.nemu/state.sqlite3`` database.  Holding an immediate write transaction on
that database while an accepted export rechecks the pointer and publishes its
manifest prevents a concurrent acceptance from advancing the pointer between
the check and the visible export.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from nemu_graph.errors import NotFoundError, StorageError, WorkflowBusyError
from nemu_graph.repositories.workspace import Workspace, owned_path


@contextmanager
def project_state_write_gate(workspace: Workspace) -> Iterator[None]:
    """Hold one immediate write transaction on the project state database."""

    path = owned_path(workspace.root, ".nemu/state.sqlite3")
    if not path.is_file():
        raise NotFoundError("project state storage not found")
    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(path, isolation_level=None, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as error:
        if connection is not None:
            connection.close()
        message = str(error).lower()
        if "locked" in message or "busy" in message:
            raise WorkflowBusyError("project state is busy") from None
        raise StorageError("project state gate could not be opened") from None
    except sqlite3.Error:
        if connection is not None:
            connection.close()
        raise StorageError("project state gate could not be opened") from None
    assert connection is not None
    try:
        yield
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


__all__ = ["project_state_write_gate"]
