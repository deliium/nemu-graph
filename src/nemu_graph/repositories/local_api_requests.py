"""Durable local API command receipts kept beside project publication state."""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from nemu_graph.errors import StorageError, WorkflowBusyError, WorkflowConflictError
from nemu_graph.repositories.workspace import Workspace, owned_path

try:  # pragma: no cover - the supported host is Linux
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    _fcntl = None  # type: ignore[assignment]

_LOGGER = logging.getLogger("nemu_graph.repositories.local_api_requests")

_SCHEMA_VERSION = 1
_TABLE = "local_api_command"
_SNAPSHOT_TABLE = "local_api_snapshot"
_SCHEMA_SQL = (
    f"CREATE TABLE IF NOT EXISTS {_TABLE} ("
    "command_id TEXT NOT NULL PRIMARY KEY,"
    "project_id TEXT NOT NULL,"
    "operation TEXT NOT NULL,"
    "request_digest TEXT NOT NULL,"
    "actor_id TEXT NOT NULL,"
    "phase TEXT NOT NULL,"
    "stage TEXT,"
    "progress REAL,"
    "result_json TEXT,"
    "error_code TEXT,"
    "retryable INTEGER NOT NULL DEFAULT 0,"
    "created_at TEXT NOT NULL,"
    "updated_at TEXT NOT NULL)"
)
_SNAPSHOT_SQL = (
    f"CREATE TABLE IF NOT EXISTS {_SNAPSHOT_TABLE} ("
    "snapshot_id TEXT NOT NULL PRIMARY KEY,"
    "project_id TEXT NOT NULL,"
    "actor_id TEXT NOT NULL,"
    "sha256 TEXT NOT NULL,"
    "size_bytes INTEGER NOT NULL,"
    "blob_id TEXT NOT NULL,"
    "blob_path TEXT NOT NULL,"
    "created_at TEXT NOT NULL)"
)
_SCHEMA_META = (
    "CREATE TABLE IF NOT EXISTS local_api_schema ("
    "singleton INTEGER NOT NULL PRIMARY KEY CHECK (singleton = 1),"
    "version INTEGER NOT NULL)"
)

PHASES = frozenset({"reserved", "running", "needs_recovery", "succeeded", "failed", "conflict"})


def _now() -> str:
    return datetime.now(tz=UTC).isoformat()


@dataclass(frozen=True, slots=True)
class CommandReceipt:
    command_id: UUID
    project_id: UUID
    operation: str
    request_digest: str
    actor_id: UUID
    phase: str
    stage: str | None
    progress: float | None
    result: dict[str, object] | None
    error_code: str | None
    retryable: bool


@dataclass(frozen=True, slots=True)
class SnapshotReceipt:
    snapshot_id: UUID
    project_id: UUID
    actor_id: UUID
    sha256: str
    size_bytes: int
    blob_id: UUID
    blob_path: str


class LocalApiRequestRepository:
    """One lazily initialized receipt database per workspace."""

    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace

    @property
    def database_path(self) -> Path:
        return owned_path(self._workspace.root, ".nemu/local-api-requests.sqlite3")

    def _connect(self) -> sqlite3.Connection:
        try:
            connection = sqlite3.connect(self.database_path, isolation_level=None, timeout=5)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout = 5000")
            connection.execute("PRAGMA foreign_keys = ON")
        except sqlite3.Error:
            raise StorageError("local API receipt storage could not be opened") from None
        return connection

    def _initialize(self, connection: sqlite3.Connection) -> None:
        try:
            connection.execute(_SCHEMA_META)
            connection.execute(_SCHEMA_SQL)
            connection.execute(_SNAPSHOT_SQL)
            row = connection.execute(
                "SELECT version FROM local_api_schema WHERE singleton = 1"
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO local_api_schema (singleton, version) VALUES (1, ?)",
                    (_SCHEMA_VERSION,),
                )
            elif int(row[0]) != _SCHEMA_VERSION:
                raise StorageError("local API receipt schema version is unsupported")
        except sqlite3.Error:
            raise StorageError("local API receipt storage is corrupt") from None

    def reserve(
        self,
        *,
        command_id: UUID,
        project_id: UUID,
        operation: str,
        request_digest: str,
        actor_id: UUID,
    ) -> tuple[CommandReceipt, bool]:
        with closing(self._connect()) as connection:
            self._initialize(connection)
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    f"SELECT * FROM {_TABLE} WHERE command_id = ?",
                    (str(command_id),),
                ).fetchone()
                if row is not None:
                    receipt = self._decode(row)
                    if (
                        receipt.project_id != project_id
                        or receipt.operation != operation
                        or receipt.request_digest != request_digest
                        or receipt.actor_id != actor_id
                    ):
                        connection.rollback()
                        raise WorkflowConflictError("command id conflicts with a different request")
                    connection.rollback()
                    return receipt, False
                now = _now()
                connection.execute(
                    f"INSERT INTO {_TABLE} VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        str(command_id),
                        str(project_id),
                        operation,
                        request_digest,
                        str(actor_id),
                        "reserved",
                        "queued_locally",
                        None,
                        None,
                        None,
                        0,
                        now,
                        now,
                    ),
                )
                connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("command reservation failed") from None
            except BaseException:
                connection.rollback()
                raise
        _LOGGER.info(
            "local API command reserved",
            extra={
                "event": "local_api_command_reserved",
                "operation": operation,
                "entity_id": str(command_id),
            },
        )
        return self.require(command_id), True

    def require(self, command_id: UUID) -> CommandReceipt:
        with closing(self._connect()) as connection:
            self._initialize(connection)
            row = connection.execute(
                f"SELECT * FROM {_TABLE} WHERE command_id = ?", (str(command_id),)
            ).fetchone()
        if row is None:
            raise StorageError("command receipt was not found")
        return self._decode(row)

    def find(self, command_id: UUID) -> CommandReceipt | None:
        with closing(self._connect()) as connection:
            self._initialize(connection)
            row = connection.execute(
                f"SELECT * FROM {_TABLE} WHERE command_id = ?", (str(command_id),)
            ).fetchone()
        return None if row is None else self._decode(row)

    def set_phase(
        self,
        command_id: UUID,
        phase: str,
        *,
        stage: str | None = None,
        progress: float | None = None,
        result: dict[str, object] | None = None,
        error_code: str | None = None,
        retryable: bool = False,
    ) -> CommandReceipt:
        if phase not in PHASES:
            raise StorageError("command phase is unsupported")
        payload = None if result is None else json.dumps(result, sort_keys=True)
        with closing(self._connect()) as connection:
            self._initialize(connection)
            try:
                connection.execute(
                    f"UPDATE {_TABLE} SET phase = ?, stage = ?, progress = ?, "
                    "result_json = ?, error_code = ?, retryable = ?, updated_at = ? "
                    "WHERE command_id = ?",
                    (
                        phase,
                        stage,
                        progress,
                        payload,
                        error_code,
                        1 if retryable else 0,
                        _now(),
                        str(command_id),
                    ),
                )
            except sqlite3.Error:
                raise StorageError("command receipt could not be updated") from None
        return self.require(command_id)

    def list(
        self, *, project_id: UUID, actor_id: UUID, limit: int, cursor: str | None
    ) -> tuple[CommandReceipt, ...]:
        if not 1 <= limit <= 100:
            raise StorageError("command pagination is invalid")
        with closing(self._connect()) as connection:
            self._initialize(connection)
            try:
                if cursor is None:
                    rows = connection.execute(
                        f"SELECT * FROM {_TABLE} WHERE project_id = ? AND actor_id = ? "
                        "ORDER BY command_id LIMIT ?",
                        (str(project_id), str(actor_id), limit),
                    ).fetchall()
                else:
                    rows = connection.execute(
                        f"SELECT * FROM {_TABLE} WHERE project_id = ? AND actor_id = ? "
                        "AND command_id > ? ORDER BY command_id LIMIT ?",
                        (str(project_id), str(actor_id), cursor, limit),
                    ).fetchall()
            except sqlite3.Error:
                raise StorageError("command receipts could not be read") from None
        return tuple(self._decode(row) for row in rows)

    def put_snapshot(
        self,
        *,
        snapshot_id: UUID,
        project_id: UUID,
        actor_id: UUID,
        sha256: str,
        size_bytes: int,
        blob_id: UUID,
        blob_path: str,
    ) -> tuple[SnapshotReceipt, bool]:
        with closing(self._connect()) as connection:
            self._initialize(connection)
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    f"SELECT * FROM {_SNAPSHOT_TABLE} WHERE snapshot_id = ?",
                    (str(snapshot_id),),
                ).fetchone()
                if row is not None:
                    receipt = self._decode_snapshot(row)
                    if (
                        receipt.project_id != project_id
                        or receipt.sha256 != sha256
                        or receipt.actor_id != actor_id
                    ):
                        connection.rollback()
                        raise WorkflowConflictError("snapshot id conflicts with different bytes")
                    connection.rollback()
                    return receipt, False
                connection.execute(
                    f"INSERT INTO {_SNAPSHOT_TABLE} VALUES (?,?,?,?,?,?,?,?)",
                    (
                        str(snapshot_id),
                        str(project_id),
                        str(actor_id),
                        sha256,
                        size_bytes,
                        str(blob_id),
                        blob_path,
                        _now(),
                    ),
                )
                connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("snapshot receipt could not be stored") from None
            except BaseException:
                connection.rollback()
                raise
        return self.require_snapshot(snapshot_id), True

    def require_snapshot(self, snapshot_id: UUID) -> SnapshotReceipt:
        with closing(self._connect()) as connection:
            self._initialize(connection)
            row = connection.execute(
                f"SELECT * FROM {_SNAPSHOT_TABLE} WHERE snapshot_id = ?",
                (str(snapshot_id),),
            ).fetchone()
        if row is None:
            raise StorageError("snapshot receipt was not found")
        return self._decode_snapshot(row)

    @staticmethod
    def _decode(row: sqlite3.Row) -> CommandReceipt:
        try:
            result = None if row["result_json"] is None else json.loads(str(row["result_json"]))
        except (TypeError, ValueError):
            raise StorageError("command receipt result is corrupt") from None
        if result is not None and not isinstance(result, dict):
            raise StorageError("command receipt result is corrupt")
        phase = str(row["phase"])
        if phase not in PHASES:
            raise StorageError("command receipt phase is corrupt")
        return CommandReceipt(
            command_id=UUID(str(row["command_id"])),
            project_id=UUID(str(row["project_id"])),
            operation=str(row["operation"]),
            request_digest=str(row["request_digest"]),
            actor_id=UUID(str(row["actor_id"])),
            phase=phase,
            stage=None if row["stage"] is None else str(row["stage"]),
            progress=None if row["progress"] is None else float(row["progress"]),
            result=result,
            error_code=None if row["error_code"] is None else str(row["error_code"]),
            retryable=bool(row["retryable"]),
        )

    @staticmethod
    def _decode_snapshot(row: sqlite3.Row) -> SnapshotReceipt:
        return SnapshotReceipt(
            snapshot_id=UUID(str(row["snapshot_id"])),
            project_id=UUID(str(row["project_id"])),
            actor_id=UUID(str(row["actor_id"])),
            sha256=str(row["sha256"]),
            size_bytes=int(row["size_bytes"]),
            blob_id=UUID(str(row["blob_id"])),
            blob_path=str(row["blob_path"]),
        )


def acquire_execution_lock(workspace: Workspace) -> Any:
    """Hold one project-scoped OS execution lock for this server process."""

    path = owned_path(workspace.root, ".nemu/local-api-execution.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        handle = path.open("a+b")
    except OSError:
        raise StorageError("editor execution lock could not be opened") from None
    if _fcntl is not None:
        try:
            _fcntl.flock(handle.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            raise WorkflowBusyError("another server is executing editor commands") from None
        except OSError:
            handle.close()
            raise StorageError("editor execution lock could not be acquired") from None
    return handle


def release_execution_lock(handle: Any) -> None:
    """Release the project-scoped OS execution lock."""

    if _fcntl is not None:
        try:
            _fcntl.flock(handle.fileno(), _fcntl.LOCK_UN)
        except OSError:
            pass
    handle.close()


__all__ = [
    "CommandReceipt",
    "LocalApiRequestRepository",
    "SnapshotReceipt",
    "acquire_execution_lock",
    "release_execution_lock",
]
