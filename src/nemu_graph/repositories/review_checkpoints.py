"""Review checkpoint database lifecycle for the official LangGraph saver.

Read-only review operations must never create or replace the saver database.
Only a brand-new review start may create it, and an existing database must
already contain the official checkpoint table before it is yielded.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from nemu_graph.errors import StorageError
from nemu_graph.repositories.workspace import owned_path


def review_checkpoint_path(project_root: Path) -> Path:
    return owned_path(project_root, ".nemu/review-checkpoints.sqlite3")


def review_checkpoint_exists(project_root: Path) -> bool:
    path = review_checkpoint_path(project_root)
    try:
        return path.is_file()
    except OSError:
        raise StorageError("review checkpoint storage could not be inspected") from None


@contextmanager
def open_review_checkpoint_connection(
    project_root: Path, *, create: bool
) -> Iterator[sqlite3.Connection]:
    """Yield one review checkpoint connection without implicit creation."""

    path = review_checkpoint_path(project_root)
    try:
        exists = path.is_file()
    except OSError:
        raise StorageError("review checkpoint storage could not be inspected") from None
    if not exists:
        if not create:
            raise StorageError("review checkpoint storage is missing")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise StorageError("review checkpoint storage could not be created") from None
    else:
        _require_checkpoint_schema(path)
    try:
        connection = sqlite3.connect(path, check_same_thread=False)
        connection.row_factory = sqlite3.Row
    except sqlite3.Error:
        if not exists:
            try:
                path.unlink()
            except OSError:
                pass
        raise StorageError("review checkpoint storage could not be opened") from None
    try:
        yield connection
    except sqlite3.Error:
        raise StorageError("review checkpoint storage is corrupt") from None
    finally:
        connection.close()


def _require_checkpoint_schema(path: Path) -> None:
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        raise StorageError("review checkpoint storage could not be read") from None
    try:
        try:
            row = connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'checkpoints'"
            ).fetchone()
        except sqlite3.Error:
            raise StorageError("review checkpoint storage is corrupt") from None
        if row is None:
            raise StorageError("review checkpoint storage is corrupt")
    finally:
        connection.close()


__all__ = [
    "open_review_checkpoint_connection",
    "review_checkpoint_exists",
    "review_checkpoint_path",
]
