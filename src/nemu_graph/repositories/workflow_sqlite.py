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
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from nemu_graph.errors import (
    InvalidDataError,
    NotFoundError,
    ProviderRateLimitedError,
    StorageError,
    WorkflowBusyError,
    WorkflowConflictError,
)
from nemu_graph.repositories.workspace import owned_path
from nemu_graph.services.workflow_effects import (
    GENERATION_LEDGER_STORAGE_VERSION,
    GENERATION_METRICS_STORAGE_VERSION,
    GENERATION_STAGE_STORAGE_VERSION,
    MAX_EFFECT_PAYLOAD_BYTES,
    STORAGE_SCHEMA_VERSION,
    AttemptRecord,
    EffectReceipt,
    GenerationBinding,
    GenerationCache,
    GenerationProgress,
    GenerationResult,
    GenerationStageStart,
    RetryReason,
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
_RUN_SCHEMA_VERSION_STRUCTURED = 2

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

_GENERATION_SCHEMA = (
    """
    CREATE TABLE workflow_generation_binding (
        run_id TEXT NOT NULL PRIMARY KEY,
        schema_version INTEGER NOT NULL,
        generation_mode TEXT NOT NULL,
        source_kind TEXT NOT NULL,
        source_sha256 TEXT NOT NULL,
        policy_fingerprint TEXT NOT NULL,
        policy_json BLOB NOT NULL,
        FOREIGN KEY (run_id) REFERENCES workflow_run(run_id)
    )
    """,
    """
    CREATE TABLE workflow_generation_cache (
        cache_key TEXT NOT NULL PRIMARY KEY,
        schema_version INTEGER NOT NULL,
        contract_version INTEGER NOT NULL,
        output_sha256 TEXT NOT NULL,
        payload BLOB NOT NULL
    )
    """,
    """
    CREATE TABLE workflow_generation_result (
        effect_key TEXT NOT NULL PRIMARY KEY,
        run_id TEXT NOT NULL,
        stage TEXT NOT NULL,
        cache_key TEXT NOT NULL,
        output_sha256 TEXT NOT NULL,
        artifact_id TEXT,
        revision_id TEXT,
        cache_lookup_ms INTEGER,
        elapsed_ms INTEGER,
        FOREIGN KEY (run_id) REFERENCES workflow_run(run_id)
    )
    """,
    "CREATE INDEX workflow_generation_result_run_idx ON workflow_generation_result (run_id)",
    """
    CREATE TABLE workflow_generation_attempt (
        effect_key TEXT NOT NULL,
        attempt_number INTEGER NOT NULL,
        run_id TEXT NOT NULL,
        stage TEXT NOT NULL,
        variant TEXT NOT NULL,
        retry_reason TEXT,
        request_sha256 TEXT NOT NULL,
        reserved_input_tokens INTEGER NOT NULL,
        reserved_output_tokens INTEGER NOT NULL,
        input_token_ceiling INTEGER,
        started_at TEXT NOT NULL,
        outcome TEXT NOT NULL,
        deadline_at TEXT,
        not_before TEXT,
        latency_ms INTEGER,
        input_tokens INTEGER,
        output_tokens INTEGER,
        total_tokens INTEGER,
        estimated_cost_usd TEXT,
        finished_at TEXT,
        error_code TEXT,
        PRIMARY KEY (effect_key, attempt_number),
        FOREIGN KEY (run_id) REFERENCES workflow_run(run_id)
    )
    """,
    "CREATE INDEX workflow_generation_attempt_run_idx ON workflow_generation_attempt (run_id)",
    "CREATE INDEX workflow_generation_attempt_started_idx "
    "ON workflow_generation_attempt (started_at)",
)

_STAGE_START_SCHEMA = """
    CREATE TABLE workflow_generation_stage_start (
        effect_key TEXT NOT NULL PRIMARY KEY,
        run_id TEXT NOT NULL,
        stage TEXT NOT NULL,
        started_at TEXT NOT NULL,
        deadline_at TEXT NOT NULL,
        UNIQUE (run_id, stage),
        FOREIGN KEY (run_id) REFERENCES workflow_run(run_id)
    )
"""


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
    effects_schema_version: int = 1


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


def _validate_effects_schema(connection: sqlite3.Connection) -> int:
    try:
        row = connection.execute("PRAGMA user_version").fetchone()
    except sqlite3.Error:
        raise StorageError("workflow effects schema could not be read") from None
    if row is None:
        raise StorageError("workflow effects schema is missing")
    version = int(row[0])
    if version not in (
        1,
        GENERATION_LEDGER_STORAGE_VERSION,
        GENERATION_STAGE_STORAGE_VERSION,
        STORAGE_SCHEMA_VERSION,
    ):
        raise StorageError("workflow effects schema version is unsupported")
    return version


def _initialize_effects(connection: sqlite3.Connection) -> None:
    try:
        connection.execute("BEGIN IMMEDIATE")
        try:
            for statement in (*_EFFECTS_SCHEMA, *_GENERATION_SCHEMA, _STAGE_START_SCHEMA):
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {STORAGE_SCHEMA_VERSION}")
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
    except sqlite3.Error:
        raise StorageError("workflow effects schema could not be created") from None


def _migrate_effects(connection: sqlite3.Connection, version: int) -> int:
    """Upgrade the generation ledger additively under the project gate."""

    if version >= STORAGE_SCHEMA_VERSION:
        return version
    try:
        connection.execute("BEGIN IMMEDIATE")
        try:
            if version < GENERATION_LEDGER_STORAGE_VERSION:
                for statement in _GENERATION_SCHEMA:
                    connection.execute(statement)
            if version < GENERATION_STAGE_STORAGE_VERSION:
                connection.execute(_STAGE_START_SCHEMA)
            if version in (
                GENERATION_LEDGER_STORAGE_VERSION,
                GENERATION_STAGE_STORAGE_VERSION,
            ):
                connection.execute(
                    "ALTER TABLE workflow_generation_result ADD COLUMN cache_lookup_ms INTEGER"
                )
                connection.execute(
                    "ALTER TABLE workflow_generation_result ADD COLUMN elapsed_ms INTEGER"
                )
            connection.execute(f"PRAGMA user_version = {STORAGE_SCHEMA_VERSION}")
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
    except sqlite3.Error:
        raise StorageError("workflow storage could not be migrated") from None
    _LOGGER.info(
        "workflow storage migrated",
        extra={"event": "workflow_storage_migrated", "version": STORAGE_SCHEMA_VERSION},
    )
    return STORAGE_SCHEMA_VERSION


def _registry_count(connection: sqlite3.Connection) -> int:
    row = connection.execute("SELECT COUNT(*) FROM workflow_run").fetchone()
    return 0 if row is None else int(row[0])


def _has_any_progress(connection: sqlite3.Connection, schema_version: int) -> bool:
    query = "SELECT 1 FROM workflow_effect"
    if schema_version >= GENERATION_LEDGER_STORAGE_VERSION:
        query += (
            " UNION ALL SELECT 1 FROM workflow_generation_attempt"
            " UNION ALL SELECT 1 FROM workflow_generation_result"
        )
    if schema_version >= GENERATION_STAGE_STORAGE_VERSION:
        query += " UNION ALL SELECT 1 FROM workflow_generation_stage_start"
    try:
        return connection.execute(query + " LIMIT 1").fetchone() is not None
    except sqlite3.Error:
        raise StorageError("workflow progress could not be read") from None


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

    def register(self, request: StartWorkflow, *, binding: GenerationBinding | None = None) -> None:
        if binding is not None and (
            binding.run_id != request.run_id or binding.generation_mode != request.generation_mode
        ):
            raise StorageError("generation binding does not match the run")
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
                        raise WorkflowConflictError("workflow run inputs conflict")
                    if binding is not None:
                        existing = _GenerationStore(self._connection, enabled=True).get_binding(
                            request.run_id
                        )
                        if existing != binding:
                            raise WorkflowConflictError("workflow generation inputs conflict")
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
                if binding is not None:
                    _GenerationStore(self._connection, enabled=True)._bind(binding)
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
            return cast(
                sqlite3.Row | None,
                self._connection.execute(statement, parameters).fetchone(),
            )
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


class _GenerationStore:
    """Durable attempt ledger, cross-run cache, and run-scoped associations."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        *,
        enabled: bool,
        has_stage_start: bool = False,
        has_metrics: bool = False,
    ) -> None:
        self._connection = connection
        self._enabled = enabled
        self._has_stage_start = has_stage_start
        self._has_metrics = has_metrics

    def get_stage_start(self, effect_key: str) -> GenerationStageStart | None:
        if not self._has_stage_start:
            return None
        row = self._fetch(
            "SELECT effect_key, run_id, stage, started_at, deadline_at "
            "FROM workflow_generation_stage_start WHERE effect_key = ?",
            (effect_key,),
        )
        if row is None:
            return None
        try:
            return GenerationStageStart(
                effect_key=str(row["effect_key"]),
                run_id=canonical_uuid(str(row["run_id"])),
                stage=cast(Stage, row["stage"]),
                started_at=str(row["started_at"]),
                deadline_at=str(row["deadline_at"]),
            )
        except (InvalidDataError, ValueError):
            raise StorageError("generation stage start is corrupt") from None

    def start_stage(self, record: GenerationStageStart) -> None:
        if not self._has_stage_start:
            raise StorageError("generation stage storage is unavailable")
        with self._generation_transaction():
            self._connection.execute(
                "INSERT INTO workflow_generation_stage_start "
                "(effect_key, run_id, stage, started_at, deadline_at) VALUES (?, ?, ?, ?, ?)",
                (
                    record.effect_key,
                    str(record.run_id),
                    record.stage,
                    record.started_at,
                    record.deadline_at,
                ),
            )

    def get_binding(self, run_id: UUID) -> GenerationBinding | None:
        if not self._enabled:
            return None
        row = self._fetch(
            "SELECT run_id, schema_version, generation_mode, source_kind, "
            "source_sha256, policy_fingerprint, policy_json FROM workflow_generation_binding "
            "WHERE run_id = ?",
            (str(run_id),),
        )
        if row is None:
            return None
        return self._binding(row)

    def bind(self, binding: GenerationBinding) -> GenerationBinding:
        with self._generation_transaction():
            return self._bind(binding)

    def _bind(self, binding: GenerationBinding) -> GenerationBinding:
        existing = self.get_binding(binding.run_id)
        if existing is not None:
            if existing != binding:
                raise StorageError("generation binding conflicts with stored data")
            return existing
        if _RunStore(self._connection).get(binding.run_id) is None:
            raise StorageError("generation run is not registered")
        self._connection.execute(
            "INSERT INTO workflow_generation_binding (run_id, schema_version, "
            "generation_mode, source_kind, source_sha256, policy_fingerprint, "
            "policy_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                str(binding.run_id),
                binding.schema_version,
                binding.generation_mode,
                binding.source_kind,
                binding.source_sha256,
                binding.policy_fingerprint,
                binding.policy_json.encode("utf-8"),
            ),
        )
        return binding

    def get_cache(self, cache_key: str) -> GenerationCache | None:
        if not self._enabled:
            return None
        row = self._fetch(
            "SELECT cache_key, schema_version, contract_version, output_sha256, payload "
            "FROM workflow_generation_cache WHERE cache_key = ?",
            (cache_key,),
        )
        if row is None:
            return None
        try:
            return GenerationCache(
                cache_key=str(row["cache_key"]),
                schema_version=int(row["schema_version"]),
                contract_version=int(row["contract_version"]),
                output_sha256=str(row["output_sha256"]),
                payload=bytes(row["payload"]),
            )
        except (InvalidDataError, ValueError):
            raise StorageError("generation cache is corrupt") from None

    def put_cache(self, record: GenerationCache) -> GenerationCache:
        with self._generation_transaction():
            return self._put_cache(record)

    def _put_cache(self, record: GenerationCache) -> GenerationCache:
        existing = self.get_cache(record.cache_key)
        if existing is not None:
            if existing != record:
                raise StorageError("generation cache conflicts with stored data")
            return existing
        self._connection.execute(
            "INSERT INTO workflow_generation_cache (cache_key, schema_version, "
            "contract_version, output_sha256, payload) VALUES (?, ?, ?, ?, ?)",
            (
                record.cache_key,
                record.schema_version,
                record.contract_version,
                record.output_sha256,
                record.payload,
            ),
        )
        return record

    def get_result(self, effect_key: str) -> GenerationResult | None:
        if not self._enabled:
            return None
        row = self._fetch(
            "SELECT effect_key, run_id, stage, cache_key, output_sha256, artifact_id, "
            f"revision_id, {self._metric_columns()} FROM workflow_generation_result "
            "WHERE effect_key = ?",
            (effect_key,),
        )
        if row is None:
            return None
        return self._result(row)

    def put_result(self, result: GenerationResult) -> GenerationResult:
        with self._generation_transaction():
            return self._put_result(result)

    def _put_result(self, result: GenerationResult) -> GenerationResult:
        existing = self.get_result(result.effect_key)
        if existing is not None:
            if existing != result:
                raise StorageError("generation result conflicts with stored data")
            return existing
        if self._has_metrics:
            self._connection.execute(
                "INSERT INTO workflow_generation_result (effect_key, run_id, stage, "
                "cache_key, output_sha256, artifact_id, revision_id, cache_lookup_ms, "
                "elapsed_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    result.effect_key,
                    str(result.run_id),
                    result.stage,
                    result.cache_key,
                    result.output_sha256,
                    None if result.artifact_id is None else str(result.artifact_id),
                    None if result.revision_id is None else str(result.revision_id),
                    result.cache_lookup_ms,
                    result.elapsed_ms,
                ),
            )
        else:
            self._connection.execute(
                "INSERT INTO workflow_generation_result (effect_key, run_id, stage, "
                "cache_key, output_sha256, artifact_id, revision_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    result.effect_key,
                    str(result.run_id),
                    result.stage,
                    result.cache_key,
                    result.output_sha256,
                    None if result.artifact_id is None else str(result.artifact_id),
                    None if result.revision_id is None else str(result.revision_id),
                ),
            )
        return result

    def get_attempt(self, effect_key: str, attempt_number: int) -> AttemptRecord | None:
        if not self._enabled:
            return None
        row = self._fetch(
            _ATTEMPT_COLUMNS + " WHERE effect_key = ? AND attempt_number = ?",
            (effect_key, attempt_number),
        )
        return None if row is None else self._attempt(row)

    def open_attempt(self, effect_key: str) -> AttemptRecord | None:
        if not self._enabled:
            return None
        row = self._fetch(
            _ATTEMPT_COLUMNS + " WHERE effect_key = ? AND outcome = 'intent' "
            "ORDER BY attempt_number LIMIT 1",
            (effect_key,),
        )
        return None if row is None else self._attempt(row)

    def attempts(self, effect_key: str) -> tuple[AttemptRecord, ...]:
        if not self._enabled:
            return ()
        rows = self._fetch_all(
            _ATTEMPT_COLUMNS + " WHERE effect_key = ? ORDER BY attempt_number",
            (effect_key,),
        )
        return tuple(self._attempt(row) for row in rows)

    def attempts_for_run(self, run_id: UUID) -> tuple[AttemptRecord, ...]:
        if not self._enabled:
            return ()
        rows = self._fetch_all(
            _ATTEMPT_COLUMNS + " WHERE run_id = ? ORDER BY started_at, attempt_number",
            (str(run_id),),
        )
        return tuple(self._attempt(row) for row in rows)

    def results_for_run(self, run_id: UUID) -> tuple[GenerationResult, ...]:
        if not self._enabled:
            return ()
        rows = self._fetch_all(
            "SELECT effect_key, run_id, stage, cache_key, output_sha256, artifact_id, "
            f"revision_id, {self._metric_columns()} FROM workflow_generation_result "
            "WHERE run_id = ? ORDER BY stage, effect_key",
            (str(run_id),),
        )
        return tuple(self._result(row) for row in rows)

    def reserve_attempt(
        self,
        record: AttemptRecord,
        *,
        request_limit: int | None = None,
        token_limit: int | None = None,
        window_start: str | None = None,
        window_seconds: float = 60.0,
        now: float | None = None,
    ) -> AttemptRecord:
        if record.outcome != "intent":
            raise StorageError("generation attempt reservation must be an intent")
        self._require_enabled()
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                if request_limit is not None and token_limit is not None and window_start:
                    rows = self._fetch_all(
                        "SELECT started_at, reserved_input_tokens, reserved_output_tokens "
                        "FROM workflow_generation_attempt WHERE started_at >= ? "
                        "ORDER BY started_at",
                        (window_start,),
                    )
                    self._check_quota_locked(
                        rows, record, request_limit, token_limit, window_seconds, now
                    )
                previous = self.attempts(record.effect_key)
                if record.attempt_number != len(previous) + 1:
                    raise StorageError("generation attempt is not the next ordinal")
                if previous:
                    last = previous[-1]
                    if (
                        (record.run_id, record.stage) != (last.run_id, last.stage)
                        or (last.outcome, record.retry_reason)
                        not in {("invalid", "repair"), ("rate_limited", "throttle")}
                        or (
                            record.retry_reason == "throttle"
                            and (record.variant, record.request_sha256)
                            != (last.variant, last.request_sha256)
                        )
                    ):
                        raise StorageError("generation retry does not match its predecessor")
                elif record.retry_reason is not None or record.variant != "primary":
                    raise StorageError("generation first attempt must be primary")
                self._connection.execute(
                    "INSERT INTO workflow_generation_attempt (effect_key, attempt_number, "
                    "run_id, stage, variant, retry_reason, request_sha256, "
                    "reserved_input_tokens, reserved_output_tokens, input_token_ceiling, "
                    "started_at, outcome, deadline_at, not_before) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        record.effect_key,
                        record.attempt_number,
                        str(record.run_id),
                        record.stage,
                        record.variant,
                        record.retry_reason,
                        record.request_sha256,
                        record.reserved_input_tokens,
                        record.reserved_output_tokens,
                        record.input_token_ceiling,
                        record.started_at,
                        "intent",
                        record.deadline_at,
                        record.not_before,
                    ),
                )
                self._connection.commit()
                return record
            except BaseException:
                try:
                    self._connection.rollback()
                except sqlite3.Error:
                    pass
                raise
        except ProviderRateLimitedError:
            raise
        except sqlite3.Error:
            raise StorageError("generation attempt could not be reserved") from None

    def _check_quota_locked(
        self,
        rows: list[sqlite3.Row],
        record: AttemptRecord,
        request_limit: int,
        token_limit: int,
        window_seconds: float,
        now: float | None,
    ) -> None:
        """Reject an over-limit reservation without writing an intent.

        The check runs inside the same transaction as the insert, so two writers
        cannot both admit the last slot. When the window is full, report the
        earliest time at which this reservation would fit.
        """

        requests = len(rows) + 1
        tokens = (
            sum(
                int(row["reserved_input_tokens"]) + int(row["reserved_output_tokens"])
                for row in rows
            )
            + record.reserved_input_tokens
            + record.reserved_output_tokens
        )
        if requests <= request_limit and tokens <= token_limit:
            return
        current = time.time() if now is None else now
        for row in rows:
            requests -= 1
            tokens -= int(row["reserved_input_tokens"]) + int(row["reserved_output_tokens"])
            if requests <= request_limit and tokens <= token_limit:
                try:
                    started = datetime.fromisoformat(str(row["started_at"])).timestamp()
                except (ValueError, OSError, OverflowError):
                    raise StorageError("generation attempt timestamp is invalid") from None
                raise ProviderRateLimitedError(max(0.0, started + window_seconds - current))
        raise ProviderRateLimitedError(float(window_seconds))

    def finish_attempt(self, record: AttemptRecord) -> AttemptRecord:
        with self._generation_transaction():
            return self._finish_attempt(record)

    def commit_generation(
        self, attempt: AttemptRecord, cache: GenerationCache, result: GenerationResult
    ) -> None:
        if (
            attempt.outcome != "completed"
            or (attempt.effect_key, attempt.run_id, attempt.stage)
            != (result.effect_key, result.run_id, result.stage)
            or (cache.cache_key, cache.output_sha256) != (result.cache_key, result.output_sha256)
        ):
            raise StorageError("generation success records do not match")
        with self._generation_transaction():
            self._put_cache(cache)
            self._put_result(result)
            self._finish_attempt(attempt)

    @contextmanager
    def _generation_transaction(self) -> Iterator[None]:
        self._require_enabled()
        try:
            with self._connection:
                self._connection.execute("BEGIN IMMEDIATE")
                yield
        except sqlite3.Error:
            raise StorageError("generation records could not be committed") from None

    def _finish_attempt(self, record: AttemptRecord) -> AttemptRecord:
        if record.outcome == "intent":
            raise StorageError("generation attempt has no final outcome")
        existing = self.get_attempt(record.effect_key, record.attempt_number)
        if existing is None:
            raise StorageError("generation attempt is not reserved")
        if existing.outcome != "intent":
            if existing != record:
                raise StorageError("generation attempt is already final")
            return existing
        finalized = replace(
            existing,
            outcome=record.outcome,
            latency_ms=record.latency_ms,
            input_tokens=record.input_tokens,
            output_tokens=record.output_tokens,
            total_tokens=record.total_tokens,
            estimated_cost_usd=record.estimated_cost_usd,
            finished_at=record.finished_at,
            error_code=record.error_code,
            not_before=record.not_before,
        )
        if finalized != record:
            raise StorageError("generation attempt finalization changes its reservation")
        self._connection.execute(
            "UPDATE workflow_generation_attempt SET outcome = ?, latency_ms = ?, "
            "input_tokens = ?, output_tokens = ?, total_tokens = ?, "
            "estimated_cost_usd = ?, finished_at = ?, error_code = ?, "
            "not_before = ? WHERE effect_key = ? AND attempt_number = ?",
            (
                record.outcome,
                record.latency_ms,
                record.input_tokens,
                record.output_tokens,
                record.total_tokens,
                None if record.estimated_cost_usd is None else str(record.estimated_cost_usd),
                record.finished_at,
                record.error_code,
                record.not_before,
                record.effect_key,
                record.attempt_number,
            ),
        )
        return record

    def recent_attempts(self, since: str) -> tuple[AttemptRecord, ...]:
        if not self._enabled:
            return ()
        rows = self._fetch_all(
            _ATTEMPT_COLUMNS + " WHERE started_at >= ? ORDER BY started_at",
            (since,),
        )
        return tuple(self._attempt(row) for row in rows)

    def has_generation_progress(self, run_id: UUID) -> bool:
        if not self._enabled:
            return False
        query = (
            "SELECT 1 FROM workflow_generation_attempt WHERE run_id = :run_id "
            "UNION ALL SELECT 1 FROM workflow_generation_result WHERE run_id = :run_id"
        )
        if self._has_stage_start:
            query += (
                " UNION ALL SELECT 1 FROM workflow_generation_stage_start WHERE run_id = :run_id"
            )
        row = self._fetch(query + " LIMIT 1", {"run_id": str(run_id)})
        return row is not None

    def progress(self, run_id: UUID) -> tuple[GenerationProgress, ...]:
        if not self._enabled:
            return ()
        query = (
            "SELECT stage, COUNT(*) AS attempts, 0 AS results, 0 AS receipts, 0 AS started "
            "FROM workflow_generation_attempt WHERE run_id = :run_id GROUP BY stage "
            "UNION ALL "
            "SELECT stage, 0, COUNT(*), 0, 0 FROM workflow_generation_result "
            "WHERE run_id = :run_id GROUP BY stage "
            "UNION ALL "
            "SELECT stage, 0, 0, COUNT(*), 0 FROM workflow_effect "
            "WHERE run_id = :run_id GROUP BY stage"
        )
        if self._has_stage_start:
            query += (
                " UNION ALL SELECT stage, 0, 0, 0, 1 FROM workflow_generation_stage_start "
                "WHERE run_id = :run_id"
            )
        rows = self._fetch_all(query, {"run_id": str(run_id)})
        merged: dict[str, GenerationProgress] = {}
        for row in rows:
            stage = str(row["stage"])
            current = merged.get(stage, GenerationProgress(run_id=run_id, stage=stage))
            merged[stage] = GenerationProgress(
                run_id=run_id,
                stage=stage,
                attempts=current.attempts + int(row["attempts"]),
                results=current.results + int(row["results"]),
                receipts=current.receipts + int(row["receipts"]),
                started_before_dispatch=current.started_before_dispatch or bool(row["started"]),
            )
        return tuple(merged[stage] for stage in sorted(merged))

    def _require_enabled(self) -> None:
        if not self._enabled:
            raise StorageError("generation storage schema is unsupported")

    def _binding(self, row: sqlite3.Row) -> GenerationBinding:
        try:
            return GenerationBinding(
                run_id=canonical_uuid(str(row["run_id"])),
                generation_mode=str(row["generation_mode"]),  # type: ignore[arg-type]
                source_kind=str(row["source_kind"]),  # type: ignore[arg-type]
                source_sha256=str(row["source_sha256"]),
                policy_fingerprint=str(row["policy_fingerprint"]),
                policy_json=bytes(row["policy_json"]).decode("utf-8"),
                schema_version=int(row["schema_version"]),
            )
        except (InvalidDataError, ValueError):
            raise StorageError("generation binding is corrupt") from None

    def _metric_columns(self) -> str:
        if self._has_metrics:
            return "cache_lookup_ms, elapsed_ms"
        return "NULL AS cache_lookup_ms, NULL AS elapsed_ms"

    def _result(self, row: sqlite3.Row) -> GenerationResult:
        try:
            artifact = row["artifact_id"]
            revision = row["revision_id"]
            return GenerationResult(
                effect_key=str(row["effect_key"]),
                run_id=canonical_uuid(str(row["run_id"])),
                stage=cast(Stage, str(row["stage"])),
                cache_key=str(row["cache_key"]),
                output_sha256=str(row["output_sha256"]),
                artifact_id=None if artifact is None else canonical_uuid(str(artifact)),
                revision_id=None if revision is None else canonical_uuid(str(revision)),
                cache_lookup_ms=_optional_int(row["cache_lookup_ms"]),
                elapsed_ms=_optional_int(row["elapsed_ms"]),
            )
        except (InvalidDataError, ValueError):
            raise StorageError("generation result is corrupt") from None

    def _attempt(self, row: sqlite3.Row) -> AttemptRecord:
        try:
            cost = row["estimated_cost_usd"]
            return AttemptRecord(
                effect_key=str(row["effect_key"]),
                attempt_number=int(row["attempt_number"]),
                run_id=canonical_uuid(str(row["run_id"])),
                stage=cast(Stage, str(row["stage"])),
                variant=str(row["variant"]),  # type: ignore[arg-type]
                retry_reason=cast(RetryReason | None, row["retry_reason"]),
                request_sha256=str(row["request_sha256"]),
                reserved_input_tokens=int(row["reserved_input_tokens"]),
                reserved_output_tokens=int(row["reserved_output_tokens"]),
                started_at=str(row["started_at"]),
                outcome=str(row["outcome"]),
                deadline_at=_optional_str(row["deadline_at"]),
                not_before=_optional_str(row["not_before"]),
                latency_ms=_optional_int(row["latency_ms"]),
                input_tokens=_optional_int(row["input_tokens"]),
                output_tokens=_optional_int(row["output_tokens"]),
                total_tokens=_optional_int(row["total_tokens"]),
                estimated_cost_usd=None if cost is None else Decimal(str(cost)),
                finished_at=_optional_str(row["finished_at"]),
                error_code=_optional_str(row["error_code"]),
                input_token_ceiling=_optional_int(row["input_token_ceiling"]),
            )
        except (InvalidDataError, ValueError, InvalidOperation):
            raise StorageError("generation attempt is corrupt") from None

    def _fetch(
        self,
        statement: str,
        parameters: tuple[object, ...] | dict[str, object],
    ) -> sqlite3.Row | None:
        try:
            return cast(
                sqlite3.Row | None,
                self._connection.execute(statement, parameters).fetchone(),
            )
        except sqlite3.Error:
            raise StorageError("generation storage could not be read") from None

    def _fetch_all(
        self,
        statement: str,
        parameters: tuple[object, ...] | dict[str, object],
    ) -> list[sqlite3.Row]:
        try:
            return list(self._connection.execute(statement, parameters).fetchall())
        except sqlite3.Error:
            raise StorageError("generation storage could not be read") from None


_ATTEMPT_COLUMNS = (
    "SELECT effect_key, attempt_number, run_id, stage, variant, retry_reason, "
    "request_sha256, reserved_input_tokens, reserved_output_tokens, "
    "input_token_ceiling, started_at, outcome, deadline_at, not_before, "
    "latency_ms, input_tokens, output_tokens, total_tokens, estimated_cost_usd, "
    "finished_at, error_code "
    "FROM workflow_generation_attempt"
)


def _optional_str(value: object) -> str | None:
    return None if value is None else str(value)


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is int:
        return value
    if isinstance(value, (str, bytes)):
        return int(value)
    raise StorageError("generation attempt metric is invalid")


@dataclass(frozen=True, slots=True)
class WorkflowSession:
    run_store: _RunStore
    effect_store: _EffectStore
    generation_store: _GenerationStore
    checkpointer: Any
    state: WorkflowStorageState


def _request_payload(request: StartWorkflow) -> dict[str, object]:
    payload: dict[str, object] = {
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
    if request.generation_mode != "offline":
        payload["schema_version"] = _RUN_SCHEMA_VERSION_STRUCTURED
        payload["generation_mode"] = request.generation_mode
    return payload


def _decode_request(data: bytes) -> StartWorkflow:
    payload = decode_payload(data)
    version = payload.get("schema_version")
    if version not in (_RUN_SCHEMA_VERSION, _RUN_SCHEMA_VERSION_STRUCTURED):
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
            generation_mode=(
                "offline" if version == _RUN_SCHEMA_VERSION else payload["generation_mode"]  # type: ignore[arg-type]
            ),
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
    def open(self, *, initialize: bool, migrate: bool = False) -> Iterator[WorkflowSession]:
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

            effects_schema_version = STORAGE_SCHEMA_VERSION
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
                    effects_schema_version = _validate_effects_schema(effects)

            assert effects is not None
            registry_empty = _registry_count(effects) == 0
            checkpoint_present = checkpoints_size is not None and checkpoints_size > 0

            if checkpoint_present:
                _validate_checkpoint_identity(self._paths.checkpoints)
                checkpoints = _connect(self._paths.checkpoints)
            else:
                if _has_any_progress(effects, effects_schema_version):
                    raise StorageError("workflow effects exist without checkpoint progress")
                if initialize:
                    checkpoints = _connect(self._paths.checkpoints)
                    checkpoints.execute(f"PRAGMA application_id = {_CHECKPOINT_APPLICATION_ID}")
                elif registry_empty:
                    raise NotFoundError("workflow run not found")

            if migrate:
                effects_schema_version = _migrate_effects(effects, effects_schema_version)
            saver = None if checkpoints is None else self._checkpointer_factory(checkpoints)
            session = WorkflowSession(
                run_store=_RunStore(effects),
                effect_store=_EffectStore(effects),
                generation_store=_GenerationStore(
                    effects,
                    enabled=effects_schema_version >= GENERATION_LEDGER_STORAGE_VERSION,
                    has_stage_start=effects_schema_version >= GENERATION_STAGE_STORAGE_VERSION,
                    has_metrics=effects_schema_version >= GENERATION_METRICS_STORAGE_VERSION,
                ),
                checkpointer=saver,
                state=WorkflowStorageState(
                    has_effects=True,
                    has_checkpoints=checkpoint_present,
                    registry_empty=registry_empty,
                    effects_schema_version=effects_schema_version,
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
