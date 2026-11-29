"""Official LangGraph SQLite checkpoint saver factory.

The saver borrows a caller-owned connection so that connection lifetimes,
locking, and filesystem policy stay in the repository layer. No schema is
accessed directly here; the saver owns its own tables and migrations.
"""

from __future__ import annotations

import sqlite3

from langgraph.checkpoint.sqlite import SqliteSaver


def make_checkpointer(connection: sqlite3.Connection) -> SqliteSaver:
    """Return the official synchronous saver over ``connection``."""

    return SqliteSaver(connection)
