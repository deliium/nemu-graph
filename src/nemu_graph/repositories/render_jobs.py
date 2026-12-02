"""Versioned, additive SQLite journal for durable render drafts.

The ledger shares the project's ``.nemu/state.sqlite3`` file but never alters the
project revision schema, LangGraph persistence or existing keys. Both render
tables are absent in a legacy project; they appear together on the first
explicit render start.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import cast
from uuid import UUID

from nemu_graph.domain.render_drafts import (
    RENDER_SCHEMA_VERSION,
    RenderJobState,
    RenderJobV1,
    RenderParametersV1,
    RenderProvenanceV1,
    RenderReferenceV1,
    RenderTargetKind,
    canonical_bytes,
    state_rank,
)
from nemu_graph.errors import (
    InvalidDataError,
    NotFoundError,
    StorageError,
    WorkflowConflictError,
)
from nemu_graph.repositories.workspace import Workspace, owned_path

_SCHEMA_TABLE = "render_schema"
_JOBS_TABLE = "render_jobs"
_SCHEMA_SQL = (
    f"CREATE TABLE {_SCHEMA_TABLE} ("
    "singleton INTEGER NOT NULL PRIMARY KEY CHECK (singleton = 1),"
    "version INTEGER NOT NULL)"
)
_JOBS_SQL = (
    f"CREATE TABLE {_JOBS_TABLE} ("
    "draft_id TEXT NOT NULL PRIMARY KEY,"
    "prompt_id TEXT NOT NULL UNIQUE,"
    "parent_draft_id TEXT,"
    "project_id TEXT NOT NULL,"
    "target_kind TEXT NOT NULL,"
    "target_key TEXT NOT NULL,"
    "parameters TEXT NOT NULL,"
    "reference_pins TEXT NOT NULL,"
    "selector_fingerprint TEXT NOT NULL,"
    "request_fingerprint TEXT NOT NULL,"
    "provenance TEXT NOT NULL,"
    "expected_head TEXT,"
    "endpoint_digest TEXT NOT NULL,"
    "workflow_sha256 TEXT,"
    "state TEXT NOT NULL,"
    "revision INTEGER NOT NULL,"
    "cancel_requested INTEGER NOT NULL,"
    "cancel_acknowledged INTEGER NOT NULL,"
    "cancellation_outcome TEXT,"
    "last_code TEXT,"
    "manifest_id TEXT,"
    "media_sha256 TEXT)"
)
_JOB_COLUMNS = (
    "draft_id",
    "prompt_id",
    "parent_draft_id",
    "project_id",
    "target_kind",
    "target_key",
    "parameters",
    "reference_pins",
    "selector_fingerprint",
    "request_fingerprint",
    "provenance",
    "expected_head",
    "endpoint_digest",
    "workflow_sha256",
    "state",
    "revision",
    "cancel_requested",
    "cancel_acknowledged",
    "cancellation_outcome",
    "last_code",
    "manifest_id",
    "media_sha256",
)


def _uuid(value: object) -> UUID:
    try:
        return UUID(str(value))
    except (ValueError, AttributeError):
        raise StorageError("render journal identifier is corrupt") from None


def _optional_uuid(value: object) -> UUID | None:
    return None if value is None else _uuid(value)


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise StorageError("render journal text is corrupt")
    return value


class SQLiteRenderJobStore:
    """Durable render-only draft rows beside the verified project database."""

    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace
        descriptor = workspace.descriptor()
        self._project_id = descriptor.project_id
        self._database_path = owned_path(workspace.root, ".nemu/state.sqlite3")

    @property
    def database_path(self) -> Path:
        return self._database_path

    def _connect(self, *, write: bool) -> sqlite3.Connection:
        try:
            status = self._database_path.stat()
        except FileNotFoundError:
            raise NotFoundError("publication state not found") from None
        except OSError:
            raise StorageError("publication state could not be inspected") from None
        if not status.st_size:
            raise StorageError("publication state is corrupt")
        try:
            mode = "rw" if write else "ro"
            connection = sqlite3.connect(
                f"{self._database_path.as_uri()}?mode={mode}",
                uri=True,
                isolation_level=None,
                timeout=5,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout = 5000")
            version = connection.execute("PRAGMA user_version").fetchone()
            row = connection.execute(
                "SELECT project_id FROM project WHERE singleton = 1"
            ).fetchone()
        except sqlite3.Error:
            raise StorageError("render journal could not be opened") from None
        if version is None or int(version[0]) != 1:
            connection.close()
            raise StorageError("database schema version is unsupported")
        if row is None or str(row[0]) != str(self._project_id):
            connection.close()
            raise InvalidDataError("database project id does not match descriptor")
        return connection

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect(write=True)
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.execute("COMMIT")
        except Exception:
            connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    def _tables(self, connection: sqlite3.Connection) -> tuple[bool, bool]:
        rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN (?,?)",
            (_SCHEMA_TABLE, _JOBS_TABLE),
        ).fetchall()
        names = {str(row[0]) for row in rows}
        return _SCHEMA_TABLE in names, _JOBS_TABLE in names

    def _validate_schema(self, connection: sqlite3.Connection) -> None:
        schema, jobs = self._tables(connection)
        if not schema and not jobs:
            return
        if schema != jobs:
            raise StorageError("render journal tables are incomplete")
        row = connection.execute(
            f"SELECT version FROM {_SCHEMA_TABLE} WHERE singleton = 1"
        ).fetchone()
        if row is None or int(row[0]) != RENDER_SCHEMA_VERSION:
            raise StorageError("render journal version is unsupported")
        actual = tuple(
            str(item[1]) for item in connection.execute(f"PRAGMA table_info({_JOBS_TABLE})")
        )
        if actual != _JOB_COLUMNS:
            raise StorageError("render journal table has an invalid shape")

    def _initialize(self, connection: sqlite3.Connection) -> None:
        schema, jobs = self._tables(connection)
        if schema or jobs:
            self._validate_schema(connection)
            return
        connection.execute(_SCHEMA_SQL)
        connection.execute(_JOBS_SQL)
        connection.execute(
            f"INSERT INTO {_SCHEMA_TABLE} (singleton, version) VALUES (1, ?)",
            (RENDER_SCHEMA_VERSION,),
        )

    def _row(self, connection: sqlite3.Connection, draft_id: UUID) -> sqlite3.Row | None:
        return cast(
            sqlite3.Row | None,
            connection.execute(
                f"SELECT * FROM {_JOBS_TABLE} WHERE draft_id = ?", (str(draft_id),)
            ).fetchone(),
        )

    def _decode(self, row: sqlite3.Row) -> RenderJobV1:
        try:
            provenance_data = row["provenance"]
            if not isinstance(provenance_data, str):
                raise StorageError("render provenance is corrupt")
            provenance = RenderProvenanceV1.model_validate_json(provenance_data)
            parameters = RenderParametersV1.model_validate_json(str(row["parameters"]))
            references_data = json.loads(str(row["reference_pins"]))
            references = tuple(RenderReferenceV1.model_validate(item) for item in references_data)
            return RenderJobV1(
                draft_id=_uuid(row["draft_id"]),
                prompt_id=_uuid(row["prompt_id"]),
                parent_draft_id=_optional_uuid(row["parent_draft_id"]),
                project_id=_uuid(row["project_id"]),
                target_kind=cast(RenderTargetKind, str(row["target_kind"])),
                target_key=str(row["target_key"]),
                parameters=parameters,
                references=references,
                selector_fingerprint=str(row["selector_fingerprint"]),
                request_fingerprint=str(row["request_fingerprint"]),
                provenance=provenance,
                expected_head=_optional_uuid(row["expected_head"]),
                endpoint_digest=str(row["endpoint_digest"]),
                workflow_sha256=_optional_text(row["workflow_sha256"]),
                state=cast(RenderJobState, str(row["state"])),
                revision=int(row["revision"]),
                cancel_requested=bool(row["cancel_requested"]),
                cancel_acknowledged=bool(row["cancel_acknowledged"]),
                cancellation_outcome=_optional_text(row["cancellation_outcome"]),
                last_code=_optional_text(row["last_code"]),
                manifest_id=_optional_text(row["manifest_id"]),
                media_sha256=_optional_text(row["media_sha256"]),
            )
        except (ValueError, KeyError):
            raise StorageError("render journal row is corrupt") from None

    def get(self, draft_id: UUID) -> RenderJobV1 | None:
        connection = self._connect(write=False)
        try:
            self._validate_schema(connection)
            schema, _jobs = self._tables(connection)
            if not schema:
                return None
            row = self._row(connection, draft_id)
            return None if row is None else self._decode(row)
        except sqlite3.Error:
            raise StorageError("render journal could not be read") from None
        finally:
            connection.close()

    def list_published_for_panel(self, project_id: UUID, panel_id: UUID) -> tuple[RenderJobV1, ...]:
        """List sealed panel drafts by exact logical target suffix."""

        connection = self._connect(write=False)
        try:
            self._validate_schema(connection)
            schema, _jobs = self._tables(connection)
            if not schema:
                return ()
            rows = connection.execute(
                f"SELECT * FROM {_JOBS_TABLE} WHERE project_id = ? "
                "AND target_kind = 'panel' AND state = 'published' "
                "AND target_key LIKE ? ORDER BY draft_id",
                (str(project_id), f"%:{panel_id}"),
            ).fetchall()
            return tuple(self._decode(row) for row in rows)
        except sqlite3.Error:
            raise StorageError("render journal could not be read") from None
        finally:
            connection.close()

    def reserve(
        self,
        *,
        draft_id: UUID,
        prompt_id: UUID,
        parent_draft_id: UUID | None,
        selector_fingerprint: str,
        request_fingerprint: str,
        provenance: RenderProvenanceV1,
        parameters: RenderParametersV1,
        references: tuple[RenderReferenceV1, ...],
        endpoint_digest: str,
    ) -> tuple[RenderJobV1, bool]:
        with self._write() as connection:
            self._initialize(connection)
            existing = self._row(connection, draft_id)
            if existing is not None:
                job = self._decode(existing)
                if (job.selector_fingerprint, job.parent_draft_id) != (
                    selector_fingerprint,
                    parent_draft_id,
                ):
                    raise WorkflowConflictError("render draft selectors conflict")
                if job.request_fingerprint != request_fingerprint:
                    raise WorkflowConflictError("render draft request conflicts")
                return job, False
            if parent_draft_id is not None:
                self._verify_parent(connection, parent_draft_id, provenance)
            row = connection.execute(
                "SELECT head_revision_id FROM project WHERE singleton = 1"
            ).fetchone()
            expected_head = None if row is None else _optional_uuid(row[0])
            connection.execute(
                f"INSERT INTO {_JOBS_TABLE} VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    str(draft_id),
                    str(prompt_id),
                    None if parent_draft_id is None else str(parent_draft_id),
                    str(provenance.project_id),
                    provenance.target_kind,
                    provenance.logical_target,
                    canonical_bytes(parameters).decode("utf-8"),
                    json.dumps(
                        [item.model_dump(mode="json") for item in references],
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                    selector_fingerprint,
                    request_fingerprint,
                    canonical_bytes(provenance).decode("utf-8"),
                    None if expected_head is None else str(expected_head),
                    endpoint_digest,
                    None,
                    "prepared",
                    0,
                    0,
                    0,
                    None,
                    None,
                    None,
                    None,
                ),
            )
            created_row = self._row(connection, draft_id)
            assert created_row is not None
            return self._decode(created_row), True

    def _verify_parent(
        self,
        connection: sqlite3.Connection,
        parent_draft_id: UUID,
        provenance: RenderProvenanceV1,
    ) -> None:
        row = self._row(connection, parent_draft_id)
        if row is None:
            raise WorkflowConflictError("render parent draft does not exist")
        parent = self._decode(row)
        if parent.state != "published":
            raise WorkflowConflictError("render parent draft is not published")
        if parent.provenance.project_id != provenance.project_id:
            raise WorkflowConflictError("render parent draft belongs to another project")
        if parent.provenance.target_kind != provenance.target_kind:
            raise WorkflowConflictError("render parent draft targets another kind")
        expected_key = provenance.logical_target
        if parent.target_key != expected_key:
            raise WorkflowConflictError("render parent draft targets another artifact")

    def _cas(
        self,
        connection: sqlite3.Connection,
        job: RenderJobV1,
        values: dict[str, object],
        *,
        to_state: str,
    ) -> RenderJobV1:
        assignments = ", ".join(f"{key} = ?" for key in values)
        parameters = [*values.values(), str(job.draft_id), job.revision, job.state]
        cursor = connection.execute(
            f"UPDATE {_JOBS_TABLE} SET {assignments}, revision = revision + 1 "
            "WHERE draft_id = ? AND revision = ? AND state = ?",
            parameters,
        )
        if cursor.rowcount != 1:
            latest_row = self._row(connection, job.draft_id)
            if latest_row is None:
                raise StorageError("render journal row disappeared")
            latest = self._decode(latest_row)
            if latest.state != job.state and state_rank(latest.state) >= state_rank(to_state):
                return latest
            raise WorkflowConflictError("render journal transition lost a race")
        updated = self._row(connection, job.draft_id)
        assert updated is not None
        return self._decode(updated)

    def claim_dispatch(
        self,
        draft_id: UUID,
        *,
        expected_revision: int,
        workflow_sha256: str,
    ) -> RenderJobV1 | None:
        """Claim the one dispatch slot, or return ``None`` to a losing caller.

        A concurrent caller that finds the row already ``dispatching`` with the
        same bound workflow must not submit; ``None`` tells the coordinator to
        observe the existing claim instead.
        """

        with self._write() as connection:
            self._validate_schema(connection)
            row = self._row(connection, draft_id)
            if row is None:
                raise NotFoundError("render draft not found")
            job = self._decode(row)
            if job.cancel_requested:
                return self._cas(
                    connection,
                    job,
                    {"state": "cancelled", "last_code": "render_cancelled"},
                    to_state="cancelled",
                )
            if job.state == "dispatching":
                if job.workflow_sha256 != workflow_sha256:
                    raise WorkflowConflictError("render dispatch digest conflicts")
                return None
            if job.state != "prepared" or job.revision != expected_revision:
                raise WorkflowConflictError("render draft is not claimable")
            return self._cas(
                connection,
                job,
                {"state": "dispatching", "workflow_sha256": workflow_sha256},
                to_state="dispatching",
            )

    def record_observation(
        self,
        draft_id: UUID,
        *,
        expected_revision: int,
        state: str,
        last_code: str | None = None,
    ) -> RenderJobV1:
        with self._write() as connection:
            self._validate_schema(connection)
            row = self._row(connection, draft_id)
            if row is None:
                raise NotFoundError("render draft not found")
            job = self._decode(row)
            if job.state in {"published", "stale", "failed", "cancelled"}:
                return job
            if state_rank(state) < state_rank(job.state):
                return job
            if job.revision != expected_revision and state_rank(state) == state_rank(job.state):
                raise WorkflowConflictError("render observation is stale")
            values: dict[str, object] = {"state": state}
            if last_code is not None:
                values["last_code"] = last_code
            if job.cancel_requested and state in {"failed", "cancelled", "published"}:
                values["state"] = "cancelled"
                values["last_code"] = "render_cancel_acknowledged"
            return self._cas(connection, job, values, to_state=str(values["state"]))

    def request_cancel(self, draft_id: UUID) -> RenderJobV1:
        with self._write() as connection:
            self._validate_schema(connection)
            row = self._row(connection, draft_id)
            if row is None:
                raise NotFoundError("render draft not found")
            job = self._decode(row)
            if job.cancel_requested:
                return job
            if job.state == "prepared":
                return self._cas(
                    connection,
                    job,
                    {
                        "state": "cancelled",
                        "cancel_requested": 1,
                        "last_code": "render_cancelled",
                    },
                    to_state="cancelled",
                )
            if job.state in {"published", "stale", "failed", "cancelled"}:
                return job
            return self._cas(
                connection,
                job,
                {"cancel_requested": 1},
                to_state=job.state,
            )

    def acknowledge_cancel(self, draft_id: UUID, *, outcome: str) -> RenderJobV1:
        with self._write() as connection:
            self._validate_schema(connection)
            row = self._row(connection, draft_id)
            if row is None:
                raise NotFoundError("render draft not found")
            job = self._decode(row)
            if not job.cancel_requested:
                raise WorkflowConflictError("render cancellation was not requested")
            if job.cancel_acknowledged:
                return job
            return self._cas(
                connection,
                job,
                {
                    "cancel_acknowledged": 1,
                    "cancellation_outcome": outcome,
                },
                to_state=job.state,
            )

    def publish(
        self,
        draft_id: UUID,
        *,
        expected_revision: int,
        manifest_id: str,
        media_sha256: str,
        expected_head: UUID | None,
    ) -> RenderJobV1:
        with self._write() as connection:
            self._validate_schema(connection)
            row = self._row(connection, draft_id)
            if row is None:
                raise NotFoundError("render draft not found")
            job = self._decode(row)
            if job.state == "published":
                return job
            if job.cancel_requested:
                return self._cas(
                    connection,
                    job,
                    {"state": "cancelled", "last_code": "render_cancelled"},
                    to_state="cancelled",
                )
            if job.state != "output_ready" or job.revision != expected_revision:
                raise WorkflowConflictError("render draft is not publishable")
            head_row = connection.execute(
                "SELECT head_revision_id FROM project WHERE singleton = 1"
            ).fetchone()
            head = None if head_row is None else _optional_uuid(head_row[0])
            if head != expected_head:
                return self._cas(
                    connection,
                    job,
                    {"state": "stale", "last_code": "render_stale"},
                    to_state="stale",
                )
            return self._cas(
                connection,
                job,
                {
                    "state": "published",
                    "manifest_id": manifest_id,
                    "media_sha256": media_sha256,
                },
                to_state="published",
            )


def selector_fingerprint_target_key(provenance: RenderProvenanceV1) -> str:
    """Rebuild the stable logical target key from stored provenance."""

    return provenance.logical_target


__all__ = ["SQLiteRenderJobStore"]
