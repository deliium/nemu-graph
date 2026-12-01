"""SQLite-backed project and revision publication store."""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import stat
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError

from nemu_graph.domain.assets import (
    AssetManifest,
    CatalogBlobRef,
    validate_asset_links,
)
from nemu_graph.domain.concepts import (
    ConceptApprovalPublication,
    active_entries,
    approval_revision_id,
    logical_slot,
    managed_approval_entries,
    version_key,
)
from nemu_graph.domain.editor_map import (
    EditorMap,
    validate_editor_map,
    validate_editor_transition,
)
from nemu_graph.domain.project import Project
from nemu_graph.domain.project_codec import (
    decode_json_object,
    decode_project,
    encode_json,
    encode_project,
    validated_for_write,
)
from nemu_graph.domain.revision_bundle import (
    ProjectRevision,
    ReviewDecision,
    Revision,
    validate_revision,
)
from nemu_graph.domain.revisions import ArtifactRef, ProjectDescriptor, RevisionManifest
from nemu_graph.domain.storyboard import Storyboard
from nemu_graph.domain.values import RevisionOrigin, SourceProvenance, VersionRef
from nemu_graph.domain.visual_bible import (
    AppearanceVariant,
    Character,
    ConceptBrief,
    DesignApproval,
    DesignVariant,
    Location,
    Prop,
    SourceRecord,
    VisualBibleEntry,
)
from nemu_graph.errors import (
    InvalidDataError,
    NotFoundError,
    RevisionConflictError,
    StorageError,
)
from nemu_graph.repositories.visual_sources import load_visual_source
from nemu_graph.repositories.workspace import (
    Workspace,
    owned_path,
    publish_exclusive,
)
from nemu_graph.repositories.workspace import (
    encode_json as encode_v1_json,
)
from nemu_graph.services.ports import ArtifactStore, ArtifactVerifier, RevisionTransaction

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

type CatalogRecord = (
    Character
    | AppearanceVariant
    | Location
    | Prop
    | ConceptBrief
    | DesignVariant
    | DesignApproval
    | VisualBibleEntry
)


@dataclass(frozen=True, slots=True)
class _StoredBundle:
    manifest: RevisionManifest | Revision
    storyboard_bytes: bytes
    storyboard: Storyboard | None
    project: Project | None
    assets: AssetManifest | None
    editor_map: EditorMap | None


def _parse_uuid(value: object) -> UUID | None:
    if value is None:
        return None
    try:
        return UUID(str(value))
    except (ValueError, AttributeError):
        raise InvalidDataError("stored identifier is invalid") from None


def _fetch_one(
    connection: sqlite3.Connection,
    statement: str,
    parameters: tuple[object, ...] = (),
) -> sqlite3.Row | None:
    """Run one read query, mapping raw SQLite failures to storage errors."""

    try:
        row: sqlite3.Row | None = connection.execute(statement, parameters).fetchone()
    except sqlite3.Error:
        raise StorageError("database read failed") from None
    return row


def _is_regular(path: Path) -> bool:
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except FileNotFoundError:
        return False
    except OSError:
        raise StorageError("file could not be inspected") from None


class SQLiteProjectStore:
    """Project store whose publication state lives in ``.nemu/state.sqlite3``."""

    def __init__(
        self,
        workspace: Workspace,
        descriptor: ProjectDescriptor,
        artifact_store: ArtifactStore,
        database_path: Path,
        *,
        read_only: bool = False,
    ) -> None:
        self._workspace = workspace
        self._descriptor = descriptor
        self._artifact_store = artifact_store
        self._database_path = database_path
        self._read_only = read_only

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

    @classmethod
    def open_existing(
        cls,
        workspace: Workspace,
        artifact_store: ArtifactStore,
    ) -> SQLiteProjectStore:
        """Open an existing publication state for inspection only."""

        descriptor = workspace.descriptor()
        database_path = owned_path(workspace.root, ".nemu/state.sqlite3")
        try:
            status = database_path.stat()
        except FileNotFoundError:
            raise NotFoundError("publication state not found") from None
        except OSError:
            raise StorageError("publication state could not be inspected") from None
        if not stat.S_ISREG(status.st_mode):
            raise InvalidDataError("publication state is not a regular file")
        store = cls(workspace, descriptor, artifact_store, database_path, read_only=True)
        store._check_readable()
        return store

    def descriptor(self) -> ProjectDescriptor:
        return self._descriptor

    def head_revision_id(self) -> UUID | None:
        with closing(self._connect_read()) as connection:
            row = _fetch_one(
                connection,
                "SELECT head_revision_id FROM project WHERE singleton = 1",
            )
        if row is None:
            raise StorageError("publication state is missing")
        return _parse_uuid(row[0])

    def load_revision(
        self,
        revision_id: UUID,
    ) -> tuple[RevisionManifest, Storyboard] | tuple[Revision, Project]:
        with closing(self._connect_read()) as connection:
            row = _fetch_one(
                connection,
                "SELECT parent_revision_id FROM revision WHERE revision_id = ?",
                (str(revision_id),),
            )
        if row is None:
            raise NotFoundError("revision not found")
        bundle = self._read_bundle(revision_id, _parse_uuid(row[0]))
        if isinstance(bundle.manifest, Revision):
            assert bundle.project is not None
            return bundle.manifest, bundle.project
        assert bundle.storyboard is not None
        return bundle.manifest, bundle.storyboard

    def load_project_revision(self, revision_id: UUID) -> ProjectRevision:
        with closing(self._connect_read()) as connection:
            row = _fetch_one(
                connection,
                "SELECT parent_revision_id FROM revision WHERE revision_id = ?",
                (str(revision_id),),
            )
        if row is None:
            raise NotFoundError("revision not found")
        parent_revision_id = _parse_uuid(row[0])
        bundle = self._read_bundle(revision_id, parent_revision_id)
        if isinstance(bundle.manifest, Revision):
            assert bundle.project is not None
            assert bundle.assets is not None
            assert bundle.editor_map is not None
            return ProjectRevision(
                manifest=bundle.manifest,
                project=bundle.project,
                assets=bundle.assets,
                editor_map=bundle.editor_map,
            )

        project = self._decode_committed_project(bundle.storyboard_bytes)
        assets = AssetManifest(
            schema_version=1,
            project_id=self._descriptor.project_id,
            revision_id=bundle.manifest.revision_id,
        )
        editor_map = EditorMap(
            schema_version=1,
            project_id=self._descriptor.project_id,
            revision_id=bundle.manifest.revision_id,
        )
        _LOGGER.debug(
            "revision migrated",
            extra={
                "event": "revision_migrated",
                "project_id": str(self._descriptor.project_id),
                "revision_id": str(revision_id),
                "version": 1,
            },
        )
        return ProjectRevision(
            manifest=bundle.manifest,
            project=project,
            assets=assets,
            editor_map=editor_map,
        )

    def revision_transaction(self, expected_head: UUID | None) -> RevisionTransaction:
        if self._read_only:
            raise StorageError("inspection store is read-only")
        return _SQLiteRevisionTransaction(self, expected_head)

    def project_revision_transaction(
        self,
        expected_head: UUID | None,
        verifier: ArtifactVerifier,
    ) -> _SQLiteProjectRevisionTransaction:
        if self._read_only:
            raise StorageError("inspection store is read-only")
        return _SQLiteProjectRevisionTransaction(self, expected_head, verifier)

    def _connect_mode(self, mode: str | None) -> sqlite3.Connection:
        try:
            if mode is None:
                connection = sqlite3.connect(
                    self._database_path,
                    isolation_level=None,
                    timeout=5,
                )
            else:
                uri = f"{self._database_path.as_uri()}?mode={mode}"
                connection = sqlite3.connect(
                    uri,
                    uri=True,
                    isolation_level=None,
                    timeout=5,
                )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
        except sqlite3.Error:
            raise StorageError("database could not be opened") from None
        return connection

    def _connect(self) -> sqlite3.Connection:
        if self._read_only:
            return self._connect_mode("ro")
        return self._connect_mode("rw")

    def _connect_read(self) -> sqlite3.Connection:
        return self._connect_mode("ro")

    def _connect_bootstrap(self) -> sqlite3.Connection:
        return self._connect_mode(None)

    def _check_readable(self) -> None:
        with closing(self._connect_read()) as connection:
            version_row = _fetch_one(connection, "PRAGMA user_version")
            if version_row is None:
                raise StorageError("database schema version is unsupported")
            version = int(version_row[0])
            if version != _SCHEMA_VERSION:
                raise StorageError("database schema version is unsupported")
            row = _fetch_one(
                connection,
                "SELECT project_id FROM project WHERE singleton = 1",
            )
        if row is None:
            raise StorageError("publication state is missing")
        if str(row[0]) != str(self._descriptor.project_id):
            raise InvalidDataError("database project id does not match descriptor")

    def _bootstrap(self) -> None:
        if not self._database_path.parent.exists():
            try:
                self._database_path.parent.mkdir(parents=True, exist_ok=True)
            except OSError:
                raise StorageError("database directory could not be created") from None

        connection = self._connect_bootstrap()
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

    def _relative(self, revision_id: UUID, name: str) -> str:
        return f"storyboard/revisions/{revision_id}/{name}"

    def _read_committed_bytes(self, revision_id: UUID, name: str) -> bytes:
        relative = self._relative(revision_id, name)
        path = owned_path(self._workspace.root, relative)
        try:
            status = path.stat()
        except FileNotFoundError:
            raise StorageError("committed revision files are missing") from None
        except OSError:
            raise StorageError("committed revision files could not be read") from None
        if not stat.S_ISREG(status.st_mode):
            raise InvalidDataError("committed revision file is not regular")
        try:
            return path.read_bytes()
        except OSError:
            raise StorageError("committed revision files could not be read") from None

    def _decode_committed_project(self, data: bytes) -> Project:
        try:
            return decode_project(data, self._descriptor)
        except ValueError:
            raise InvalidDataError("committed revision data is invalid") from None

    def _read_manifest(self, revision_id: UUID) -> tuple[bytes, RevisionManifest | Revision]:
        raw = self._read_committed_bytes(revision_id, "manifest.json")
        try:
            payload = decode_json_object(raw)
        except ValueError:
            raise InvalidDataError("committed manifest is invalid") from None
        version = payload.get("schema_version")
        if type(version) is not int:
            raise InvalidDataError("committed manifest version is invalid")
        if version == 1:
            try:
                manifest = RevisionManifest.model_validate(payload)
            except ValidationError:
                raise InvalidDataError("committed manifest is invalid") from None
            return raw, manifest
        if version == 2:
            try:
                revision = Revision.model_validate(payload)
            except ValidationError:
                raise InvalidDataError("committed revision manifest is invalid") from None
            if encode_json(revision) != raw:
                raise InvalidDataError("committed revision manifest is not canonical")
            return raw, revision
        raise InvalidDataError("committed manifest version is unsupported")

    def _read_bundle(
        self,
        revision_id: UUID,
        parent_revision_id: UUID | None,
    ) -> _StoredBundle:
        _, manifest = self._read_manifest(revision_id)
        if isinstance(manifest, RevisionManifest):
            storyboard_bytes = self._read_committed_bytes(revision_id, "storyboard.json")
            try:
                storyboard = Storyboard.model_validate_json(storyboard_bytes)
            except (ValidationError, ValueError):
                raise InvalidDataError("committed revision data is invalid") from None
            canonical = encode_v1_json(storyboard)
            if storyboard_bytes != canonical:
                raise InvalidDataError("committed storyboard is not canonical")
            self._check_identity(manifest, revision_id, parent_revision_id)
            if manifest.storyboard_sha256 != hashlib.sha256(canonical).hexdigest():
                raise InvalidDataError("committed storyboard digest does not match")
            _LOGGER.debug(
                "revision loaded",
                extra={
                    "event": "revision_loaded",
                    "project_id": str(self._descriptor.project_id),
                    "revision_id": str(revision_id),
                    "version": 1,
                },
            )
            return _StoredBundle(
                manifest=manifest,
                storyboard_bytes=storyboard_bytes,
                storyboard=storyboard,
                project=None,
                assets=None,
                editor_map=None,
            )

        return self._read_v2_bundle(revision_id, parent_revision_id, manifest)

    def _read_v2_bundle(
        self,
        revision_id: UUID,
        parent_revision_id: UUID | None,
        revision: Revision,
    ) -> _StoredBundle:
        if (
            revision.project_id != self._descriptor.project_id
            or revision.revision_id != revision_id
            or revision.parent_revision_id != parent_revision_id
        ):
            raise InvalidDataError("committed revision identity does not match")

        storyboard_bytes = self._read_committed_bytes(revision_id, "storyboard.json")
        project = self._decode_committed_project(storyboard_bytes)
        if encode_project(project) != storyboard_bytes:
            raise InvalidDataError("committed storyboard is not canonical")
        if revision.storyboard_sha256 != hashlib.sha256(storyboard_bytes).hexdigest():
            raise InvalidDataError("committed storyboard digest does not match")

        assets_bytes = self._read_committed_bytes(revision_id, "assets.json")
        try:
            assets = AssetManifest.model_validate(decode_json_object(assets_bytes))
        except (ValidationError, ValueError):
            raise InvalidDataError("committed asset manifest is invalid") from None
        if encode_json(assets) != assets_bytes:
            raise InvalidDataError("committed asset manifest is not canonical")
        if (
            revision.assets_sha256 != hashlib.sha256(assets_bytes).hexdigest()
            or assets.project_id != self._descriptor.project_id
            or assets.revision_id != revision_id
        ):
            raise InvalidDataError("committed asset manifest does not match")

        editor_bytes = self._read_committed_bytes(revision_id, "editor-map.json")
        try:
            editor_map = EditorMap.model_validate(decode_json_object(editor_bytes))
        except (ValidationError, ValueError):
            raise InvalidDataError("committed editor map is invalid") from None
        if encode_json(editor_map) != editor_bytes:
            raise InvalidDataError("committed editor map is not canonical")
        if (
            revision.editor_map_sha256 != hashlib.sha256(editor_bytes).hexdigest()
            or editor_map.project_id != self._descriptor.project_id
            or editor_map.revision_id != revision_id
        ):
            raise InvalidDataError("committed editor map does not match")

        try:
            validate_revision(project, revision)
            validate_asset_links(project, assets)
            validate_editor_map(project, assets, editor_map)
        except ValueError:
            raise InvalidDataError("committed revision links are invalid") from None

        _LOGGER.debug(
            "revision loaded",
            extra={
                "event": "revision_loaded",
                "project_id": str(self._descriptor.project_id),
                "revision_id": str(revision_id),
                "version": 2,
            },
        )
        return _StoredBundle(
            manifest=revision,
            storyboard_bytes=storyboard_bytes,
            storyboard=None,
            project=project,
            assets=assets,
            editor_map=editor_map,
        )

    def _check_identity(
        self,
        manifest: RevisionManifest,
        revision_id: UUID,
        parent_revision_id: UUID | None,
    ) -> None:
        if (
            manifest.project_id != self._descriptor.project_id
            or manifest.revision_id != revision_id
            or manifest.parent_revision_id != parent_revision_id
        ):
            raise InvalidDataError("committed revision identity does not match")

    def _publish_or_reuse(self, relative: str, data: bytes) -> None:
        path = owned_path(self._workspace.root, relative)
        try:
            status = path.stat()
        except FileNotFoundError:
            status = None
        except OSError:
            raise StorageError("revision file could not be read") from None

        if status is not None:
            if not stat.S_ISREG(status.st_mode):
                raise InvalidDataError("revision file is not regular")
            try:
                existing = path.read_bytes()
            except OSError:
                raise StorageError("revision file could not be read") from None
            if existing != data:
                raise RevisionConflictError("revision file already exists with other bytes")
            return

        try:
            publish_exclusive(path, data)
        except FileExistsError:
            if not _is_regular(path):
                raise InvalidDataError("revision file is not regular") from None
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
        try:
            validated_storyboard = Storyboard.model_validate(
                storyboard.model_dump(mode="python", round_trip=True, warnings="error")
            )
            refs = [
                ArtifactRef.model_validate(ref.model_dump(mode="python", round_trip=True))
                for ref in artifacts
            ]
        except (ValidationError, ValueError, TypeError):
            raise InvalidDataError("legacy revision failed write validation") from None

        canonical = encode_v1_json(validated_storyboard)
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
                    bundle = self._read_bundle(revision_id, stored_parent)
                    if isinstance(bundle.manifest, RevisionManifest):
                        assert bundle.storyboard is not None
                        if (
                            encode_v1_json(bundle.storyboard) == canonical
                            and bundle.manifest.artifacts == refs
                        ):
                            connection.rollback()
                            self._log_reused(revision_id)
                            return bundle.manifest
                    self._log_conflict(revision_id)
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
                    self._log_conflict(revision_id)
                    raise RevisionConflictError("revision head changed")

                if expected_head is not None:
                    parent_row = connection.execute(
                        "SELECT parent_revision_id FROM revision WHERE revision_id = ?",
                        (str(expected_head),),
                    ).fetchone()
                    if parent_row is None:
                        raise StorageError("publication state is missing")
                    parent_bundle = self._read_bundle(expected_head, _parse_uuid(parent_row[0]))
                    if isinstance(parent_bundle.manifest, Revision):
                        self._log_conflict(revision_id)
                        raise RevisionConflictError("cannot publish a v1 child of a v2 head")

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
                self._revision_directory(revision_id)
                self._publish_or_reuse(
                    self._relative(revision_id, "manifest.json"), encode_v1_json(manifest)
                )
                self._publish_or_reuse(self._relative(revision_id, "storyboard.json"), canonical)

                self._insert_and_advance(connection, revision_id, expected_head)
                _LOGGER.info(
                    "revision committed",
                    extra={
                        "event": "revision_committed",
                        "project_id": str(self._descriptor.project_id),
                        "revision_id": str(revision_id),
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

    def _commit_project(
        self,
        expected_head: UUID | None,
        revision_id: UUID,
        project: Project,
        assets: AssetManifest,
        editor_map: EditorMap,
        origin: RevisionOrigin,
        reviews: Sequence[ReviewDecision],
        verifier: ArtifactVerifier,
        concept_approval: ConceptApprovalPublication | None,
    ) -> Revision:
        try:
            project = _as_project(validated_for_write(project))
            assets = _as_assets(validated_for_write(assets))
            editor_map = _as_editor_map(validated_for_write(editor_map))
            validated_reviews = tuple(_as_review(validated_for_write(review)) for review in reviews)
            if project.id != self._descriptor.project_id:
                raise ValueError("project id does not match descriptor")
            if (
                assets.project_id != self._descriptor.project_id
                or assets.revision_id != revision_id
            ):
                raise ValueError("asset manifest identity does not match")
            if (
                editor_map.project_id != self._descriptor.project_id
                or editor_map.revision_id != revision_id
            ):
                raise ValueError("editor map identity does not match")

            storyboard_bytes = encode_project(project)
            assets_bytes = encode_json(assets)
            editor_bytes = encode_json(editor_map)
            revision = Revision(
                schema_version=2,
                project_id=self._descriptor.project_id,
                revision_id=revision_id,
                parent_revision_id=expected_head,
                storyboard_sha256=hashlib.sha256(storyboard_bytes).hexdigest(),
                assets_sha256=hashlib.sha256(assets_bytes).hexdigest(),
                editor_map_sha256=hashlib.sha256(editor_bytes).hexdigest(),
                origin=origin,
                reviews=validated_reviews,
            )
            validate_revision(project, revision)
        except (ValidationError, ValueError, TypeError):
            _LOGGER.warning(
                "revision invalid",
                extra={
                    "event": "revision_invalid",
                    "project_id": str(self._descriptor.project_id),
                    "revision_id": str(revision_id),
                    "error_code": "invalid_data",
                },
            )
            raise InvalidDataError("revision failed write validation") from None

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
                    stored = self._read_bundle(revision_id, stored_parent)
                    if (
                        isinstance(stored.manifest, Revision)
                        and _revision_payload_equal(stored.manifest, revision)
                        and stored.project == project
                        and stored.assets == assets
                        and stored.editor_map == editor_map
                    ):
                        connection.rollback()
                        self._log_reused(revision_id)
                        return stored.manifest
                    self._log_conflict(revision_id)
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
                    self._log_conflict(revision_id)
                    raise RevisionConflictError("revision head changed")

                parent_bundle: _StoredBundle | None = None
                if expected_head is not None:
                    parent_row = connection.execute(
                        "SELECT parent_revision_id FROM revision WHERE revision_id = ?",
                        (str(expected_head),),
                    ).fetchone()
                    if parent_row is None:
                        raise StorageError("publication state is missing")
                    parent_bundle = self._read_bundle(expected_head, _parse_uuid(parent_row[0]))

                self._validate_publication(
                    project,
                    assets,
                    editor_map,
                    revision,
                    parent_bundle,
                    origin,
                    verifier,
                    concept_approval,
                )

                self._revision_directory(revision_id)
                self._publish_or_reuse(
                    self._relative(revision_id, "manifest.json"), encode_json(revision)
                )
                self._publish_or_reuse(
                    self._relative(revision_id, "storyboard.json"), storyboard_bytes
                )
                self._publish_or_reuse(self._relative(revision_id, "assets.json"), assets_bytes)
                self._publish_or_reuse(self._relative(revision_id, "editor-map.json"), editor_bytes)

                self._insert_and_advance(connection, revision_id, expected_head)
                _LOGGER.info(
                    "revision committed",
                    extra={
                        "event": "revision_committed",
                        "project_id": str(self._descriptor.project_id),
                        "revision_id": str(revision_id),
                        "version": 2,
                    },
                )
                return revision
            except sqlite3.Error:
                connection.rollback()
                raise StorageError("database operation failed") from None
            except BaseException:
                connection.rollback()
                raise
        finally:
            connection.close()

    def _validate_publication(
        self,
        project: Project,
        assets: AssetManifest,
        editor_map: EditorMap,
        revision: Revision,
        parent: _StoredBundle | None,
        origin: RevisionOrigin,
        verifier: ArtifactVerifier,
        concept_approval: ConceptApprovalPublication | None,
    ) -> None:
        parent_assets = None if parent is None else parent.assets
        parent_editor = None if parent is None else parent.editor_map
        try:
            validate_revision(project, revision)
            validate_asset_links(
                project,
                assets,
                parent_assets=parent_assets,
                check_new_targets=True,
            )
            validate_editor_map(project, assets, editor_map)
            validate_editor_transition(project, assets, parent_editor, editor_map, origin)
            _validate_cumulative_assets(parent_assets, assets)
            _validate_concept_publication(parent_assets, assets, revision, concept_approval)
            self._validate_sources(parent_assets, assets)
            self._verify_assets(parent_assets, assets, editor_map, verifier)
            self._check_working_files(parent_editor, editor_map)
        except (ValidationError, ValueError):
            _LOGGER.warning(
                "revision invalid",
                extra={
                    "event": "revision_invalid",
                    "project_id": str(self._descriptor.project_id),
                    "revision_id": str(revision.revision_id),
                    "error_code": "invalid_data",
                },
            )
            raise InvalidDataError("revision references are invalid") from None
        _LOGGER.debug(
            "revision validated",
            extra={
                "event": "revision_validated",
                "project_id": str(self._descriptor.project_id),
                "revision_id": str(revision.revision_id),
                "version": 2,
            },
        )

    def _validate_sources(
        self,
        parent: AssetManifest | None,
        assets: AssetManifest,
    ) -> None:
        parent_sources = (
            set()
            if parent is None
            else {(source.source_id, source.sha256) for source in parent.sources}
        )
        for source in assets.sources:
            if (source.source_id, source.sha256) in parent_sources:
                continue
            normalized = load_visual_source(self._workspace, source.path)
            if normalized.source_record != source:
                raise ValueError("visual source does not match its import")
            normalized_record = _catalog_record(
                assets,
                source.kind,
                source.source_id,
                normalized.record.version,
            )
            if normalized_record is None or normalized_record != normalized.record:
                raise ValueError("normalized visual record does not match the catalog")

        parent_catalog = _catalog_keys(parent)
        new_source_pairs = {
            (item.source_id, item.sha256) for item in assets.sources
        } - parent_sources
        for kind, records in _catalog_collections(assets):
            if kind not in {"character", "location", "brief"}:
                continue
            parent_keys = parent_catalog.get(kind, set())
            for catalog_record in records:
                if (catalog_record.id, catalog_record.version) in parent_keys:
                    continue
                provenance = catalog_record.source
                if (
                    provenance.kind == "authored"
                    and provenance.source_id == catalog_record.id
                    and provenance.source_sha256 is not None
                    and (provenance.source_id, provenance.source_sha256) not in new_source_pairs
                ):
                    raise ValueError("new source-backed record lacks a source import")

    def _verify_assets(
        self,
        parent: AssetManifest | None,
        assets: AssetManifest,
        editor_map: EditorMap,
        verifier: ArtifactVerifier,
    ) -> None:
        parent_blobs: set[tuple[UUID, int]] = set()
        parent_artifacts: set[tuple[UUID, int]] = set()
        if parent is not None:
            parent_blobs = {
                (record.id, record.version) for record in (*parent.references, *parent.concepts)
            }
            parent_artifacts = {
                (record.id, record.version) for record in (*parent.renders, *parent.pages)
            }

        for reference in assets.references:
            if (reference.id, reference.version) not in parent_blobs:
                verifier.verify_catalog_blob(reference.blob)
        for concept in assets.concepts:
            if (concept.id, concept.version) not in parent_blobs:
                verifier.verify_catalog_blob(concept.blob)
        for render in assets.renders:
            if (render.id, render.version) not in parent_artifacts:
                verifier.verify(render.artifact)
        for artifact_page in assets.pages:
            if (artifact_page.id, artifact_page.version) not in parent_artifacts:
                verifier.verify(artifact_page.artifact)

        page_artifacts = {(page.id, page.version): page for page in assets.pages}
        for page in editor_map.pages:
            if page.ora is None:
                continue
            mapped = page_artifacts.get((page.ora.page_artifact.id, page.ora.page_artifact.version))
            if mapped is None:
                raise ValueError("mapped ORA page artifact is missing")
            verifier.verify(mapped.artifact)

    def _check_working_files(
        self,
        parent: EditorMap | None,
        editor_map: EditorMap,
    ) -> None:
        parent_pages = {} if parent is None else {page.page_id: page for page in parent.pages}
        for page in editor_map.pages:
            working = page.working
            if working is None:
                continue
            previous = parent_pages.get(page.page_id)
            if previous is not None and previous.working == working:
                continue
            path = owned_path(self._workspace.root, working.path)
            try:
                status = path.stat()
            except FileNotFoundError:
                raise InvalidDataError("working document is missing") from None
            except OSError:
                raise StorageError("working document could not be inspected") from None
            if not stat.S_ISREG(status.st_mode):
                raise InvalidDataError("working document is not a regular file")

    def _insert_and_advance(
        self,
        connection: sqlite3.Connection,
        revision_id: UUID,
        expected_head: UUID | None,
    ) -> None:
        connection.execute(
            "INSERT INTO revision (revision_id, parent_revision_id) VALUES (?, ?)",
            (str(revision_id), None if expected_head is None else str(expected_head)),
        )
        updated = connection.execute(
            "UPDATE project SET head_revision_id = ? WHERE singleton = 1 AND head_revision_id IS ?",
            (str(revision_id), None if expected_head is None else str(expected_head)),
        )
        if updated.rowcount != 1:
            raise RevisionConflictError("revision head changed")
        connection.commit()

    def _log_reused(self, revision_id: UUID) -> None:
        _LOGGER.debug(
            "revision reused",
            extra={
                "event": "revision_reused",
                "project_id": str(self._descriptor.project_id),
                "revision_id": str(revision_id),
            },
        )

    def _log_conflict(self, revision_id: UUID) -> None:
        _LOGGER.debug(
            "revision conflict",
            extra={
                "event": "revision_conflict",
                "project_id": str(self._descriptor.project_id),
                "revision_id": str(revision_id),
                "error_code": "revision_conflict",
            },
        )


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


class _SQLiteProjectRevisionTransaction:
    def __init__(
        self,
        store: SQLiteProjectStore,
        expected_head: UUID | None,
        verifier: ArtifactVerifier,
    ) -> None:
        self._store = store
        self._expected_head = expected_head
        self._verifier = verifier

    def commit(
        self,
        revision_id: UUID,
        project: Project,
        assets: AssetManifest,
        editor_map: EditorMap,
        *,
        origin: RevisionOrigin,
        reviews: Sequence[ReviewDecision] = (),
        concept_approval: ConceptApprovalPublication | None = None,
    ) -> Revision:
        return self._store._commit_project(
            self._expected_head,
            revision_id,
            project,
            assets,
            editor_map,
            origin,
            reviews,
            self._verifier,
            concept_approval,
        )


def _revision_payload_equal(left: Revision, right: Revision) -> bool:
    return (
        left.schema_version == right.schema_version
        and left.project_id == right.project_id
        and left.revision_id == right.revision_id
        and left.storyboard_sha256 == right.storyboard_sha256
        and left.assets_sha256 == right.assets_sha256
        and left.editor_map_sha256 == right.editor_map_sha256
        and left.origin == right.origin
        and left.reviews == right.reviews
    )


def _as_project(model: object) -> Project:
    if not isinstance(model, Project):
        raise ValueError("project validation produced another type")
    return model


def _as_assets(model: object) -> AssetManifest:
    if not isinstance(model, AssetManifest):
        raise ValueError("asset validation produced another type")
    return model


def _as_editor_map(model: object) -> EditorMap:
    if not isinstance(model, EditorMap):
        raise ValueError("editor map validation produced another type")
    return model


def _as_review(model: object) -> ReviewDecision:
    if not isinstance(model, ReviewDecision):
        raise ValueError("review validation produced another type")
    return model


def _catalog_collections(
    assets: AssetManifest,
) -> tuple[tuple[str, Sequence[CatalogRecord]], ...]:
    bible = assets.visual_bible
    return (
        ("character", bible.characters),
        ("appearance", bible.appearances),
        ("location", bible.locations),
        ("prop", bible.props),
        ("brief", bible.briefs),
        ("variant", bible.variants),
        ("approval", bible.approvals),
        ("entry", bible.entries),
    )


def _catalog_keys(parent: AssetManifest | None) -> dict[str, set[tuple[UUID, int]]]:
    if parent is None:
        return {}
    keys: dict[str, set[tuple[UUID, int]]] = {}
    for kind, records in _catalog_collections(parent):
        keys[kind] = {_record_key(record) for record in records}
    return keys


def _catalog_record(
    assets: AssetManifest,
    kind: str,
    identifier: UUID,
    version: int,
) -> Character | Location | ConceptBrief | None:
    collections: Mapping[str, Sequence[Character | Location | ConceptBrief]] = {
        "character": assets.visual_bible.characters,
        "location": assets.visual_bible.locations,
        "brief": assets.visual_bible.briefs,
    }
    for record in collections[kind]:
        if record.id == identifier and record.version == version:
            return record
    return None


def _entry_ref(entry: VisualBibleEntry) -> VersionRef:
    return VersionRef(id=entry.id, version=entry.version)


def _validate_concept_publication(
    parent: AssetManifest | None,
    child: AssetManifest,
    revision: Revision,
    authorization: ConceptApprovalPublication | None,
) -> None:
    old_entries = () if parent is None else parent.visual_bible.entries
    new_entries = child.visual_bible.entries
    managed = managed_approval_entries(child)
    managed_slots = {logical_slot(entry.subject).model_dump_json() for entry in managed}
    before = {
        logical_slot(entry.subject).model_dump_json(): entry
        for entry in active_entries(old_entries)
    }
    after = {
        logical_slot(entry.subject).model_dump_json(): entry
        for entry in active_entries(new_entries)
    }
    changes = [key for key in managed_slots if before.get(key) != after.get(key)]
    old_versions = {(entry.id, entry.version) for entry in old_entries}
    added_managed = [entry for entry in managed if (entry.id, entry.version) not in old_versions]
    if not changes and not added_managed:
        if authorization is not None:
            raise ValueError("concept approval authorization did not publish a design")
        return
    if (
        authorization is None
        or revision.origin != "artist"
        or revision.revision_id != approval_revision_id(authorization.decision_id)
        or len(changes) != 1
        or len(added_managed) != 1
        or revision.reviews
    ):
        raise ValueError("managed concept approval requires exact authorization")
    slot = changes[0]
    added = added_managed[0]
    prior = before.get(slot)
    expected_prior = None if prior is None else _entry_ref(prior)
    previous_version = max(
        (entry.version for entry in old_entries if entry.id == added.id), default=0
    )
    if (
        after.get(slot) != added
        or authorization.old_entry != expected_prior
        or authorization.new_entry != _entry_ref(added)
        or added.source != SourceProvenance(kind="authored")
        or (prior is not None and added.id != prior.id)
        or added.version != previous_version + 1
        or added.approval != VersionRef(id=authorization.decision_id, version=1)
    ):
        raise ValueError("concept approval version does not match the authorization")
    assert added.approval is not None
    approval = next(
        item
        for item in child.visual_bible.approvals
        if (item.id, item.version) == version_key(added.approval)
    )
    if (
        approval.variant != authorization.variant
        or approval.source != SourceProvenance(kind="authored")
        or (
            parent is not None
            and any(
                item.id == approval.id or item.variant == approval.variant
                for item in parent.visual_bible.approvals
            )
        )
    ):
        raise ValueError("concept approval must introduce a new human decision")


def _validate_cumulative_assets(
    parent: AssetManifest | None,
    child: AssetManifest,
) -> None:
    parent = parent or AssetManifest(
        schema_version=1,
        project_id=child.project_id,
        revision_id=child.revision_id,
    )
    _check_immutable_sources(parent.sources, child.sources)
    for kind, parent_records, child_records in (
        ("references", parent.references, child.references),
        ("concepts", parent.concepts, child.concepts),
        ("renders", parent.renders, child.renders),
        ("pages", parent.pages, child.pages),
        ("characters", parent.visual_bible.characters, child.visual_bible.characters),
        ("appearances", parent.visual_bible.appearances, child.visual_bible.appearances),
        ("locations", parent.visual_bible.locations, child.visual_bible.locations),
        ("props", parent.visual_bible.props, child.visual_bible.props),
        ("briefs", parent.visual_bible.briefs, child.visual_bible.briefs),
        ("variants", parent.visual_bible.variants, child.visual_bible.variants),
        ("approvals", parent.visual_bible.approvals, child.visual_bible.approvals),
        ("entries", parent.visual_bible.entries, child.visual_bible.entries),
    ):
        _check_immutable_records(kind, parent_records, child_records)
        _check_version_sequence(kind, child_records)

    _check_blob_rebindings(parent, child)
    _check_artifact_rebindings(parent, child)


def _source_key(record: SourceRecord) -> tuple[UUID, str]:
    return (record.source_id, record.sha256)


def _record_key(record: object) -> tuple[UUID, int]:
    identifier = getattr(record, "id", None)
    version = getattr(record, "version", None)
    assert isinstance(identifier, UUID)
    assert isinstance(version, int)
    return (identifier, version)


def _check_immutable_sources(
    parent_records: Sequence[SourceRecord],
    child_records: Sequence[SourceRecord],
) -> None:
    parent_keys = {_source_key(record): record for record in parent_records}
    child_keys = {_source_key(record): record for record in child_records}
    for record_key, record in parent_keys.items():
        if child_keys.get(record_key) != record:
            raise ValueError("sources: history_changed")


def _check_immutable_records(
    kind: str,
    parent_records: Sequence[object],
    child_records: Sequence[object],
) -> None:
    parent_keys = {_record_key(record): record for record in parent_records}
    child_keys = {_record_key(record): record for record in child_records}
    for record_key, record in parent_keys.items():
        if child_keys.get(record_key) != record:
            raise ValueError(f"{kind}: history_changed")


def _check_version_sequence(kind: str, records: Sequence[object]) -> None:
    versions: dict[UUID, set[int]] = {}
    for record in records:
        identifier, version = _record_key(record)
        versions.setdefault(identifier, set()).add(version)
    for identifier, numbers in versions.items():
        if min(numbers) != 1:
            raise ValueError(f"{kind}: version_gap")
        if numbers != set(range(1, max(numbers) + 1)):
            raise ValueError(f"{kind}: version_gap")
        del identifier


def _check_blob_rebindings(parent: AssetManifest, child: AssetManifest) -> None:
    parent_blobs = [record.blob for record in parent.references] + [
        record.blob for record in parent.concepts
    ]
    child_blobs = [record.blob for record in child.references] + [
        record.blob for record in child.concepts
    ]
    _check_rebindings(parent_blobs, child_blobs)


def _check_artifact_rebindings(parent: AssetManifest, child: AssetManifest) -> None:
    parent_artifacts = [record.artifact for record in parent.renders] + [
        record.artifact for record in parent.pages
    ]
    child_artifacts = [record.artifact for record in child.renders] + [
        record.artifact for record in child.pages
    ]
    _check_rebindings(parent_artifacts, child_artifacts)


def _check_rebindings(
    parent: Sequence[CatalogBlobRef | ArtifactRef],
    child: Sequence[CatalogBlobRef | ArtifactRef],
) -> None:
    for new in child:
        for old in parent:
            if isinstance(new, CatalogBlobRef) and isinstance(old, CatalogBlobRef):
                if (new.blob_id == old.blob_id or new.path == old.path) and new != old:
                    raise ValueError("asset: rebound")
            elif isinstance(new, ArtifactRef) and isinstance(old, ArtifactRef):
                if (new.artifact_id == old.artifact_id or new.path == old.path) and new != old:
                    raise ValueError("artifact: rebound")
