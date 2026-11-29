"""SQLite-backed project and revision publication store."""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError

from nemu_graph.domain.revisions import ArtifactRef, ProjectDescriptor, RevisionManifest
from nemu_graph.domain.storyboard import Storyboard
from nemu_graph.errors import (
    InvalidDataError,
    NotFoundError,
    RevisionConflictError,
    StorageError,
)
from nemu_graph.repositories.workspace import (
    Workspace,
    encode_json,
    owned_path,
    publish_exclusive,
)
from nemu_graph.services.ports import ArtifactStore, RevisionTransaction

_LOGGER = logging.getLogger("nemu_graph.repositories.sqlite")

_SCHEMA_VERSION = 1
_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE revision (
        revision_id TEXT NOT NULL PRIMARY KEY,
        parent_revision_id TEXT,
        FOREIGN KEY (parent_revision_id) REFERENCES revision(revision_id)
    )
    """,
    """
    CREATE TABLE project (
        singleton INTEGER NOT NULL PRIMARY KEY CHECK (singleton = 1),
        project_id TEXT NOT NULL,
        head_revision_id TEXT,
        FOREIGN KEY (head_revision_id) REFERENCES revision(revision_id)
    )
    """,
)


def _parse_uuid(value: object) -> UUID | None:
    if value is None:
        return None
    try:
        return UUID(str(value))
    except (ValueError, AttributeError):
        raise InvalidDataError("stored identifier is invalid") from None


class SQLiteProjectStore:
    """Project store whose publication state lives in ``.nemu/state.sqlite3``."""

    def __init__(
        self,
        workspace: Workspace,
        descriptor: ProjectDescriptor,
        artifact_store: ArtifactStore,
        database_path: Path,
    ) -> None:
        self._workspace = workspace
        self._descriptor = descriptor
        self._artifact_store = artifact_store
        self._database_path = database_path

    @classmethod
    def open(
        cls,
        workspace: Workspace,
        artifact_store: ArtifactStore,
    ) -> SQLiteProjectStore:
        descriptor = workspace.descriptor()
        database_path = owned_path(workspace.root, ".nemu/state.sqlite3")
        store = cls(workspace, descriptor, artifact_store, database_path)
        store._bootstrap()
        return store

    def descriptor(self) -> ProjectDescriptor:
        return self._descriptor

    def head_revision_id(self) -> UUID | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT head_revision_id FROM project WHERE singleton = 1"
            ).fetchone()
        if row is None:
            raise StorageError("publication state is missing")
        return _parse_uuid(row[0])

    def load_revision(self, revision_id: UUID) -> tuple[RevisionManifest, Storyboard]:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT parent_revision_id FROM revision WHERE revision_id = ?",
                (str(revision_id),),
            ).fetchone()
        if row is None:
            raise NotFoundError("revision not found")
        return self._read_snapshot(revision_id, _parse_uuid(row[0]))

    def revision_transaction(self, expected_head: UUID | None) -> RevisionTransaction:
        return _SQLiteRevisionTransaction(self, expected_head)

    def _connect(self) -> sqlite3.Connection:
        database_path = owned_path(self._workspace.root, ".nemu/state.sqlite3")
        try:
            connection = sqlite3.connect(
                database_path,
                isolation_level=None,
                timeout=5,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
        except sqlite3.Error:
            raise StorageError("database could not be opened") from None
        return connection

    def _bootstrap(self) -> None:
        if not self._database_path.parent.exists():
            try:
                self._database_path.parent.mkdir(parents=True, exist_ok=True)
            except OSError:
                raise StorageError("database directory could not be created") from None

        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                if version == 0:
                    if self._has_revision_directories():
                        raise StorageError("revision history exists without publication state")
                    for statement in _SCHEMA_STATEMENTS:
                        connection.execute(statement)
                    connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
                    connection.execute(
                        "INSERT INTO project (singleton, project_id, head_revision_id) "
                        "VALUES (1, ?, NULL)",
                        (str(self._descriptor.project_id),),
                    )
                elif version != _SCHEMA_VERSION:
                    raise StorageError("database schema version is unsupported")

                row = connection.execute(
                    "SELECT project_id FROM project WHERE singleton = 1"
                ).fetchone()
                if row is None:
                    raise StorageError("publication state is missing")
                if str(row[0]) != str(self._descriptor.project_id):
                    raise InvalidDataError("database project id does not match descriptor")
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        except sqlite3.Error:
            raise StorageError("database bootstrap failed") from None
        finally:
            connection.close()

    def _has_revision_directories(self) -> bool:
        revisions = owned_path(self._workspace.root, "storyboard/revisions")
        try:
            return revisions.is_dir() and any(path.is_dir() for path in revisions.iterdir())
        except OSError:
            return False

    def _revision_directory(self, revision_id: UUID) -> Path:
        relative = f"storyboard/revisions/{revision_id}"
        try:
            path = owned_path(self._workspace.root, relative)
            path.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise StorageError("revision directory could not be created") from None
        return path

    def _read_snapshot(
        self,
        revision_id: UUID,
        parent_revision_id: UUID | None,
    ) -> tuple[RevisionManifest, Storyboard]:
        manifest_path = owned_path(
            self._workspace.root,
            f"storyboard/revisions/{revision_id}/manifest.json",
        )
        storyboard_path = owned_path(
            self._workspace.root,
            f"storyboard/revisions/{revision_id}/storyboard.json",
        )
        try:
            manifest_bytes = manifest_path.read_bytes()
            storyboard_bytes = storyboard_path.read_bytes()
        except FileNotFoundError:
            raise StorageError("committed revision files are missing") from None
        except OSError:
            raise StorageError("committed revision files could not be read") from None

        try:
            manifest = RevisionManifest.model_validate_json(manifest_bytes)
            storyboard = Storyboard.model_validate_json(storyboard_bytes)
        except (ValidationError, ValueError):
            raise InvalidDataError("committed revision data is invalid") from None

        canonical = encode_json(storyboard)
        if storyboard_bytes != canonical:
            raise InvalidDataError("committed storyboard is not canonical")
        if (
            manifest.project_id != self._descriptor.project_id
            or manifest.revision_id != revision_id
            or manifest.parent_revision_id != parent_revision_id
        ):
            raise InvalidDataError("committed revision identity does not match")
        if manifest.storyboard_sha256 != hashlib.sha256(canonical).hexdigest():
            raise InvalidDataError("committed storyboard digest does not match")
        return manifest, storyboard

    def _publish_or_reuse(self, path: Path, data: bytes) -> None:
        try:
            existing = path.read_bytes()
        except FileNotFoundError:
            existing = None
        except OSError:
            raise StorageError("revision file could not be read") from None

        if existing is not None:
            if existing != data:
                raise RevisionConflictError("revision file already exists with other bytes")
            return

        try:
            publish_exclusive(path, data)
        except FileExistsError:
            try:
                existing = path.read_bytes()
            except OSError:
                raise StorageError("revision file could not be read") from None
            if existing != data:
                raise RevisionConflictError(
                    "revision file already exists with other bytes"
                ) from None

    def _commit(
        self,
        expected_head: UUID | None,
        revision_id: UUID,
        storyboard: Storyboard,
        artifacts: Sequence[ArtifactRef],
    ) -> RevisionManifest:
        refs = list(artifacts)
        canonical = encode_json(storyboard)
        digest = hashlib.sha256(canonical).hexdigest()

        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT parent_revision_id FROM revision WHERE revision_id = ?",
                    (str(revision_id),),
                ).fetchone()
                if row is not None:
                    stored_parent = _parse_uuid(row[0])
                    manifest, stored_storyboard = self._read_snapshot(revision_id, stored_parent)
                    if encode_json(stored_storyboard) == canonical and manifest.artifacts == refs:
                        connection.rollback()
                        _LOGGER.debug(
                            "revision reused",
                            extra={
                                "event": "revision_reused",
                                "project_id": str(self._descriptor.project_id),
                                "revision_id": str(revision_id),
                                "operation": "commit",
                            },
                        )
                        return manifest
                    _LOGGER.debug(
                        "revision conflict",
                        extra={
                            "event": "revision_conflict",
                            "project_id": str(self._descriptor.project_id),
                            "revision_id": str(revision_id),
                            "operation": "commit",
                            "error_code": "revision_conflict",
                        },
                    )
                    raise RevisionConflictError(
                        "revision id is already published with a different payload"
                    )

                head_row = connection.execute(
                    "SELECT head_revision_id FROM project WHERE singleton = 1"
                ).fetchone()
                if head_row is None:
                    raise StorageError("publication state is missing")
                current_head = _parse_uuid(head_row[0])
                if current_head != expected_head:
                    _LOGGER.debug(
                        "revision conflict",
                        extra={
                            "event": "revision_conflict",
                            "project_id": str(self._descriptor.project_id),
                            "revision_id": str(revision_id),
                            "operation": "commit",
                            "error_code": "revision_conflict",
                        },
                    )
                    raise RevisionConflictError("revision head changed")

                for ref in refs:
                    self._artifact_store.read(ref)

                manifest = RevisionManifest(
                    schema_version=1,
                    project_id=self._descriptor.project_id,
                    revision_id=revision_id,
                    parent_revision_id=expected_head,
                    storyboard_sha256=digest,
                    artifacts=refs,
                )
                directory = self._revision_directory(revision_id)
                self._publish_or_reuse(directory / "manifest.json", encode_json(manifest))
                self._publish_or_reuse(directory / "storyboard.json", canonical)

                connection.execute(
                    "INSERT INTO revision (revision_id, parent_revision_id) VALUES (?, ?)",
                    (
                        str(revision_id),
                        None if expected_head is None else str(expected_head),
                    ),
                )
                updated = connection.execute(
                    "UPDATE project SET head_revision_id = ? "
                    "WHERE singleton = 1 AND head_revision_id IS ?",
                    (
                        str(revision_id),
                        None if expected_head is None else str(expected_head),
                    ),
                )
                if updated.rowcount != 1:
                    raise RevisionConflictError("revision head changed")
                connection.commit()
                _LOGGER.info(
                    "revision committed",
                    extra={
                        "event": "revision_committed",
                        "project_id": str(self._descriptor.project_id),
                        "revision_id": str(revision_id),
                        "operation": "commit",
                    },
                )
                return manifest
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("database operation failed") from None
            except BaseException:
                connection.rollback()
                raise
        finally:
            connection.close()


class _SQLiteRevisionTransaction:
    def __init__(self, store: SQLiteProjectStore, expected_head: UUID | None) -> None:
        self._store = store
        self._expected_head = expected_head

    def commit(
        self,
        revision_id: UUID,
        storyboard: Storyboard,
        artifacts: Sequence[ArtifactRef],
    ) -> RevisionManifest:
        return self._store._commit(self._expected_head, revision_id, storyboard, artifacts)
