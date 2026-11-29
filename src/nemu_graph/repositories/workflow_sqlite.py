"""Project-scoped SQLite runtime storage for durable chapter workflows.

Three files live under ``.nemu``:

* ``workflow-gate.sqlite3`` serializes runtime operations for one project.
* ``workflow-effects.sqlite3`` stores immutable run inputs and effect receipts.
* ``workflow-checkpoints.sqlite3`` is owned by the official LangGraph saver.

Publication state in ``state.sqlite3`` is never opened or modified here.
"""

from __future__ import annotations

import logging
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from nemu_graph.errors import (
    InvalidDataError,
    NotFoundError,
    StorageError,
    WorkflowBusyError,
    WorkflowConflictError,
)
from nemu_graph.repositories.workspace import owned_path
from nemu_graph.services.workflow_effects import (
    EFFECT_SCHEMA_VERSION,
    MAX_EFFECT_PAYLOAD_BYTES,
    EffectReceipt,
    Stage,
    StartWorkflow,
    canonical_json_bytes,
    canonical_uuid,
    decode_payload,
)

_LOGGER = logging.getLogger("nemu_graph.repositories.workflow_sqlite")

_CHECKPOINT_APPLICATION_ID = 0x4E475743
_GATE_TIMEOUT_MS = 2000
_DATABASE_TIMEOUT_MS = 5000
_RUN_SCHEMA_VERSION = 1

_EFFECTS_SCHEMA = (
    """
    CREATE TABLE workflow_run (
        run_id TEXT NOT NULL PRIMARY KEY,
        schema_version INTEGER NOT NULL,
        project_id TEXT NOT NULL,
        chapter_id TEXT NOT NULL,
        revision_id TEXT NOT NULL,
        mode TEXT NOT NULL,
        develop_concept INTEGER NOT NULL,
        require_concept_approval INTEGER NOT NULL,
        retry_budget INTEGER NOT NULL,
        request_json BLOB NOT NULL
    )
    """,
    """
    CREATE TABLE workflow_effect (
        effect_key TEXT NOT NULL PRIMARY KEY,
        artifact_id TEXT NOT NULL UNIQUE,
        run_id TEXT NOT NULL,
        revision_id TEXT NOT NULL,
        stage TEXT NOT NULL,
        payload_sha256 TEXT NOT NULL,
        payload BLOB NOT NULL,
        FOREIGN KEY (run_id) REFERENCES workflow_run(run_id)
    )
    """,
    "CREATE INDEX workflow_effect_run_idx ON workflow_effect (run_id)",
)


@dataclass(frozen=True, slots=True)
class WorkflowPaths:
    gate: Path
    effects: Path
    checkpoints: Path


@dataclass(frozen=True, slots=True)
class WorkflowStorageState:
    has_effects: bool
    has_checkpoints: bool
    registry_empty: bool


def _paths(root: Path) -> WorkflowPaths:
    root = Path(root)
    return WorkflowPaths(
        gate=owned_path(root, ".nemu/workflow-gate.sqlite3"),
        effects=owned_path(root, ".nemu/workflow-effects.sqlite3"),
        checkpoints=owned_path(root, ".nemu/workflow-checkpoints.sqlite3"),
    )


def _file_size(path: Path) -> int | None:
    try:
        status = path.stat()
    except FileNotFoundError:
        return None
    except OSError:
        raise StorageError("workflow storage could not be inspected") from None
    if not stat.S_ISREG(status.st_mode):
        raise StorageError("workflow storage is not a regular file")
    return status.st_size


def _connect(path: Path) -> sqlite3.Connection:
    try:
        connection = sqlite3.connect(
            path,
            isolation_level=None,
            timeout=_DATABASE_TIMEOUT_MS / 1000,
            check_same_thread=False,
        )
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA busy_timeout = {_DATABASE_TIMEOUT_MS}")
    except sqlite3.Error:
        raise StorageError("workflow database could not be opened") from None
    return connection


def _acquire_gate(path: Path, *, create: bool) -> sqlite3.Connection:
    if create and not path.exists():
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise StorageError("workflow storage directory could not be created") from None
    connection = _connect(path)
    try:
        connection.execute(f"PRAGMA busy_timeout = {_GATE_TIMEOUT_MS}")
        connection.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as error:
        connection.close()
        message = str(error).lower()
        if "locked" in message or "busy" in message:
            raise WorkflowBusyError("workflow storage is busy") from None
        raise StorageError("workflow gate could not be acquired") from None
    except sqlite3.Error:
        connection.close()
        raise StorageError("workflow gate could not be acquired") from None
    return connection


def _release_gate(connection: sqlite3.Connection) -> None:
    try:
        connection.execute("ROLLBACK")
    except sqlite3.Error:
        pass
    connection.close()


def _validate_effects_schema(connection: sqlite3.Connection) -> None:
    row = connection.execute("PRAGMA user_version").fetchone()
    if row is None:
        raise StorageError("workflow effects schema is missing")
    if int(row[0]) != EFFECT_SCHEMA_VERSION:
        raise StorageError("workflow effects schema version is unsupported")


def _initialize_effects(connection: sqlite3.Connection) -> None:
    connection.execute("BEGIN IMMEDIATE")
    try:
        for statement in _EFFECTS_SCHEMA:
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {EFFECT_SCHEMA_VERSION}")
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def _registry_count(connection: sqlite3.Connection) -> int:
    row = connection.execute("SELECT COUNT(*) FROM workflow_run").fetchone()
    return 0 if row is None else int(row[0])


def _has_any_receipt(connection: sqlite3.Connection) -> bool:
    row = connection.execute("SELECT 1 FROM workflow_effect LIMIT 1").fetchone()
    return row is not None


def _validate_checkpoint_identity(path: Path) -> None:
    connection = _connect(path)
    try:
        row = connection.execute("PRAGMA application_id").fetchone()
        if row is None or int(row[0]) != _CHECKPOINT_APPLICATION_ID:
            raise StorageError("workflow checkpoint database identity is invalid")
    except sqlite3.Error:
        raise StorageError("workflow checkpoint database could not be read") from None
    finally:
        connection.close()


class _RunStore:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def get(self, run_id: UUID) -> StartWorkflow | None:
        try:
            row = self._connection.execute(
                "SELECT request_json FROM workflow_run WHERE run_id = ?",
                (str(run_id),),
            ).fetchone()
        except sqlite3.Error:
            raise StorageError("workflow run could not be read") from None
        if row is None:
            return None
        return _decode_request(bytes(row["request_json"]))

    def register(self, request: StartWorkflow) -> None:
        encoded = canonical_json_bytes(_request_payload(request))
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._connection.execute(
                    "SELECT request_json FROM workflow_run WHERE run_id = ?",
                    (str(request.run_id),),
                ).fetchone()
                if row is not None:
                    if bytes(row["request_json"]) != encoded:
                        self._connection.rollback()
                        raise WorkflowConflictError("workflow run inputs conflict")
                    self._connection.rollback()
                    return
                self._connection.execute(
                    "INSERT INTO workflow_run (run_id, schema_version, project_id, "
                    "chapter_id, revision_id, mode, develop_concept, "
                    "require_concept_approval, retry_budget, request_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        str(request.run_id),
                        _RUN_SCHEMA_VERSION,
                        str(request.project_id),
                        str(request.chapter_id),
                        str(request.revision_id),
                        request.mode,
                        int(request.develop_concept),
                        int(request.require_concept_approval),
                        request.retry_budget,
                        encoded,
                    ),
                )
                self._connection.commit()
            except BaseException:
                try:
                    self._connection.rollback()
                except sqlite3.Error:
                    pass
                raise
        except sqlite3.Error:
            raise StorageError("workflow run could not be registered") from None


class _EffectStore:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def get_by_key(self, effect_key: str) -> EffectReceipt | None:
        row = self._fetch(
            "SELECT effect_key, artifact_id, run_id, revision_id, stage, "
            "payload_sha256, payload FROM workflow_effect WHERE effect_key = ?",
            (effect_key,),
        )
        if row is None:
            return None
        return self._receipt(row)

    def get_by_artifact(
        self,
        run_id: UUID,
        revision_id: UUID,
        artifact_id: UUID,
    ) -> EffectReceipt:
        row = self._fetch(
            "SELECT effect_key, artifact_id, run_id, revision_id, stage, "
            "payload_sha256, payload FROM workflow_effect "
            "WHERE run_id = ? AND revision_id = ? AND artifact_id = ?",
            (str(run_id), str(revision_id), str(artifact_id)),
        )
        if row is None:
            raise StorageError("required upstream effect receipt is missing")
        return self._receipt(row)

    def put(self, receipt: EffectReceipt) -> EffectReceipt:
        payload = canonical_json_bytes(receipt.decoded())
        if len(payload) > MAX_EFFECT_PAYLOAD_BYTES:
            raise StorageError("effect payload is too large")
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                stored = self._fetch(
                    "SELECT effect_key, artifact_id, run_id, revision_id, stage, "
                    "payload_sha256, payload FROM workflow_effect WHERE effect_key = ? "
                    "OR artifact_id = ?",
                    (receipt.effect_key, str(receipt.artifact_id)),
                )
                if stored is not None:
                    existing = self._receipt(stored)
                    if existing != receipt or existing.payload != payload:
                        self._connection.rollback()
                        raise StorageError("effect receipt conflicts with stored data")
                    self._connection.rollback()
                    return existing

                run_row = self._connection.execute(
                    "SELECT revision_id FROM workflow_run WHERE run_id = ?",
                    (str(receipt.run_id),),
                ).fetchone()
                if run_row is None:
                    raise StorageError("effect run is not registered")
                if str(run_row["revision_id"]) != str(receipt.revision_id):
                    raise StorageError("effect revision does not match the run")

                self._connection.execute(
                    "INSERT INTO workflow_effect (effect_key, artifact_id, run_id, "
                    "revision_id, stage, payload_sha256, payload) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        receipt.effect_key,
                        str(receipt.artifact_id),
                        str(receipt.run_id),
                        str(receipt.revision_id),
                        receipt.stage,
                        receipt.payload_sha256,
                        payload,
                    ),
                )
                self._connection.commit()
                return receipt
            except BaseException:
                try:
                    self._connection.rollback()
                except sqlite3.Error:
                    pass
                raise
        except sqlite3.Error:
            raise StorageError("workflow effect could not be committed") from None

    def has_receipts(self, run_id: UUID) -> bool:
        row = self._fetch(
            "SELECT 1 FROM workflow_effect WHERE run_id = ? LIMIT 1",
            (str(run_id),),
        )
        return row is not None

    def _fetch(
        self,
        statement: str,
        parameters: tuple[object, ...],
    ) -> sqlite3.Row | None:
        try:
            return self._connection.execute(statement, parameters).fetchone()
        except sqlite3.Error:
            raise StorageError("workflow effect could not be read") from None

    def _receipt(self, row: sqlite3.Row) -> EffectReceipt:
        try:
            return EffectReceipt(
                effect_key=str(row["effect_key"]),
                artifact_id=canonical_uuid(str(row["artifact_id"])),
                run_id=canonical_uuid(str(row["run_id"])),
                revision_id=canonical_uuid(str(row["revision_id"])),
                stage=cast(Stage, str(row["stage"])),
                payload_sha256=str(row["payload_sha256"]),
                payload=bytes(row["payload"]),
            )
        except (InvalidDataError, ValueError):
            raise StorageError("workflow effect is corrupt") from None


@dataclass(frozen=True, slots=True)
class WorkflowSession:
    run_store: _RunStore
    effect_store: _EffectStore
    checkpointer: Any
    state: WorkflowStorageState


def _request_payload(request: StartWorkflow) -> dict[str, object]:
    return {
        "schema_version": _RUN_SCHEMA_VERSION,
        "run_id": str(request.run_id),
        "project_id": str(request.project_id),
        "chapter_id": str(request.chapter_id),
        "revision_id": str(request.revision_id),
        "mode": request.mode,
        "develop_concept": request.develop_concept,
        "require_concept_approval": request.require_concept_approval,
        "retry_budget": request.retry_budget,
    }


def _decode_request(data: bytes) -> StartWorkflow:
    payload = decode_payload(data)
    if payload.get("schema_version") != _RUN_SCHEMA_VERSION:
        raise StorageError("workflow run schema version is unsupported")
    try:
        return StartWorkflow(
            run_id=canonical_uuid(payload["run_id"]),
            project_id=canonical_uuid(payload["project_id"]),
            chapter_id=canonical_uuid(payload["chapter_id"]),
            revision_id=canonical_uuid(payload["revision_id"]),
            mode=payload["mode"],  # type: ignore[arg-type]
            develop_concept=payload["develop_concept"],  # type: ignore[arg-type]
            require_concept_approval=payload["require_concept_approval"],  # type: ignore[arg-type]
            retry_budget=payload["retry_budget"],  # type: ignore[arg-type]
        )
    except (KeyError, InvalidDataError, TypeError):
        raise StorageError("workflow run inputs are invalid") from None


class WorkflowRuntimeRepository:
    """Owns the three runtime databases for one explicit project root."""

    def __init__(
        self,
        root: Path,
        *,
        checkpointer_factory: Callable[[sqlite3.Connection], Any] | None = None,
    ) -> None:
        self._root = Path(root)
        self._paths = _paths(self._root)
        self._checkpointer_factory = checkpointer_factory or _default_checkpointer

    @property
    def paths(self) -> WorkflowPaths:
        return self._paths

    @contextmanager
    def open(self, *, initialize: bool) -> Iterator[WorkflowSession]:
        gate_path = self._paths.gate
        effects_size = _file_size(self._paths.effects)
        checkpoints_size = _file_size(self._paths.checkpoints)
        gate_size = _file_size(gate_path)

        if (effects_size is not None or checkpoints_size is not None) and gate_size is None:
            raise StorageError("workflow gate is missing but runtime storage exists")
        if not initialize and (gate_size is None or effects_size is None):
            raise NotFoundError("workflow run not found")
        if checkpoints_size is not None and effects_size is None:
            raise StorageError("workflow checkpoints exist without effect storage")

        gate = _acquire_gate(gate_path, create=initialize)
        effects: sqlite3.Connection | None = None
        checkpoints: sqlite3.Connection | None = None
        try:
            effects_size = _file_size(self._paths.effects)
            checkpoints_size = _file_size(self._paths.checkpoints)

            if effects_size == 0 and checkpoints_size is not None:
                raise StorageError("workflow checkpoints exist without effect storage")

            if effects_size is None:
                if not initialize:
                    raise NotFoundError("workflow run not found")
                if checkpoints_size is not None:
                    raise StorageError("workflow checkpoints exist without effect storage")
                effects = _connect(self._paths.effects)
                _initialize_effects(effects)
            else:
                effects = _connect(self._paths.effects)
                if effects_size == 0:
                    if not initialize:
                        raise NotFoundError("workflow run not found")
                    _initialize_effects(effects)
                else:
                    _validate_effects_schema(effects)

            assert effects is not None
            registry_empty = _registry_count(effects) == 0
            checkpoint_present = checkpoints_size is not None and checkpoints_size > 0

            if checkpoint_present:
                _validate_checkpoint_identity(self._paths.checkpoints)
                checkpoints = _connect(self._paths.checkpoints)
            else:
                if not registry_empty and _has_any_receipt(effects):
                    raise StorageError(
                        "workflow receipts exist without checkpoint progress"
                    )
                if initialize:
                    checkpoints = _connect(self._paths.checkpoints)
                    checkpoints.execute(
                        f"PRAGMA application_id = {_CHECKPOINT_APPLICATION_ID}"
                    )
                elif registry_empty:
                    raise NotFoundError("workflow run not found")

            saver = None if checkpoints is None else self._checkpointer_factory(checkpoints)
            session = WorkflowSession(
                run_store=_RunStore(effects),
                effect_store=_EffectStore(effects),
                checkpointer=saver,
                state=WorkflowStorageState(
                    has_effects=True,
                    has_checkpoints=checkpoint_present,
                    registry_empty=registry_empty,
                ),
            )
            _LOGGER.debug(
                "workflow storage opened",
                extra={"event": "workflow_storage_opened", "operation": "open"},
            )
            yield session
        finally:
            if checkpoints is not None:
                try:
                    checkpoints.close()
                except sqlite3.Error:
                    pass
            if effects is not None:
                try:
                    effects.close()
                except sqlite3.Error:
                    pass
            _release_gate(gate)

def _default_checkpointer(connection: sqlite3.Connection) -> Any:
    from langgraph.checkpoint.sqlite import SqliteSaver

    return SqliteSaver(connection)


__all__ = [
    "WorkflowPaths",
    "WorkflowRuntimeRepository",
    "WorkflowSession",
    "WorkflowStorageState",
]
