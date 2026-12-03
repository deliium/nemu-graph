"""Versioned SQLite review ledger and immutable candidate storage.

The ledger is additive inside an existing ``.nemu/state.sqlite3`` project
database. All acceptance decisions use one ``BEGIN IMMEDIATE`` transaction so a
creative-head writer and a review writer cannot both win the same parent.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import stat
from collections.abc import Mapping
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast
from uuid import UUID

from pydantic import TypeAdapter

from nemu_graph.domain.incremental_review import (
    AcceptedRevisionV1,
    AttemptRecordV1,
    CandidateManifestV1,
    DecisionRecordV1,
    GenerationRequirementV1,
    ReviewRenderOptionsV1,
    ReviewRunRecordV1,
    ReviewTargetV1,
    RevisionDecisionV1,
    RevisionEditV1,
    RevisionReviewStartV1,
    RoundRecordV1,
    StageReceiptV1,
    canonical_review_bytes,
    normalized_intent_digest,
    review_digest,
)
from nemu_graph.errors import (
    InvalidDataError,
    NotFoundError,
    RetryExhaustedError,
    StorageError,
    WorkflowConflictError,
)
from nemu_graph.repositories.workspace import Workspace, owned_path, publish_exclusive

_LOGGER = logging.getLogger("nemu_graph.repositories.revision_reviews")

REVIEW_SCHEMA_VERSION = 1
_CANDIDATES = ".nemu/revision-review/candidates"
_MEMBERS = ".nemu/revision-review/members"
_MAX_MEMBER_BYTES = 64 * 1024 * 1024

_SCHEMA = (
    """
    CREATE TABLE revision_review_schema (
        singleton INTEGER NOT NULL PRIMARY KEY CHECK (singleton = 1),
        version INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE revision_review_run (
        run_id TEXT NOT NULL PRIMARY KEY,
        project_id TEXT NOT NULL,
        chapter_id TEXT NOT NULL,
        request_digest TEXT NOT NULL,
        requester_id TEXT NOT NULL,
        target_json TEXT NOT NULL,
        creative_head TEXT NOT NULL,
        accepted_parent TEXT,
        baseline_kind TEXT NOT NULL,
        baseline_digest TEXT,
        retry_budget INTEGER NOT NULL,
        render_json TEXT,
        status TEXT NOT NULL,
        interrupt_id TEXT,
        interrupt_kind TEXT,
        error_code TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE revision_review_round (
        run_id TEXT NOT NULL,
        round_index INTEGER NOT NULL,
        review_id TEXT NOT NULL,
        candidate_id TEXT NOT NULL,
        candidate_digest TEXT NOT NULL,
        status TEXT NOT NULL,
        materialization_parent TEXT,
        accepted_parent TEXT,
        created_at TEXT NOT NULL,
        PRIMARY KEY (run_id, round_index)
    )
    """,
    """
    CREATE TABLE revision_review_decision (
        decision_id TEXT NOT NULL PRIMARY KEY,
        run_id TEXT NOT NULL,
        round_index INTEGER NOT NULL,
        command_digest TEXT NOT NULL,
        actor_id TEXT NOT NULL,
        intent_digest TEXT NOT NULL,
        expected_head TEXT NOT NULL,
        expected_parent TEXT,
        candidate_id TEXT NOT NULL,
        candidate_digest TEXT NOT NULL,
        action TEXT NOT NULL,
        outcome TEXT,
        interrupt_id TEXT,
        intent_json TEXT,
        created_at TEXT NOT NULL,
        UNIQUE (run_id, round_index)
    )
    """,
    """
    CREATE TABLE revision_review_stage (
        run_id TEXT NOT NULL,
        round_index INTEGER NOT NULL,
        node_stage TEXT NOT NULL,
        node_scope TEXT NOT NULL,
        content_key TEXT NOT NULL,
        artifact_id TEXT NOT NULL,
        digest TEXT NOT NULL,
        disposition TEXT NOT NULL,
        PRIMARY KEY (run_id, round_index, node_stage, node_scope)
    )
    """,
    """
    CREATE TABLE revision_review_attempt (
        run_id TEXT NOT NULL,
        round_index INTEGER NOT NULL,
        effect_key TEXT NOT NULL,
        ordinal INTEGER NOT NULL,
        stage TEXT NOT NULL,
        node_scope TEXT NOT NULL,
        state TEXT NOT NULL,
        credit_consumed INTEGER NOT NULL,
        input_tokens INTEGER,
        output_tokens INTEGER,
        latency_ms INTEGER,
        error_code TEXT,
        created_at TEXT NOT NULL,
        PRIMARY KEY (run_id, round_index, effect_key, ordinal)
    )
    """,
    """
    CREATE TABLE revision_review_accepted (
        chapter_id TEXT NOT NULL PRIMARY KEY,
        revision_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        round_index INTEGER NOT NULL,
        manifest_digest TEXT NOT NULL,
        accepted_parent TEXT,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE revision_review_generation (
        requirement_id TEXT NOT NULL PRIMARY KEY,
        run_id TEXT NOT NULL,
        round_index INTEGER NOT NULL,
        effect_key TEXT NOT NULL,
        panel_scope TEXT NOT NULL,
        draft_id TEXT NOT NULL,
        binding TEXT NOT NULL,
        status TEXT NOT NULL,
        media_digest TEXT,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS revision_review_policy (
        run_id TEXT NOT NULL PRIMARY KEY,
        policy TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
)

_REVIEW_TABLES = (
    "revision_review_schema",
    "revision_review_run",
    "revision_review_round",
    "revision_review_decision",
    "revision_review_stage",
    "revision_review_attempt",
    "revision_review_accepted",
    "revision_review_generation",
    "revision_review_policy",
)

_RUN_STATUSES = frozenset({"running", "interrupted", "completed", "rejected", "failed"})
_ROUND_STATUSES = frozenset({"prepared", "reviewing", "approved", "rejected", "superseded"})


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(payload: dict[str, object]) -> bytes:
    text = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return (text + "\n").encode("utf-8")


def _uuid(value: object) -> UUID:
    try:
        return UUID(str(value))
    except (ValueError, TypeError):
        raise StorageError("review ledger identifier is invalid") from None


def _uuid_or_none(value: object) -> UUID | None:
    return None if value is None else _uuid(value)


def _edit_from_json(value: object) -> RevisionEditV1 | None:
    if value is None:
        return None
    adapter: TypeAdapter[RevisionEditV1] = TypeAdapter(RevisionEditV1)  # type: ignore[arg-type]
    try:
        return adapter.validate_json(str(value))
    except ValueError:
        raise StorageError("review decision intent is invalid") from None


class RevisionReviewRepository:
    """Durable review, candidate, retry, and acceptance state."""

    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace
        self._database_path = owned_path(workspace.root, ".nemu/state.sqlite3")

    @property
    def database_path(self) -> Path:
        return self._database_path

    def _connect(self, *, write: bool) -> sqlite3.Connection:
        if not self._database_path.exists():
            raise NotFoundError("review storage not found")
        try:
            connection = sqlite3.connect(
                self._database_path,
                isolation_level=None,
                timeout=5,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
        except sqlite3.Error:
            raise StorageError("review storage could not be opened") from None
        if not write:
            connection.execute("PRAGMA query_only = ON")
        return connection

    def _schema_version(self, connection: sqlite3.Connection) -> int | None:
        try:
            row = connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name = 'revision_review_schema'"
            ).fetchone()
            if row is None:
                return None
            version_row = connection.execute(
                "SELECT version FROM revision_review_schema WHERE singleton = 1"
            ).fetchone()
        except sqlite3.Error:
            raise StorageError("review storage could not be inspected") from None
        if version_row is None:
            raise StorageError("review ledger schema is invalid")
        version = int(version_row[0])
        if version != REVIEW_SCHEMA_VERSION:
            raise StorageError("review ledger schema version is unsupported")
        return version

    def schema_version(self) -> int | None:
        with closing(self._connect(write=False)) as connection:
            return self._schema_version(connection)

    def has_progress(self) -> bool:
        with closing(self._connect(write=False)) as connection:
            if self._schema_version(connection) is None:
                return False
            for table in _REVIEW_TABLES[1:]:
                row = connection.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
                if row is not None:
                    return True
        return False

    def run_ids(self) -> tuple[UUID, ...]:
        """List registered review run identifiers without touching checkpoints."""

        try:
            connection = self._connect(write=False)
        except NotFoundError:
            return ()
        with closing(connection) as open_connection:
            if self._schema_version(open_connection) is None:
                return ()
            try:
                rows = open_connection.execute(
                    "SELECT run_id FROM revision_review_run ORDER BY run_id"
                ).fetchall()
            except sqlite3.Error:
                raise StorageError("review runs could not be read") from None
        identifiers: list[UUID] = []
        for row in rows:
            identifier = _uuid_or_none(row[0])
            if identifier is None:
                raise StorageError("review run identifier is corrupt")
            identifiers.append(identifier)
        return tuple(identifiers)

    def initialize(self) -> None:
        """Create additive review tables under an existing project database."""

        connection = self._connect(write=True)
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                version_row = connection.execute("PRAGMA user_version").fetchone()
                if version_row is None or int(version_row[0]) != 1:
                    raise StorageError("publication state version is unsupported")
                current = self._schema_version(connection)
                if current is None:
                    for statement in _SCHEMA:
                        connection.execute(statement)
                    connection.execute(
                        "INSERT INTO revision_review_schema (singleton, version) VALUES (1, ?)",
                        (REVIEW_SCHEMA_VERSION,),
                    )
                else:
                    connection.execute(
                        "CREATE TABLE IF NOT EXISTS revision_review_policy ("
                        "run_id TEXT NOT NULL PRIMARY KEY, "
                        "policy TEXT NOT NULL, "
                        "updated_at TEXT NOT NULL)"
                    )
                    columns = {
                        str(row[1])
                        for row in connection.execute(
                            "PRAGMA table_info(revision_review_attempt)"
                        ).fetchall()
                    }
                    if "latency_ms" not in columns:
                        connection.execute(
                            "ALTER TABLE revision_review_attempt ADD COLUMN latency_ms INTEGER"
                        )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        except sqlite3.Error:
            raise StorageError("review ledger initialization failed") from None
        finally:
            connection.close()

    def register_run(self, start: RevisionReviewStartV1) -> ReviewRunRecordV1:
        self.initialize()
        request_digest = review_digest(start)
        connection = self._connect(write=True)
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM revision_review_run WHERE run_id = ?",
                    (str(start.run_id),),
                ).fetchone()
                if row is not None:
                    if str(row["request_digest"]) != request_digest:
                        raise WorkflowConflictError("review run request conflicts")
                    connection.rollback()
                    return self._run_from_row(row)
                if connection.execute(
                    "SELECT 1 FROM revision_review_run WHERE project_id = ? "
                    "AND chapter_id = ? AND creative_head = ? AND status IN "
                    "('running','interrupted')",
                    (
                        str(start.project_id),
                        str(start.chapter_id),
                        str(start.expected_creative_head),
                    ),
                ).fetchone():
                    # Multiple active runs are legal, but not for the same target.
                    target_json = json.dumps(start.target.model_dump(mode="json"), sort_keys=True)
                    conflicting = connection.execute(
                        "SELECT target_json FROM revision_review_run WHERE project_id = ? "
                        "AND chapter_id = ? AND creative_head = ? AND status IN "
                        "('running','interrupted')",
                        (
                            str(start.project_id),
                            str(start.chapter_id),
                            str(start.expected_creative_head),
                        ),
                    ).fetchone()
                    if conflicting is not None and str(conflicting[0]) == target_json:
                        raise WorkflowConflictError("review target is already active")
                now = _now()
                connection.execute(
                    "INSERT INTO revision_review_run (run_id, project_id, chapter_id, "
                    "request_digest, requester_id, target_json, creative_head, accepted_parent, "
                    "baseline_kind, retry_budget, render_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', ?, ?)",
                    (
                        str(start.run_id),
                        str(start.project_id),
                        str(start.chapter_id),
                        request_digest,
                        str(start.requester_id),
                        json.dumps(start.target.model_dump(mode="json"), sort_keys=True),
                        str(start.expected_creative_head),
                        None
                        if start.accepted_incremental_revision_id is None
                        else str(start.accepted_incremental_revision_id),
                        start.baseline.kind,
                        start.retry_budget,
                        None
                        if start.render is None
                        else json.dumps(start.render.model_dump(mode="json"), sort_keys=True),
                        now,
                        now,
                    ),
                )
                connection.commit()
            except sqlite3.IntegrityError:
                connection.rollback()
                raise WorkflowConflictError("review run conflicts with existing state") from None
            except BaseException:
                connection.rollback()
                raise
            row = connection.execute(
                "SELECT * FROM revision_review_run WHERE run_id = ?",
                (str(start.run_id),),
            ).fetchone()
        except sqlite3.Error:
            raise StorageError("review run could not be registered") from None
        finally:
            connection.close()
        if row is None:
            raise StorageError("review run registration is missing")
        _LOGGER.info(
            "review run registered",
            extra={
                "event": "revision_review_started",
                "run_id": str(start.run_id),
                "status": "running",
            },
        )
        return self._run_from_row(row)

    def set_policy(self, run_id: UUID, policy: str) -> str:
        """Persist one review's render policy additively; never rewrite a digest."""

        self.initialize()
        with closing(self._connect(write=True)) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT policy FROM revision_review_policy WHERE run_id = ?",
                    (str(run_id),),
                ).fetchone()
                if row is not None and str(row[0]) != policy:
                    raise WorkflowConflictError("review render policy conflicts")
                if row is None:
                    connection.execute(
                        "INSERT INTO revision_review_policy (run_id, policy, updated_at) "
                        "VALUES (?, ?, ?)",
                        (str(run_id), policy, _now()),
                    )
                connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("review render policy could not be stored") from None
            except BaseException:
                connection.rollback()
                raise
        return policy

    def get_policy(self, run_id: UUID) -> str | None:
        try:
            connection = self._connect(write=False)
        except NotFoundError:
            return None
        with closing(connection) as open_connection:
            if self._schema_version(open_connection) is None:
                return None
            table = open_connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name = 'revision_review_policy'"
            ).fetchone()
            if table is None:
                return None
            row = open_connection.execute(
                "SELECT policy FROM revision_review_policy WHERE run_id = ?",
                (str(run_id),),
            ).fetchone()
        return None if row is None else str(row[0])

    def store_baseline(self, run_id: UUID, data: bytes) -> str:
        """Persist the verified round-zero snapshot for restart materialization."""

        digest = _sha(data)
        path = owned_path(self._workspace.root, f".nemu/revision-review/baselines/{digest}.json")
        self._publish_file(path, data)
        with closing(self._connect(write=True)) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                updated = connection.execute(
                    "UPDATE revision_review_run SET baseline_digest = ?, updated_at = ? "
                    "WHERE run_id = ?",
                    (digest, _now(), str(run_id)),
                )
                if updated.rowcount != 1:
                    raise NotFoundError("review run not found")
                connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("review baseline could not be recorded") from None
            except BaseException:
                connection.rollback()
                raise
        return digest

    def get_baseline(self, run_id: UUID) -> bytes:
        with closing(self._connect(write=False)) as connection:
            row = connection.execute(
                "SELECT baseline_digest FROM revision_review_run WHERE run_id = ?",
                (str(run_id),),
            ).fetchone()
        if row is None:
            raise NotFoundError("review run not found")
        if row["baseline_digest"] is None:
            raise StorageError("review baseline is missing")
        path = owned_path(
            self._workspace.root,
            f".nemu/revision-review/baselines/{row['baseline_digest']}.json",
        )
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            raise StorageError("review baseline is missing") from None
        except OSError:
            raise StorageError("review baseline could not be read") from None
        if _sha(data) != str(row["baseline_digest"]):
            raise StorageError("review baseline digest is inconsistent")
        return data

    def get_run(self, run_id: UUID) -> ReviewRunRecordV1 | None:
        with closing(self._connect(write=False)) as connection:
            if self._schema_version(connection) is None:
                return None
            row = connection.execute(
                "SELECT * FROM revision_review_run WHERE run_id = ?", (str(run_id),)
            ).fetchone()
        return None if row is None else self._run_from_row(row)

    def require_run(self, run_id: UUID) -> ReviewRunRecordV1:
        run = self.get_run(run_id)
        if run is None:
            raise NotFoundError("review run not found")
        return run

    def set_status(
        self,
        run_id: UUID,
        status: str,
        *,
        error_code: str | None = None,
    ) -> None:
        if status not in _RUN_STATUSES:
            raise InvalidDataError("review status is unsupported")
        with closing(self._connect(write=True)) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                updated = connection.execute(
                    "UPDATE revision_review_run SET status = ?, error_code = ?, updated_at = ? "
                    "WHERE run_id = ?",
                    (status, error_code, _now(), str(run_id)),
                )
                if updated.rowcount != 1:
                    raise NotFoundError("review run not found")
                connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("review status could not be updated") from None
            except BaseException:
                connection.rollback()
                raise

    def set_interrupt(self, run_id: UUID, interrupt_id: str | None, kind: str | None) -> None:
        with closing(self._connect(write=True)) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                updated = connection.execute(
                    "UPDATE revision_review_run SET interrupt_id = ?, interrupt_kind = ?, "
                    "status = ?, updated_at = ? WHERE run_id = ?",
                    (
                        interrupt_id,
                        kind,
                        "interrupted" if interrupt_id is not None else "running",
                        _now(),
                        str(run_id),
                    ),
                )
                if updated.rowcount != 1:
                    raise NotFoundError("review run not found")
                connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("review interrupt could not be recorded") from None
            except BaseException:
                connection.rollback()
                raise

    def start_round(
        self,
        *,
        run_id: UUID,
        round: int,
        review_id: UUID,
        candidate_id: UUID,
        candidate_digest: str,
        materialization_parent: UUID | None,
        accepted_parent: UUID | None,
    ) -> RoundRecordV1:
        with closing(self._connect(write=True)) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT * FROM revision_review_round WHERE run_id = ? AND round_index = ?",
                    (str(run_id), round),
                ).fetchone()
                if row is not None:
                    same = (
                        str(row["review_id"]) == str(review_id)
                        and str(row["candidate_id"]) == str(candidate_id)
                        and str(row["candidate_digest"]) == candidate_digest
                    )
                    if not same:
                        raise WorkflowConflictError("review round is already allocated")
                    connection.rollback()
                    return self._round_from_row(row)
                connection.execute(
                    "INSERT INTO revision_review_round (run_id, round_index, review_id, "
                    "candidate_id, candidate_digest, status, materialization_parent, "
                    "accepted_parent, created_at) VALUES (?, ?, ?, ?, ?, 'prepared', ?, ?, ?)",
                    (
                        str(run_id),
                        round,
                        str(review_id),
                        str(candidate_id),
                        candidate_digest,
                        None if materialization_parent is None else str(materialization_parent),
                        None if accepted_parent is None else str(accepted_parent),
                        _now(),
                    ),
                )
                connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("review round could not be allocated") from None
            except BaseException:
                connection.rollback()
                raise
            row = connection.execute(
                "SELECT * FROM revision_review_round WHERE run_id = ? AND round_index = ?",
                (str(run_id), round),
            ).fetchone()
        if row is None:
            raise StorageError("review round allocation is missing")
        return self._round_from_row(row)

    def get_round(self, run_id: UUID, round: int) -> RoundRecordV1 | None:
        with closing(self._connect(write=False)) as connection:
            if self._schema_version(connection) is None:
                return None
            row = connection.execute(
                "SELECT * FROM revision_review_round WHERE run_id = ? AND round_index = ?",
                (str(run_id), round),
            ).fetchone()
        return None if row is None else self._round_from_row(row)

    def close_round(self, run_id: UUID, round: int, status: str) -> None:
        if status not in _ROUND_STATUSES:
            raise InvalidDataError("review round status is unsupported")
        with closing(self._connect(write=True)) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    "UPDATE revision_review_round SET status = ? "
                    "WHERE run_id = ? AND round_index = ?",
                    (status, str(run_id), round),
                )
                connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("review round could not be closed") from None
            except BaseException:
                connection.rollback()
                raise

    def find_round_decision(self, run_id: UUID, round: int) -> DecisionRecordV1 | None:
        with closing(self._connect(write=False)) as connection:
            if self._schema_version(connection) is None:
                return None
            row = connection.execute(
                "SELECT * FROM revision_review_decision WHERE run_id = ? AND round_index = ?",
                (str(run_id), round),
            ).fetchone()
        return None if row is None else self._decision_from_row(row)

    def get_decision(self, decision_id: UUID) -> DecisionRecordV1 | None:
        with closing(self._connect(write=False)) as connection:
            if self._schema_version(connection) is None:
                return None
            row = connection.execute(
                "SELECT * FROM revision_review_decision WHERE decision_id = ?",
                (str(decision_id),),
            ).fetchone()
        return None if row is None else self._decision_from_row(row)

    def journal_decision(
        self,
        run_id: UUID,
        interrupt_id: str | None,
        decision: RevisionDecisionV1,
    ) -> DecisionRecordV1:
        command_digest = review_digest(decision)
        intent_digest = normalized_intent_digest(decision)
        with closing(self._connect(write=True)) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                existing = connection.execute(
                    "SELECT * FROM revision_review_decision WHERE decision_id = ?",
                    (str(decision.decision_id),),
                ).fetchone()
                if existing is not None:
                    if str(existing["command_digest"]) != command_digest:
                        raise WorkflowConflictError("review decision conflicts with prior use")
                    connection.rollback()
                    return self._decision_from_row(existing)
                occupied = connection.execute(
                    "SELECT decision_id FROM revision_review_decision "
                    "WHERE run_id = ? AND round_index = ?",
                    (str(run_id), decision.round),
                ).fetchone()
                if occupied is not None:
                    raise WorkflowConflictError("review round already has a decision")
                active = connection.execute(
                    "SELECT creative_head, accepted_parent, status FROM revision_review_run "
                    "WHERE run_id = ?",
                    (str(run_id),),
                ).fetchone()
                if active is None:
                    raise NotFoundError("review run not found")
                if str(active["creative_head"]) != str(decision.expected_creative_head):
                    raise WorkflowConflictError("review creative head changed")
                stored_parent = active["accepted_parent"]
                if (None if stored_parent is None else str(stored_parent)) != (
                    None
                    if decision.expected_incremental_revision_id is None
                    else str(decision.expected_incremental_revision_id)
                ):
                    raise WorkflowConflictError("review accepted parent changed")
                round_row = connection.execute(
                    "SELECT candidate_id, candidate_digest FROM revision_review_round "
                    "WHERE run_id = ? AND round_index = ?",
                    (str(run_id), decision.round),
                ).fetchone()
                if round_row is None:
                    raise WorkflowConflictError("review round is not prepared")
                if (
                    str(round_row["candidate_id"]) != str(decision.candidate_id)
                    or str(round_row["candidate_digest"]) != decision.candidate_digest
                ):
                    raise WorkflowConflictError("review candidate changed")
                connection.execute(
                    "INSERT INTO revision_review_decision (decision_id, run_id, round_index, "
                    "command_digest, actor_id, intent_digest, expected_head, expected_parent, "
                    "candidate_id, candidate_digest, action, outcome, interrupt_id, intent_json, "
                    "created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)",
                    (
                        str(decision.decision_id),
                        str(run_id),
                        decision.round,
                        command_digest,
                        str(decision.actor_id),
                        intent_digest,
                        str(decision.expected_creative_head),
                        None
                        if decision.expected_incremental_revision_id is None
                        else str(decision.expected_incremental_revision_id),
                        str(decision.candidate_id),
                        decision.candidate_digest,
                        decision.action,
                        interrupt_id,
                        None
                        if decision.edit is None
                        else json.dumps(decision.edit.model_dump(mode="json"), sort_keys=True),
                        _now(),
                    ),
                )
                connection.execute(
                    "UPDATE revision_review_run SET status = 'interrupted', updated_at = ? "
                    "WHERE run_id = ?",
                    (_now(), str(run_id)),
                )
                connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("review decision could not be journaled") from None
            except BaseException:
                connection.rollback()
                raise
            row = connection.execute(
                "SELECT * FROM revision_review_decision WHERE decision_id = ?",
                (str(decision.decision_id),),
            ).fetchone()
        if row is None:
            raise StorageError("review decision journal is missing")
        _LOGGER.info(
            "review decision recorded",
            extra={
                "event": "revision_decision_recorded",
                "run_id": str(run_id),
                "round": decision.round,
                "revision_id": str(decision.candidate_id),
            },
        )
        return self._decision_from_row(row)

    def record_outcome(self, decision_id: UUID, outcome: str) -> DecisionRecordV1:
        if outcome not in {"applied", "conflict"}:
            raise InvalidDataError("review decision outcome is unsupported")
        with closing(self._connect(write=True)) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                updated = connection.execute(
                    "UPDATE revision_review_decision SET outcome = ? WHERE decision_id = ?",
                    (outcome, str(decision_id)),
                )
                if updated.rowcount != 1:
                    raise NotFoundError("review decision not found")
                connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("review decision outcome could not be recorded") from None
            except BaseException:
                connection.rollback()
                raise
            row = connection.execute(
                "SELECT * FROM revision_review_decision WHERE decision_id = ?",
                (str(decision_id),),
            ).fetchone()
        if row is None:
            raise StorageError("review decision result is missing")
        return self._decision_from_row(row)

    def accept(
        self,
        decision: DecisionRecordV1,
        manifest: CandidateManifestV1,
        *,
        verify: bool = True,
    ) -> AcceptedRevisionV1:
        if review_digest(manifest) != decision.candidate_digest:
            raise WorkflowConflictError("review candidate digest changed")
        if manifest.candidate_id != decision.candidate_id:
            raise WorkflowConflictError("review candidate identity changed")
        if verify:
            self._verify_candidate(manifest)
        with closing(self._connect(write=True)) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                run = connection.execute(
                    "SELECT * FROM revision_review_run WHERE run_id = ?",
                    (str(decision.run_id),),
                ).fetchone()
                if run is None:
                    raise NotFoundError("review run not found")
                accepted = connection.execute(
                    "SELECT * FROM revision_review_accepted WHERE chapter_id = ?",
                    (str(manifest.chapter_id),),
                ).fetchone()
                current_parent = None if accepted is None else str(accepted["revision_id"])
                expected_parent = (
                    None if decision.expected_parent is None else str(decision.expected_parent)
                )
                if current_parent != expected_parent:
                    raise WorkflowConflictError("accepted review parent changed")
                head = connection.execute(
                    "SELECT head_revision_id FROM project WHERE singleton = 1"
                ).fetchone()
                if head is None:
                    raise StorageError("publication state is missing")
                current_head = None if head[0] is None else str(head[0])
                if current_head != str(decision.expected_head):
                    raise WorkflowConflictError("creative head changed")
                existing = connection.execute(
                    "SELECT * FROM revision_review_decision WHERE decision_id = ?",
                    (str(decision.decision_id),),
                ).fetchone()
                if existing is not None and existing["outcome"] == "applied":
                    if accepted is not None and str(accepted["revision_id"]) == str(
                        manifest.candidate_id
                    ):
                        connection.rollback()
                        return self._accepted_from_row(accepted)
                now = _now()
                connection.execute(
                    "INSERT INTO revision_review_accepted (chapter_id, revision_id, run_id, "
                    "round_index, manifest_digest, accepted_parent, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(chapter_id) DO UPDATE SET revision_id = excluded.revision_id, "
                    "run_id = excluded.run_id, round_index = excluded.round_index, "
                    "manifest_digest = excluded.manifest_digest, "
                    "accepted_parent = excluded.accepted_parent, updated_at = excluded.updated_at",
                    (
                        str(manifest.chapter_id),
                        str(manifest.candidate_id),
                        str(decision.run_id),
                        decision.round,
                        decision.candidate_digest,
                        expected_parent,
                        now,
                    ),
                )
                connection.execute(
                    "UPDATE revision_review_decision SET outcome = 'applied' WHERE decision_id = ?",
                    (str(decision.decision_id),),
                )
                connection.execute(
                    "UPDATE revision_review_round SET status = 'approved' "
                    "WHERE run_id = ? AND round_index = ?",
                    (str(decision.run_id), decision.round),
                )
                connection.execute(
                    "UPDATE revision_review_run SET status = 'completed', interrupt_id = NULL, "
                    "interrupt_kind = NULL, updated_at = ? WHERE run_id = ?",
                    (now, str(decision.run_id)),
                )
                connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("review acceptance failed") from None
            except BaseException:
                connection.rollback()
                raise
            row = connection.execute(
                "SELECT * FROM revision_review_accepted WHERE chapter_id = ?",
                (str(manifest.chapter_id),),
            ).fetchone()
        if row is None:
            raise StorageError("accepted review pointer is missing")
        _LOGGER.info(
            "review candidate accepted",
            extra={
                "event": "revision_candidate_accepted",
                "run_id": str(decision.run_id),
                "revision_id": str(manifest.candidate_id),
                "round": decision.round,
            },
        )
        return self._accepted_from_row(row)

    def reject(self, decision: DecisionRecordV1) -> None:
        with closing(self._connect(write=True)) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                existing = connection.execute(
                    "SELECT outcome FROM revision_review_decision WHERE decision_id = ?",
                    (str(decision.decision_id),),
                ).fetchone()
                if existing is not None and existing["outcome"] == "applied":
                    connection.rollback()
                    return
                connection.execute(
                    "UPDATE revision_review_decision SET outcome = 'applied' WHERE decision_id = ?",
                    (str(decision.decision_id),),
                )
                connection.execute(
                    "UPDATE revision_review_round SET status = 'rejected' "
                    "WHERE run_id = ? AND round_index = ?",
                    (str(decision.run_id), decision.round),
                )
                connection.execute(
                    "UPDATE revision_review_run SET status = 'rejected', interrupt_id = NULL, "
                    "interrupt_kind = NULL, updated_at = ? WHERE run_id = ?",
                    (_now(), str(decision.run_id)),
                )
                connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("review rejection failed") from None
            except BaseException:
                connection.rollback()
                raise

    def accepted(self, chapter_id: UUID) -> AcceptedRevisionV1 | None:
        with closing(self._connect(write=False)) as connection:
            if self._schema_version(connection) is None:
                return None
            row = connection.execute(
                "SELECT * FROM revision_review_accepted WHERE chapter_id = ?",
                (str(chapter_id),),
            ).fetchone()
        return None if row is None else self._accepted_from_row(row)

    # -- immutable candidate files -------------------------------------------

    def _member_path(self, digest: str) -> Path:
        return owned_path(self._workspace.root, f"{_MEMBERS}/{digest}.bin")

    def _candidate_path(self, candidate_id: UUID) -> Path:
        return owned_path(self._workspace.root, f"{_CANDIDATES}/{candidate_id}.json")

    def _publish_file(self, path: Path, data: bytes) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            publish_exclusive(path, data)
        except FileExistsError:
            try:
                existing = path.read_bytes()
            except OSError:
                raise StorageError("sealed review member could not be read") from None
            if existing != data:
                raise StorageError("sealed review member collided with different bytes") from None
        except OSError:
            raise StorageError("sealed review member could not be published") from None

    def put_candidate(
        self,
        manifest: CandidateManifestV1,
        members: Mapping[str, bytes],
    ) -> tuple[CandidateManifestV1, str]:
        expected = {member.member_id: member for member in manifest.members}
        if set(expected) != set(members):
            raise InvalidDataError("candidate member set is incomplete")
        for member_id, data in members.items():
            member = expected[member_id]
            if len(data) > _MAX_MEMBER_BYTES:
                raise InvalidDataError("candidate member exceeds the bound")
            if _sha(data) != member.sha256 or len(data) != member.size_bytes:
                raise InvalidDataError("candidate member digest is invalid")
            self._publish_file(self._member_path(member.sha256), data)
        payload = canonical_review_bytes(manifest)
        digest = _sha(payload)
        self._publish_file(self._candidate_path(manifest.candidate_id), payload)
        _LOGGER.info(
            "review preview sealed",
            extra={
                "event": "revision_preview_sealed",
                "run_id": str(manifest.run_id),
                "round": manifest.round,
                "revision_id": str(manifest.candidate_id),
            },
        )
        return manifest, digest

    def get_candidate(self, candidate_id: UUID) -> tuple[CandidateManifestV1, bytes] | None:
        path = self._candidate_path(candidate_id)
        try:
            status = path.stat()
        except FileNotFoundError:
            return None
        except OSError:
            raise StorageError("sealed review candidate could not be inspected") from None
        if not stat.S_ISREG(status.st_mode):
            raise StorageError("sealed review candidate is not a regular file")
        try:
            data = path.read_bytes()
        except OSError:
            raise StorageError("sealed review candidate could not be read") from None
        try:
            manifest = CandidateManifestV1.model_validate_json(data)
        except ValueError:
            raise StorageError("sealed review candidate is invalid") from None
        if canonical_review_bytes(manifest) != data:
            raise StorageError("sealed review candidate is not canonical")
        self._verify_candidate(manifest)
        return manifest, data

    def store_render_media(self, digest: str, data: bytes) -> None:
        key = _sha(data)
        if key != digest:
            raise InvalidDataError("review render media digest is invalid")
        self._publish_file(
            owned_path(self._workspace.root, f".nemu/revision-review/media/{key}.png"),
            data,
        )

    def read_render_media(self, digest: str) -> bytes:
        path = owned_path(self._workspace.root, f".nemu/revision-review/media/{digest}.png")
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            raise NotFoundError("review render media not found") from None
        except OSError:
            raise StorageError("review render media could not be read") from None
        if _sha(data) != digest:
            raise StorageError("review render media digest is inconsistent")
        return data

    def read_member(self, candidate_id: UUID, member_id: str) -> bytes:
        candidate = self.get_candidate(candidate_id)
        if candidate is None:
            raise NotFoundError("review candidate not found")
        manifest, _ = candidate
        member = next((item for item in manifest.members if item.member_id == member_id), None)
        if member is None:
            raise NotFoundError("review candidate member not found")
        path = self._member_path(member.sha256)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            raise StorageError("review candidate member is missing") from None
        except OSError:
            raise StorageError("review candidate member could not be read") from None
        if _sha(data) != member.sha256 or len(data) != member.size_bytes:
            raise StorageError("review candidate member digest is inconsistent")
        return data

    def _verify_candidate(self, manifest: CandidateManifestV1) -> None:
        for member in manifest.members:
            path = self._member_path(member.sha256)
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                raise StorageError("review candidate member is missing") from None
            except OSError:
                raise StorageError("review candidate member could not be read") from None
            if len(data) != member.size_bytes or _sha(data) != member.sha256:
                raise StorageError("review candidate member digest is inconsistent")

    # -- stage, attempt, and generation receipts -----------------------------

    def record_stage(self, receipt: StageReceiptV1) -> None:
        with closing(self._connect(write=True)) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    "INSERT INTO revision_review_stage (run_id, round_index, node_stage, "
                    "node_scope, content_key, artifact_id, digest, disposition) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(run_id, round_index, node_stage, node_scope) DO UPDATE SET "
                    "content_key = excluded.content_key, artifact_id = excluded.artifact_id, "
                    "digest = excluded.digest, disposition = excluded.disposition",
                    (
                        str(receipt.run_id),
                        receipt.round,
                        receipt.node_stage,
                        receipt.node_scope,
                        receipt.content_key,
                        str(receipt.artifact_id),
                        receipt.digest,
                        receipt.disposition,
                    ),
                )
                connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("review stage receipt could not be recorded") from None
            except BaseException:
                connection.rollback()
                raise

    def stages(self, run_id: UUID, round: int | None = None) -> tuple[StageReceiptV1, ...]:
        with closing(self._connect(write=False)) as connection:
            if self._schema_version(connection) is None:
                return ()
            if round is None:
                rows = connection.execute(
                    "SELECT * FROM revision_review_stage WHERE run_id = ? "
                    "ORDER BY round_index, node_stage, node_scope",
                    (str(run_id),),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM revision_review_stage WHERE run_id = ? AND round_index = ? "
                    "ORDER BY node_stage, node_scope",
                    (str(run_id), round),
                ).fetchall()
        return tuple(self._stage_from_row(row) for row in rows)

    def reserve_attempt(
        self,
        *,
        run_id: UUID,
        round: int,
        effect_key: str,
        stage: str,
        node_scope: str,
    ) -> AttemptRecordV1:
        with closing(self._connect(write=True)) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                run = connection.execute(
                    "SELECT retry_budget FROM revision_review_run WHERE run_id = ?",
                    (str(run_id),),
                ).fetchone()
                if run is None:
                    raise NotFoundError("review run not found")
                row = connection.execute(
                    "SELECT MAX(ordinal) FROM revision_review_attempt "
                    "WHERE run_id = ? AND round_index = ? AND effect_key = ?",
                    (str(run_id), round, effect_key),
                ).fetchone()
                ordinal = 1 if row is None or row[0] is None else int(row[0]) + 1
                credit = ordinal > 1
                if credit:
                    used = connection.execute(
                        "SELECT COUNT(*) FROM revision_review_attempt "
                        "WHERE run_id = ? AND credit_consumed = 1",
                        (str(run_id),),
                    ).fetchone()
                    used_count = 0 if used is None else int(used[0])
                    if used_count >= int(run["retry_budget"]):
                        raise RetryExhaustedError()
                connection.execute(
                    "INSERT INTO revision_review_attempt (run_id, round_index, effect_key, "
                    "ordinal, stage, node_scope, state, credit_consumed, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'reserved', ?, ?)",
                    (
                        str(run_id),
                        round,
                        effect_key,
                        ordinal,
                        stage,
                        node_scope,
                        1 if credit else 0,
                        _now(),
                    ),
                )
                connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("review attempt could not be reserved") from None
            except BaseException:
                connection.rollback()
                raise
            row = connection.execute(
                "SELECT * FROM revision_review_attempt WHERE run_id = ? AND round_index = ? "
                "AND effect_key = ? AND ordinal = ?",
                (str(run_id), round, effect_key, ordinal),
            ).fetchone()
        if row is None:
            raise StorageError("review attempt reservation is missing")
        _LOGGER.info(
            "review retry scheduled",
            extra={
                "event": "revision_retry_scheduled",
                "run_id": str(run_id),
                "stage": stage,
                "attempt": ordinal,
                "retries_remaining": max(0, int(run["retry_budget"]) - (1 if credit else 0)),
            },
        )
        return self._attempt_from_row(row)

    def complete_attempt(
        self,
        *,
        run_id: UUID,
        round: int,
        effect_key: str,
        ordinal: int,
        state: str,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        latency_ms: int | None = None,
        error_code: str | None = None,
    ) -> AttemptRecordV1:
        if state not in {"completed", "failed", "ambiguous"}:
            raise InvalidDataError("review attempt state is unsupported")
        if latency_ms is not None and (type(latency_ms) is not int or latency_ms < 0):
            raise InvalidDataError("review attempt latency is invalid")
        with closing(self._connect(write=True)) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                updated = connection.execute(
                    "UPDATE revision_review_attempt SET state = ?, input_tokens = ?, "
                    "output_tokens = ?, latency_ms = ?, error_code = ? WHERE run_id = ? "
                    "AND round_index = ? AND effect_key = ? AND ordinal = ?",
                    (
                        state,
                        input_tokens,
                        output_tokens,
                        latency_ms,
                        error_code,
                        str(run_id),
                        round,
                        effect_key,
                        ordinal,
                    ),
                )
                if updated.rowcount != 1:
                    raise NotFoundError("review attempt not found")
                connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("review attempt could not be completed") from None
            except BaseException:
                connection.rollback()
                raise
            row = connection.execute(
                "SELECT * FROM revision_review_attempt WHERE run_id = ? AND round_index = ? "
                "AND effect_key = ? AND ordinal = ?",
                (str(run_id), round, effect_key, ordinal),
            ).fetchone()
        if row is None:
            raise StorageError("review attempt result is missing")
        return self._attempt_from_row(row)

    def attempts(self, run_id: UUID) -> tuple[AttemptRecordV1, ...]:
        with closing(self._connect(write=False)) as connection:
            if self._schema_version(connection) is None:
                return ()
            rows = connection.execute(
                "SELECT * FROM revision_review_attempt WHERE run_id = ? "
                "ORDER BY round_index, effect_key, ordinal",
                (str(run_id),),
            ).fetchall()
        return tuple(self._attempt_from_row(row) for row in rows)

    def record_requirement(self, requirement: GenerationRequirementV1) -> None:
        with closing(self._connect(write=True)) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    "INSERT INTO revision_review_generation (requirement_id, run_id, "
                    "round_index, effect_key, panel_scope, draft_id, binding, status, "
                    "media_digest, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(requirement_id) DO UPDATE SET status = excluded.status, "
                    "media_digest = excluded.media_digest, updated_at = excluded.updated_at",
                    (
                        str(requirement.requirement_id),
                        str(requirement.run_id),
                        requirement.round,
                        requirement.effect_key,
                        requirement.panel_scope,
                        str(requirement.draft_id),
                        requirement.binding,
                        requirement.status,
                        requirement.media_digest,
                        _now(),
                    ),
                )
                connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("review render requirement could not be recorded") from None
            except BaseException:
                connection.rollback()
                raise

    def get_requirement(self, requirement_id: UUID) -> GenerationRequirementV1 | None:
        with closing(self._connect(write=False)) as connection:
            if self._schema_version(connection) is None:
                return None
            row = connection.execute(
                "SELECT * FROM revision_review_generation WHERE requirement_id = ?",
                (str(requirement_id),),
            ).fetchone()
        if row is None:
            return None
        return GenerationRequirementV1(
            requirement_id=_uuid(row["requirement_id"]),
            run_id=_uuid(row["run_id"]),
            round=int(row["round_index"]),
            effect_key=str(row["effect_key"]),
            panel_scope=str(row["panel_scope"]),
            draft_id=_uuid(row["draft_id"]),
            binding=str(row["binding"]),
            status=cast(
                Literal["waiting", "published", "failed", "cancelled", "stale"],
                str(row["status"]),
            ),
            media_digest=(None if row["media_digest"] is None else str(row["media_digest"])),
        )

    # -- row mapping ---------------------------------------------------------

    def _run_from_row(self, row: sqlite3.Row) -> ReviewRunRecordV1:
        adapter: TypeAdapter[ReviewTargetV1] = TypeAdapter(ReviewTargetV1)  # type: ignore[arg-type]
        return ReviewRunRecordV1(
            run_id=_uuid(row["run_id"]),
            project_id=_uuid(row["project_id"]),
            chapter_id=_uuid(row["chapter_id"]),
            request_digest=str(row["request_digest"]),
            requester_id=_uuid(row["requester_id"]),
            target=adapter.validate_json(str(row["target_json"])),
            creative_head=_uuid(row["creative_head"]),
            accepted_parent=_uuid_or_none(row["accepted_parent"]),
            baseline_kind=cast(Literal["published", "accepted"], str(row["baseline_kind"])),
            retry_budget=int(row["retry_budget"]),
            render=(
                None
                if row["render_json"] is None
                else ReviewRenderOptionsV1.model_validate_json(str(row["render_json"]))
            ),
            status=cast(
                Literal["running", "interrupted", "completed", "rejected", "failed"],
                str(row["status"]),
            ),
        )

    def _round_from_row(self, row: sqlite3.Row) -> RoundRecordV1:
        return RoundRecordV1(
            run_id=_uuid(row["run_id"]),
            round=int(row["round_index"]),
            review_id=_uuid(row["review_id"]),
            candidate_id=_uuid(row["candidate_id"]),
            candidate_digest=str(row["candidate_digest"]),
            status=cast(
                Literal["prepared", "reviewing", "approved", "rejected", "superseded"],
                str(row["status"]),
            ),
            materialization_parent=_uuid_or_none(row["materialization_parent"]),
            accepted_parent=_uuid_or_none(row["accepted_parent"]),
        )

    def _decision_from_row(self, row: sqlite3.Row) -> DecisionRecordV1:
        return DecisionRecordV1(
            decision_id=_uuid(row["decision_id"]),
            run_id=_uuid(row["run_id"]),
            round=int(row["round_index"]),
            command_digest=str(row["command_digest"]),
            actor_id=_uuid(row["actor_id"]),
            intent_digest=str(row["intent_digest"]),
            expected_head=_uuid(row["expected_head"]),
            expected_parent=_uuid_or_none(row["expected_parent"]),
            candidate_id=_uuid(row["candidate_id"]),
            candidate_digest=str(row["candidate_digest"]),
            action=cast(Literal["approve", "reject", "revise"], str(row["action"])),
            outcome=(
                None
                if row["outcome"] is None
                else cast(Literal["applied", "conflict"], str(row["outcome"]))
            ),
            interrupt_id=None if row["interrupt_id"] is None else str(row["interrupt_id"]),
            edit=_edit_from_json(row["intent_json"]),
        )

    def _accepted_from_row(self, row: sqlite3.Row) -> AcceptedRevisionV1:
        return AcceptedRevisionV1(
            chapter_id=_uuid(row["chapter_id"]),
            revision_id=_uuid(row["revision_id"]),
            run_id=_uuid(row["run_id"]),
            round=int(row["round_index"]),
            manifest_digest=str(row["manifest_digest"]),
            accepted_parent=_uuid_or_none(row["accepted_parent"]),
        )

    def _stage_from_row(self, row: sqlite3.Row) -> StageReceiptV1:
        return StageReceiptV1(
            run_id=_uuid(row["run_id"]),
            round=int(row["round_index"]),
            node_stage=str(row["node_stage"]),
            node_scope=str(row["node_scope"]),
            content_key=str(row["content_key"]),
            artifact_id=_uuid(row["artifact_id"]),
            digest=str(row["digest"]),
            disposition=cast(Literal["required", "reused"], str(row["disposition"])),
        )

    def _attempt_from_row(self, row: sqlite3.Row) -> AttemptRecordV1:
        return AttemptRecordV1(
            run_id=_uuid(row["run_id"]),
            round=int(row["round_index"]),
            effect_key=str(row["effect_key"]),
            ordinal=int(row["ordinal"]),
            stage=str(row["stage"]),
            node_scope=str(row["node_scope"]),
            state=cast(Literal["reserved", "completed", "failed", "ambiguous"], str(row["state"])),
            credit_consumed=bool(row["credit_consumed"]),
            input_tokens=None if row["input_tokens"] is None else int(row["input_tokens"]),
            output_tokens=None if row["output_tokens"] is None else int(row["output_tokens"]),
            latency_ms=(
                None
                if "latency_ms" not in row.keys() or row["latency_ms"] is None
                else int(row["latency_ms"])
            ),
            error_code=None if row["error_code"] is None else str(row["error_code"]),
        )


__all__ = ["REVIEW_SCHEMA_VERSION", "RevisionReviewRepository"]
