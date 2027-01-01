"""Project-scoped SQLite runtime storage for durable chapter workflows.

Three files live under ``.nemu``:

* ``workflow-gate.sqlite3`` serializes runtime operations for one project.
* ``workflow-effects.sqlite3`` stores immutable run inputs and effect receipts.
* ``workflow-checkpoints.sqlite3`` is owned by the official LangGraph saver.

Publication state in ``state.sqlite3`` is never opened or modified here.
"""

from __future__ import annotations

import hashlib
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

from nemu_graph.domain.concepts import ConceptRegistrationV1, concept_digest
from nemu_graph.domain.continuity import (
    ContinuityArtifactV1,
    continuity_artifact_digest,
    decode_continuity_artifact,
    encode_continuity_artifact,
)
from nemu_graph.domain.panel_direction import (
    MAX_PAGE_DIRECTION_BYTES,
    MAX_SEED_BYTES,
    PANEL_DIRECTION_SCHEMA_VERSION,
    DirectionPageSeedV1,
    PageDirectionV1,
    PanelDirectionManifestV1,
    decode_direction_seed,
    decode_page_direction,
    decode_panel_direction_manifest,
    direction_seed_digest,
    encode_direction_seed,
    encode_page_direction,
    encode_panel_direction_manifest,
    manifest_digest,
    page_direction_digest,
)
from nemu_graph.domain.story_plan import (
    STORY_PLAN_SCHEMA_VERSION,
    StoryPlan,
    StoryPlanOptions,
    decode_story_plan,
    encode_story_plan,
    story_plan_digest,
)
from nemu_graph.errors import (
    DirectionNotReadyError,
    InvalidDataError,
    NemuError,
    NotFoundError,
    ProviderRateLimitedError,
    StorageError,
    WorkflowBusyError,
    WorkflowConflictError,
)
from nemu_graph.repositories.concept_sqlite import (
    CONCEPT_PROGRESS_TABLES,
    SQLiteConceptStore,
    install_concept_schema,
    read_registration,
    registration_payload,
    validate_concept_schema,
)
from nemu_graph.repositories.workspace import Workspace, owned_path
from nemu_graph.services.workflow_effects import (
    CONCEPT_EFFECT_BINDING_VERSION,
    CONTINUITY_RECIPE_REVISION,
    DIRECTION_EFFECT_BINDING_VERSION,
    GENERATION_CONCEPT_STORAGE_VERSION,
    GENERATION_CONTINUITY_STORAGE_VERSION,
    GENERATION_DIRECTION_STORAGE_VERSION,
    GENERATION_LEDGER_STORAGE_VERSION,
    GENERATION_METRICS_STORAGE_VERSION,
    GENERATION_STAGE_STORAGE_VERSION,
    GENERATION_STORY_PLAN_STORAGE_VERSION,
    MAX_EFFECT_PAYLOAD_BYTES,
    MAX_STORY_PLAN_ARTIFACT_BYTES,
    STORAGE_SCHEMA_VERSION,
    AttemptRecord,
    ConceptRunInputsV1,
    ContinuityRunInputs,
    DirectionRunInputsV1,
    EffectReceipt,
    GenerationBinding,
    GenerationCache,
    GenerationProgress,
    GenerationResult,
    GenerationStageStart,
    GenerationUnitRecord,
    PanelDirectionRegistrationV1,
    PublishedContinuity,
    PublishedDirection,
    RetryReason,
    Stage,
    StartWorkflow,
    StoryPlanFailure,
    StoryPlanParseRecord,
    StoryPlanRef,
    canonical_json_bytes,
    canonical_uuid,
    compute_effect_key,
    decode_payload,
    derive_artifact_id,
)

_LOGGER = logging.getLogger("nemu_graph.repositories.workflow_sqlite")

_CHECKPOINT_APPLICATION_ID = 0x4E475743
_GATE_TIMEOUT_MS = 2000
_DATABASE_TIMEOUT_MS = 5000
_RUN_SCHEMA_VERSION = 1
_RUN_SCHEMA_VERSION_STRUCTURED = 2
_RUN_SCHEMA_VERSION_STORY_PLAN = 3
_RUN_SCHEMA_VERSION_CONTINUITY = 4
_RUN_SCHEMA_VERSION_CONCEPT = 5
_RUN_SCHEMA_VERSION_DIRECTION = 6

_EFFECTS_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS workflow_run (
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
    CREATE TABLE IF NOT EXISTS workflow_effect (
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
    "CREATE INDEX IF NOT EXISTS workflow_effect_run_idx ON workflow_effect (run_id)",
)

_GENERATION_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS workflow_generation_binding (
        run_id TEXT NOT NULL PRIMARY KEY,
        schema_version INTEGER NOT NULL,
        generation_mode TEXT NOT NULL,
        source_kind TEXT NOT NULL,
        source_sha256 TEXT NOT NULL,
        policy_fingerprint TEXT NOT NULL,
        policy_json BLOB NOT NULL,
        story_options_json BLOB NOT NULL DEFAULT X'',
        recipe_revision INTEGER NOT NULL DEFAULT 0,
        FOREIGN KEY (run_id) REFERENCES workflow_run(run_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_generation_cache (
        cache_key TEXT NOT NULL PRIMARY KEY,
        schema_version INTEGER NOT NULL,
        contract_version INTEGER NOT NULL,
        output_sha256 TEXT NOT NULL,
        payload BLOB NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_generation_result (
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
    "CREATE INDEX IF NOT EXISTS workflow_generation_result_run_idx ON workflow_generation_result (run_id)",
    """
    CREATE TABLE IF NOT EXISTS workflow_generation_attempt (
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
    "CREATE INDEX IF NOT EXISTS workflow_generation_attempt_run_idx ON workflow_generation_attempt (run_id)",
    "CREATE INDEX IF NOT EXISTS workflow_generation_attempt_started_idx "
    "ON workflow_generation_attempt (started_at)",
)

_STAGE_START_SCHEMA = """
    CREATE TABLE IF NOT EXISTS workflow_generation_stage_start (
        effect_key TEXT NOT NULL PRIMARY KEY,
        run_id TEXT NOT NULL,
        stage TEXT NOT NULL,
        unit_slot INTEGER NOT NULL DEFAULT 0,
        started_at TEXT NOT NULL,
        deadline_at TEXT NOT NULL,
        UNIQUE (run_id, stage, unit_slot),
        FOREIGN KEY (run_id) REFERENCES workflow_run(run_id)
    )
"""

_STORY_PLAN_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS workflow_story_plan_unit (
        run_id TEXT NOT NULL,
        graph_stage TEXT NOT NULL,
        unit_slot INTEGER NOT NULL,
        kind TEXT NOT NULL,
        effect_key TEXT NOT NULL UNIQUE,
        cache_key TEXT NOT NULL,
        input_digest TEXT NOT NULL,
        source_digest TEXT NOT NULL,
        spec_digest TEXT NOT NULL,
        input_digests BLOB NOT NULL,
        coordinates BLOB NOT NULL,
        PRIMARY KEY (run_id, graph_stage, unit_slot),
        FOREIGN KEY (run_id) REFERENCES workflow_run(run_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_story_plan_attempt_finding (
        effect_key TEXT NOT NULL,
        attempt_number INTEGER NOT NULL,
        findings BLOB NOT NULL,
        PRIMARY KEY (effect_key, attempt_number)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_story_plan_parse (
        run_id TEXT NOT NULL PRIMARY KEY,
        effect_key TEXT NOT NULL UNIQUE,
        metadata_version INTEGER NOT NULL,
        digest TEXT NOT NULL,
        payload BLOB NOT NULL,
        FOREIGN KEY (run_id) REFERENCES workflow_run(run_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_story_plan (
        plan_id TEXT NOT NULL PRIMARY KEY,
        project_id TEXT NOT NULL,
        chapter_id TEXT NOT NULL,
        base_revision_id TEXT NOT NULL,
        schema_version INTEGER NOT NULL,
        payload BLOB NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_story_plan_run (
        run_id TEXT NOT NULL PRIMARY KEY,
        effect_key TEXT NOT NULL UNIQUE,
        plan_id TEXT NOT NULL,
        FOREIGN KEY (run_id) REFERENCES workflow_run(run_id),
        FOREIGN KEY (plan_id) REFERENCES workflow_story_plan(plan_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_story_plan_failure (
        run_id TEXT NOT NULL PRIMARY KEY,
        failed_stage TEXT NOT NULL,
        error_code TEXT NOT NULL,
        findings BLOB NOT NULL,
        findings_truncated INTEGER NOT NULL,
        FOREIGN KEY (run_id) REFERENCES workflow_run(run_id)
    )
    """,
)


_CONTINUITY_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS workflow_continuity_artifact (
        continuity_id TEXT NOT NULL PRIMARY KEY,
        schema_version INTEGER NOT NULL,
        payload BLOB NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_continuity_publication (
        run_id TEXT NOT NULL PRIMARY KEY,
        effect_key TEXT NOT NULL UNIQUE,
        continuity_id TEXT NOT NULL,
        FOREIGN KEY (run_id) REFERENCES workflow_run(run_id),
        FOREIGN KEY (continuity_id) REFERENCES workflow_continuity_artifact(continuity_id)
    )
    """,
)


_DIRECTION_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS workflow_direction_seed (
        run_id TEXT NOT NULL,
        page_number INTEGER NOT NULL,
        seed_sha256 TEXT NOT NULL,
        payload BLOB NOT NULL,
        PRIMARY KEY (run_id, page_number),
        FOREIGN KEY (run_id) REFERENCES workflow_run(run_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_direction_redirect (
        run_id TEXT NOT NULL PRIMARY KEY,
        note TEXT NOT NULL,
        FOREIGN KEY (run_id) REFERENCES workflow_run(run_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_direction_manifest (
        direction_id TEXT NOT NULL PRIMARY KEY,
        schema_version INTEGER NOT NULL,
        payload BLOB NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_direction_page (
        direction_id TEXT NOT NULL,
        page_number INTEGER NOT NULL,
        page_sha256 TEXT NOT NULL,
        payload BLOB NOT NULL,
        PRIMARY KEY (direction_id, page_number),
        FOREIGN KEY (direction_id) REFERENCES workflow_direction_manifest(direction_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workflow_direction_publication (
        run_id TEXT NOT NULL PRIMARY KEY,
        effect_key TEXT NOT NULL UNIQUE,
        direction_id TEXT NOT NULL,
        parent_direction_id TEXT,
        redirected_page_number INTEGER,
        FOREIGN KEY (run_id) REFERENCES workflow_run(run_id),
        FOREIGN KEY (direction_id) REFERENCES workflow_direction_manifest(direction_id)
    )
    """,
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
    if version < 1 or version > STORAGE_SCHEMA_VERSION:
        raise StorageError("workflow effects schema version is unsupported")
    if version >= GENERATION_CONCEPT_STORAGE_VERSION:
        validate_concept_schema(connection)
    return version


def _initialize_effects(connection: sqlite3.Connection) -> None:
    try:
        connection.execute("BEGIN IMMEDIATE")
        try:
            for statement in (
                *_EFFECTS_SCHEMA,
                *_GENERATION_SCHEMA,
                _STAGE_START_SCHEMA,
                *_STORY_PLAN_SCHEMA,
                *_CONTINUITY_SCHEMA,
                *_DIRECTION_SCHEMA,
            ):
                connection.execute(statement)
            install_concept_schema(connection)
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
                if not _has_column(connection, "workflow_generation_result", "cache_lookup_ms"):
                    connection.execute(
                        "ALTER TABLE workflow_generation_result ADD COLUMN cache_lookup_ms INTEGER"
                    )
                if not _has_column(connection, "workflow_generation_result", "elapsed_ms"):
                    connection.execute(
                        "ALTER TABLE workflow_generation_result ADD COLUMN elapsed_ms INTEGER"
                    )
            if GENERATION_STAGE_STORAGE_VERSION <= version < GENERATION_STORY_PLAN_STORAGE_VERSION:
                _rebuild_stage_start_for_units(connection)
            if not _has_column(connection, "workflow_generation_binding", "story_options_json"):
                connection.execute(
                    "ALTER TABLE workflow_generation_binding ADD COLUMN "
                    "story_options_json BLOB NOT NULL DEFAULT X''"
                )
            if not _has_column(connection, "workflow_generation_binding", "recipe_revision"):
                connection.execute(
                    "ALTER TABLE workflow_generation_binding ADD COLUMN "
                    "recipe_revision INTEGER NOT NULL DEFAULT 0"
                )
            if version < GENERATION_STORY_PLAN_STORAGE_VERSION:
                for statement in _STORY_PLAN_SCHEMA:
                    connection.execute(statement)
            if version < GENERATION_CONTINUITY_STORAGE_VERSION:
                for statement in _CONTINUITY_SCHEMA:
                    connection.execute(statement)
            if version < GENERATION_CONCEPT_STORAGE_VERSION:
                install_concept_schema(connection)
            if version < GENERATION_DIRECTION_STORAGE_VERSION:
                for statement in _DIRECTION_SCHEMA:
                    connection.execute(statement)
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


def _rebuild_stage_start_for_units(connection: sqlite3.Connection) -> None:
    """Copy v4 stage starts to unit slot 0 without changing keys or timestamps."""

    if _has_column(connection, "workflow_generation_stage_start", "unit_slot"):
        return
    connection.execute(
        "ALTER TABLE workflow_generation_stage_start RENAME TO workflow_generation_stage_start_v4"
    )
    connection.execute(_STAGE_START_SCHEMA)
    connection.execute(
        "INSERT INTO workflow_generation_stage_start "
        "(effect_key, run_id, stage, unit_slot, started_at, deadline_at) "
        "SELECT effect_key, run_id, stage, 0, started_at, deadline_at "
        "FROM workflow_generation_stage_start_v4"
    )
    connection.execute("DROP TABLE workflow_generation_stage_start_v4")


def _has_column(connection: sqlite3.Connection, table: str, column: str) -> bool:
    try:
        rows = connection.execute(f"PRAGMA table_info({table})").fetchall()
    except sqlite3.Error:
        return False
    return any(str(row[1]) == column for row in rows)


def _registry_count(connection: sqlite3.Connection) -> int:
    row = connection.execute("SELECT COUNT(*) FROM workflow_run").fetchone()
    return 0 if row is None else int(row[0])


def _has_any_progress(
    connection: sqlite3.Connection, schema_version: int, *, review_progress: bool = False
) -> bool:
    if review_progress:
        return True
    query = "SELECT 1 FROM workflow_effect"
    if schema_version >= GENERATION_LEDGER_STORAGE_VERSION:
        query += (
            " UNION ALL SELECT 1 FROM workflow_generation_attempt"
            " UNION ALL SELECT 1 FROM workflow_generation_result"
        )
    if schema_version >= GENERATION_STAGE_STORAGE_VERSION:
        query += " UNION ALL SELECT 1 FROM workflow_generation_stage_start"
    if schema_version >= GENERATION_STORY_PLAN_STORAGE_VERSION:
        query += (
            " UNION ALL SELECT 1 FROM workflow_story_plan_unit"
            " UNION ALL SELECT 1 FROM workflow_story_plan_parse"
            " UNION ALL SELECT 1 FROM workflow_story_plan_run"
            " UNION ALL SELECT 1 FROM workflow_story_plan_failure"
        )
    if schema_version >= GENERATION_CONTINUITY_STORAGE_VERSION:
        query += " UNION ALL SELECT 1 FROM workflow_continuity_publication"
    if schema_version >= GENERATION_CONCEPT_STORAGE_VERSION:
        query += "".join(f" UNION ALL SELECT 1 FROM {table}" for table in CONCEPT_PROGRESS_TABLES)
    if schema_version >= GENERATION_DIRECTION_STORAGE_VERSION:
        query += (
            " UNION ALL SELECT 1 FROM workflow_direction_seed"
            " UNION ALL SELECT 1 FROM workflow_direction_manifest"
            " UNION ALL SELECT 1 FROM workflow_direction_page"
            " UNION ALL SELECT 1 FROM workflow_direction_publication"
        )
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


def _insert_direction_registration(
    connection: sqlite3.Connection,
    run_id: UUID,
    registration: PanelDirectionRegistrationV1,
) -> None:
    row = connection.execute(
        "SELECT request_json FROM workflow_run WHERE run_id = ?", (str(run_id),)
    ).fetchone()
    if row is None:
        raise StorageError("direction run is not registered")
    request = _decode_request(bytes(row["request_json"]))
    inputs = request.direction
    if inputs is None or request.generation_mode != "panel-direction":
        raise InvalidDataError("direction registration requires a direction run")
    if len(registration.seeds) != len(inputs.seed_digests):
        raise InvalidDataError("direction seeds do not match the run")
    for seed, selector in zip(registration.seeds, inputs.seed_digests, strict=True):
        if seed.page_number != selector.page_number:
            raise InvalidDataError("direction seed page does not match the run")
        if (
            seed.project_id != request.project_id
            or seed.chapter_id != request.chapter_id
            or seed.base_revision_id != request.revision_id
            or seed.visual_revision_id != inputs.visual_revision_id
            or seed.story_plan_id != inputs.story_plan_id
            or seed.continuity_id != inputs.continuity_id
            or seed.page_count != len(registration.seeds)
        ):
            raise InvalidDataError("direction seed scope does not match the run")
        payload = encode_direction_seed(seed)
        if direction_seed_digest(payload) != selector.seed_sha256:
            raise InvalidDataError("direction seed digest does not match the run")
        if len(payload) > MAX_SEED_BYTES:
            raise InvalidDataError("direction seed is too large")
        existing = connection.execute(
            "SELECT seed_sha256, payload FROM workflow_direction_seed "
            "WHERE run_id = ? AND page_number = ?",
            (str(run_id), seed.page_number),
        ).fetchone()
        if existing is not None:
            if (
                str(existing["seed_sha256"]) != selector.seed_sha256
                or bytes(existing["payload"]) != payload
            ):
                raise StorageError("direction seed conflicts with stored data")
            continue
        connection.execute(
            "INSERT INTO workflow_direction_seed (run_id, page_number, seed_sha256, payload) "
            "VALUES (?, ?, ?, ?)",
            (str(run_id), seed.page_number, selector.seed_sha256, payload),
        )
    if registration.redirect_note is not None:
        existing_note = connection.execute(
            "SELECT note FROM workflow_direction_redirect WHERE run_id = ?", (str(run_id),)
        ).fetchone()
        if existing_note is not None:
            if str(existing_note["note"]) != registration.redirect_note:
                raise StorageError("direction redirect note conflicts with stored data")
        else:
            connection.execute(
                "INSERT INTO workflow_direction_redirect (run_id, note) VALUES (?, ?)",
                (str(run_id), registration.redirect_note),
            )


def _verify_direction_registration(
    connection: sqlite3.Connection,
    request: StartWorkflow,
    registration: PanelDirectionRegistrationV1,
) -> None:
    inputs = request.direction
    if inputs is None:
        raise StorageError("direction selectors are missing")
    for seed, selector in zip(registration.seeds, inputs.seed_digests, strict=True):
        row = connection.execute(
            "SELECT seed_sha256, payload FROM workflow_direction_seed "
            "WHERE run_id = ? AND page_number = ?",
            (str(request.run_id), seed.page_number),
        ).fetchone()
        if row is None:
            raise StorageError("direction seed is missing")
        payload = encode_direction_seed(seed)
        if str(row["seed_sha256"]) != selector.seed_sha256 or bytes(row["payload"]) != payload:
            raise WorkflowConflictError("direction seeds conflict with stored data")
    if registration.redirect_note is not None:
        row = connection.execute(
            "SELECT note FROM workflow_direction_redirect WHERE run_id = ?",
            (str(request.run_id),),
        ).fetchone()
        if row is None or str(row["note"]) != registration.redirect_note:
            raise WorkflowConflictError("direction redirect note conflicts with stored data")


class _PanelDirectionStore:
    """Content-addressed seeds, pages, manifests, and verified run links."""

    def __init__(self, connection: sqlite3.Connection, *, writable: bool) -> None:
        self._connection = connection
        self._writable = writable

    def register(
        self, run_id: UUID, registration: PanelDirectionRegistrationV1
    ) -> PanelDirectionRegistrationV1:
        if not self._writable:
            raise StorageError("direction storage is read-only")
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                _insert_direction_registration(self._connection, run_id, registration)
                self._connection.commit()
            except BaseException:
                try:
                    self._connection.rollback()
                except sqlite3.Error:
                    pass
                raise
        except sqlite3.Error:
            raise StorageError("direction seeds could not be registered") from None
        return registration

    def get_seed(
        self,
        run_id: UUID,
        page_number: int,
        *,
        expected_sha256: str | None = None,
    ) -> DirectionPageSeedV1:
        row = self._fetch(
            "SELECT seed_sha256, payload FROM workflow_direction_seed "
            "WHERE run_id = ? AND page_number = ?",
            (str(run_id), page_number),
        )
        if row is None:
            raise StorageError("direction seed is missing")
        payload = bytes(row["payload"])
        digest = direction_seed_digest(payload)
        if digest != str(row["seed_sha256"]):
            raise StorageError("direction seed digest does not match its payload")
        if expected_sha256 is not None:
            if len(expected_sha256) != 64 or any(
                character not in "0123456789abcdef" for character in expected_sha256
            ):
                raise StorageError("direction seed pin is invalid")
            if digest != expected_sha256:
                raise StorageError("direction seed does not match its manifest pin")
        try:
            seed = decode_direction_seed(payload)
        except ValueError:
            raise StorageError("direction seed is corrupt") from None
        if seed.page_number != page_number:
            raise StorageError("direction seed page does not match its record")
        if expected_sha256 is not None and encode_direction_seed(seed) != payload:
            raise StorageError("direction seed is not canonical")
        return seed

    def get_redirect_note(self, run_id: UUID) -> str | None:
        row = self._fetch(
            "SELECT note FROM workflow_direction_redirect WHERE run_id = ?",
            (str(run_id),),
        )
        return None if row is None else str(row["note"])

    def publish(
        self,
        run_id: UUID,
        effect_key: str,
        manifest: PanelDirectionManifestV1,
        pages: tuple[PageDirectionV1, ...],
    ) -> PublishedDirection:
        if not self._writable:
            raise StorageError("direction storage is read-only")
        manifest_payload = encode_panel_direction_manifest(manifest)
        direction_id = manifest_digest(manifest_payload)
        request = self.get_run_request(run_id)
        self._verify_scope(request, effect_key, manifest)
        if [page.page_number for page in pages] != list(range(1, len(manifest.pages) + 1)):
            raise InvalidDataError("direction pages are unordered")
        page_payloads: list[bytes] = []
        for page, ref in zip(pages, manifest.pages, strict=True):
            payload = encode_page_direction(page)
            if page_direction_digest(payload) != ref.page_sha256:
                raise InvalidDataError("direction page does not match its manifest")
            if len(payload) > MAX_PAGE_DIRECTION_BYTES:
                raise InvalidDataError("direction page is too large")
            page_payloads.append(payload)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                existing = self._fetch(
                    "SELECT schema_version, payload FROM workflow_direction_manifest "
                    "WHERE direction_id = ?",
                    (direction_id,),
                )
                if existing is not None:
                    if (
                        int(existing["schema_version"]) != manifest.schema_version
                        or bytes(existing["payload"]) != manifest_payload
                    ):
                        raise StorageError("direction manifest conflicts with stored data")
                else:
                    self._connection.execute(
                        "INSERT INTO workflow_direction_manifest "
                        "(direction_id, schema_version, payload) VALUES (?, ?, ?)",
                        (direction_id, manifest.schema_version, manifest_payload),
                    )
                for page, payload in zip(pages, page_payloads, strict=True):
                    stored = self._fetch(
                        "SELECT page_sha256, payload FROM workflow_direction_page "
                        "WHERE direction_id = ? AND page_number = ?",
                        (direction_id, page.page_number),
                    )
                    if stored is not None:
                        if (
                            str(stored["page_sha256"]) != page_direction_digest(payload)
                            or bytes(stored["payload"]) != payload
                        ):
                            raise StorageError("direction page conflicts with stored data")
                        continue
                    self._connection.execute(
                        "INSERT INTO workflow_direction_page "
                        "(direction_id, page_number, page_sha256, payload) VALUES (?, ?, ?, ?)",
                        (
                            direction_id,
                            page.page_number,
                            page_direction_digest(payload),
                            payload,
                        ),
                    )
                link = self._fetch(
                    "SELECT effect_key, direction_id, parent_direction_id, "
                    "redirected_page_number FROM workflow_direction_publication WHERE run_id = ?",
                    (str(run_id),),
                )
                if link is not None:
                    if (
                        str(link["effect_key"]) != effect_key
                        or str(link["direction_id"]) != direction_id
                    ):
                        raise StorageError("direction run link conflicts with stored data")
                else:
                    self._connection.execute(
                        "INSERT INTO workflow_direction_publication "
                        "(run_id, effect_key, direction_id, parent_direction_id, "
                        "redirected_page_number) VALUES (?, ?, ?, ?, ?)",
                        (
                            str(run_id),
                            effect_key,
                            direction_id,
                            manifest.parent_direction_id,
                            manifest.redirected_page_number,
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
            raise StorageError("direction publication could not be committed") from None
        return PublishedDirection(
            direction_id=direction_id,
            schema_version=manifest.schema_version,
            effect_key=effect_key,
            run_id=run_id,
            manifest=manifest,
            manifest_payload=manifest_payload,
            pages=tuple(pages),
            page_payloads=tuple(page_payloads),
        )

    def get_pending_for_run(self, run_id: UUID) -> PublishedDirection | None:
        """Internal recovery lookup: publication bytes even before a receipt."""

        link = self._fetch(
            "SELECT effect_key, direction_id FROM workflow_direction_publication WHERE run_id = ?",
            (str(run_id),),
        )
        if link is None:
            return None
        return self._read(
            str(link["direction_id"]),
            effect_key=str(link["effect_key"]),
            run_id=run_id,
        )

    def get_for_run(self, run_id: UUID) -> PublishedDirection | None:
        link = self._fetch(
            "SELECT effect_key, direction_id FROM workflow_direction_publication WHERE run_id = ?",
            (str(run_id),),
        )
        if link is None:
            return None
        effect_key = str(link["effect_key"])
        direction_id = str(link["direction_id"])
        if not self._has_receipt(run_id, effect_key, direction_id):
            raise DirectionNotReadyError()
        return self._read(direction_id, effect_key=effect_key, run_id=run_id)

    def get_by_id(self, direction_id: str) -> PublishedDirection:
        run_id, effect_key = self._select_link(direction_id)
        return self._read(direction_id, effect_key=effect_key, run_id=run_id)

    def get_run_id(self, direction_id: str) -> UUID:
        run_id, _ = self._select_link(direction_id)
        return run_id

    def _select_link(self, direction_id: str) -> tuple[UUID, str]:
        rows = self._fetch_all(
            "SELECT run_id, effect_key FROM workflow_direction_publication "
            "WHERE direction_id = ? ORDER BY run_id",
            (direction_id,),
        )
        if not rows:
            raise NotFoundError("direction not found")
        pending = False
        for row in rows:
            try:
                run_id = canonical_uuid(str(row["run_id"]))
                effect_key = str(row["effect_key"])
            except (InvalidDataError, ValueError):
                raise StorageError("direction run link is corrupt") from None
            if len(effect_key) != 64 or any(
                character not in "0123456789abcdef" for character in effect_key
            ):
                raise StorageError("direction effect key is corrupt")
            if not self._has_receipt(run_id, effect_key, direction_id):
                pending = True
                continue
            return run_id, effect_key
        if pending:
            raise DirectionNotReadyError()
        raise NotFoundError("direction not found")

    def _has_receipt(self, run_id: UUID, effect_key: str, direction_id: str) -> bool:
        row = self._fetch(
            "SELECT effect_key, artifact_id, run_id, stage, payload_sha256, payload "
            "FROM workflow_effect WHERE effect_key = ?",
            (effect_key,),
        )
        if row is None:
            return False
        payload = bytes(row["payload"])
        try:
            artifact_id = canonical_uuid(str(row["artifact_id"]))
            receipt_run = canonical_uuid(str(row["run_id"]))
            marker = decode_payload(payload)
        except (InvalidDataError, ValueError):
            raise StorageError("direction receipt is corrupt") from None
        if (
            receipt_run != run_id
            or str(row["stage"]) != "direction"
            or artifact_id != derive_artifact_id(effect_key)
            or hashlib.sha256(payload).hexdigest() != str(row["payload_sha256"])
            or marker.get("direction_id") != direction_id
            or marker.get("run_id") != str(run_id)
            or marker.get("kind") != "panel_direction_v1"
        ):
            raise StorageError("direction receipt does not match its publication")
        return True

    def has_publication(self, run_id: UUID) -> bool:
        return (
            self._fetch(
                "SELECT 1 FROM workflow_direction_publication WHERE run_id = ? LIMIT 1",
                (str(run_id),),
            )
            is not None
        )

    def get_run_request(self, run_id: UUID) -> StartWorkflow:
        row = self._fetch("SELECT request_json FROM workflow_run WHERE run_id = ?", (str(run_id),))
        if row is None:
            raise NotFoundError("workflow run not found")
        return _decode_request(bytes(row["request_json"]))

    def _read(
        self,
        direction_id: str,
        *,
        effect_key: str | None,
        run_id: UUID | None,
    ) -> PublishedDirection:
        row = self._fetch(
            "SELECT schema_version, payload FROM workflow_direction_manifest "
            "WHERE direction_id = ?",
            (direction_id,),
        )
        if row is None:
            raise NotFoundError("direction not found")
        payload = bytes(row["payload"])
        if manifest_digest(payload) != direction_id:
            raise StorageError("direction digest does not match its manifest")
        if int(row["schema_version"]) != PANEL_DIRECTION_SCHEMA_VERSION:
            raise StorageError("direction schema version is unsupported")
        try:
            manifest = decode_panel_direction_manifest(payload)
        except ValueError:
            raise StorageError("direction manifest is corrupt") from None
        if encode_panel_direction_manifest(manifest) != payload:
            raise StorageError("direction manifest is not canonical")
        pages: list[PageDirectionV1] = []
        page_payloads: list[bytes] = []
        for ref in manifest.pages:
            page_row = self._fetch(
                "SELECT page_sha256, payload FROM workflow_direction_page "
                "WHERE direction_id = ? AND page_number = ?",
                (direction_id, ref.page_number),
            )
            if page_row is None:
                raise StorageError("direction page is missing")
            page_payload = bytes(page_row["payload"])
            if (
                page_direction_digest(page_payload) != ref.page_sha256
                or str(page_row["page_sha256"]) != ref.page_sha256
            ):
                raise StorageError("direction page digest does not match the manifest")
            try:
                page = decode_page_direction(page_payload)
            except ValueError:
                raise StorageError("direction page is corrupt") from None
            if encode_page_direction(page) != page_payload:
                raise StorageError("direction page is not canonical")
            pages.append(page)
            page_payloads.append(page_payload)
        if run_id is not None:
            request = self.get_run_request(run_id)
            if request.direction is None or request.generation_mode != "panel-direction":
                raise StorageError("direction run is not a direction run")
            self._verify_manifest_inputs(request, manifest)
            if effect_key is None:
                raise StorageError("direction effect key is missing")
            expected = compute_effect_key(
                request,
                "direction",
                storyboard_sha256=request.direction.continuity_id,
                upstream=(),
            )
            if effect_key != expected:
                raise StorageError("direction effect key does not match the run")
        return PublishedDirection(
            direction_id=direction_id,
            schema_version=int(row["schema_version"]),
            effect_key=effect_key or "",
            run_id=run_id or UUID(int=0),
            manifest=manifest,
            manifest_payload=payload,
            pages=tuple(pages),
            page_payloads=tuple(page_payloads),
        )

    def _verify_scope(
        self,
        request: StartWorkflow,
        effect_key: str,
        manifest: PanelDirectionManifestV1,
    ) -> None:
        inputs = request.direction
        if inputs is None or request.generation_mode != "panel-direction":
            raise StorageError("direction run is not a direction run")
        self._verify_manifest_inputs(request, manifest)
        expected = compute_effect_key(
            request,
            "direction",
            storyboard_sha256=inputs.continuity_id,
            upstream=(),
        )
        if expected != effect_key:
            raise StorageError("direction effect key does not match the run")

    def _verify_manifest_inputs(
        self, request: StartWorkflow, manifest: PanelDirectionManifestV1
    ) -> None:
        inputs = request.direction
        if inputs is None:
            raise StorageError("direction inputs are missing")
        if (
            manifest.project_id != request.project_id
            or manifest.chapter_id != request.chapter_id
            or manifest.base_revision_id != request.revision_id
            or manifest.visual_revision_id != inputs.visual_revision_id
            or manifest.story_plan_id != inputs.story_plan_id
            or manifest.continuity_id != inputs.continuity_id
            or manifest.parent_direction_id != inputs.parent_direction_id
            or manifest.redirected_page_number != inputs.redirected_page_number
        ):
            raise StorageError("direction manifest provenance does not match the run")
        if len(manifest.pages) != len(inputs.seed_digests):
            raise StorageError("direction manifest does not cover the run")
        for ref, selector in zip(manifest.pages, inputs.seed_digests, strict=True):
            if ref.page_number != selector.page_number or ref.seed_sha256 != selector.seed_sha256:
                raise StorageError("direction manifest seed does not match the run")

    def _fetch(self, statement: str, parameters: tuple[object, ...]) -> sqlite3.Row | None:
        try:
            return cast(
                sqlite3.Row | None,
                self._connection.execute(statement, parameters).fetchone(),
            )
        except sqlite3.Error:
            raise StorageError("direction storage could not be read") from None

    def _fetch_all(self, statement: str, parameters: tuple[object, ...]) -> list[sqlite3.Row]:
        try:
            return cast(
                list[sqlite3.Row],
                self._connection.execute(statement, parameters).fetchall(),
            )
        except sqlite3.Error:
            raise StorageError("direction storage could not be read") from None


class _RunStore:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def get(self, run_id: UUID) -> StartWorkflow | None:
        request = self._get_request(run_id)
        if request is not None and request.concept is not None:
            if _validate_effects_schema(self._connection) < GENERATION_CONCEPT_STORAGE_VERSION:
                raise StorageError("concept run uses an unsupported storage version")
            binding = _GenerationStore(
                self._connection, enabled=True, has_concepts=True
            ).get_binding(run_id)
            if (
                binding is None
                or binding.schema_version != CONCEPT_EFFECT_BINDING_VERSION
                or binding.source_sha256 != request.concept.input_sha256
            ):
                raise StorageError("concept run generation binding is missing or invalid")
            read_registration(self._connection, request)
        return request

    def list(self) -> tuple[StartWorkflow, ...]:
        try:
            rows = self._connection.execute(
                "SELECT run_id FROM workflow_run ORDER BY run_id"
            ).fetchall()
        except sqlite3.Error:
            raise StorageError("workflow runs could not be read") from None
        runs: list[StartWorkflow] = []
        for row in rows:
            try:
                run_id = UUID(str(row["run_id"]))
            except (TypeError, ValueError):
                raise StorageError("workflow run identifier is corrupt") from None
            request = self.get(run_id)
            if request is not None:
                runs.append(request)
        return tuple(runs)

    def _get_request(self, run_id: UUID) -> StartWorkflow | None:
        try:
            row = self._connection.execute(
                "SELECT request_json FROM workflow_run WHERE run_id = ?",
                (str(run_id),),
            ).fetchone()
        except sqlite3.Error:
            raise StorageError("workflow run could not be read") from None
        if row is None:
            return None
        if not isinstance(row["request_json"], bytes):
            raise StorageError("workflow run request is corrupt")
        request = _decode_request(row["request_json"])
        if request.run_id != run_id:
            raise StorageError("workflow run identifier does not match its request")
        return request

    def register(
        self,
        request: StartWorkflow,
        *,
        binding: GenerationBinding | None = None,
        concept: ConceptRegistrationV1 | None = None,
        direction: PanelDirectionRegistrationV1 | None = None,
    ) -> None:
        if binding is not None and (
            binding.run_id != request.run_id or binding.generation_mode != request.generation_mode
        ):
            raise StorageError("generation binding does not match the run")
        is_concept = request.concept is not None
        is_direction = request.direction is not None
        concept_payload = None
        if is_concept:
            if (
                binding is None
                or request.concept is None
                or binding.source_sha256 != request.concept.input_sha256
                or _validate_effects_schema(self._connection) < GENERATION_CONCEPT_STORAGE_VERSION
            ):
                raise StorageError("concept run requires a matching generation binding and storage")
            if concept is not None:
                try:
                    concept_payload = registration_payload(request, concept)
                except ValueError:
                    raise InvalidDataError("concept registration does not match the run") from None
        elif concept is not None:
            raise InvalidDataError("concept registration requires visual development")
        if is_direction:
            if (
                binding is None
                or request.direction is None
                or binding.schema_version != DIRECTION_EFFECT_BINDING_VERSION
                or _validate_effects_schema(self._connection) < GENERATION_DIRECTION_STORAGE_VERSION
            ):
                raise StorageError("direction run requires a matching binding and storage")
            if direction is None:
                raise InvalidDataError("direction registration requires verified seeds")
        elif direction is not None:
            raise InvalidDataError("direction registration requires panel direction")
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
                        existing = _GenerationStore(
                            self._connection, enabled=True, has_concepts=is_concept
                        ).get_binding(request.run_id)
                        if existing != binding:
                            raise WorkflowConflictError("workflow generation inputs conflict")
                    if is_concept:
                        stored = read_registration(self._connection, request)
                        if concept is not None and stored != concept:
                            raise WorkflowConflictError(
                                "concept registration conflicts with stored data"
                            )
                    if is_direction and direction is not None:
                        _verify_direction_registration(self._connection, request, direction)
                    self._connection.rollback()
                    return
                if is_concept and concept_payload is None:
                    raise InvalidDataError("concept registration requires a seed")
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
                    _GenerationStore(self._connection, enabled=True, has_concepts=is_concept)._bind(
                        binding
                    )
                if concept_payload is not None:
                    self._connection.execute(
                        "INSERT INTO workflow_concept_input VALUES (?,?,?)",
                        (str(request.run_id), concept_digest(concept_payload), concept_payload),
                    )
                if is_direction and direction is not None:
                    _insert_direction_registration(self._connection, request.run_id, direction)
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
        has_units: bool = False,
        has_concepts: bool = False,
    ) -> None:
        self._connection = connection
        self._enabled = enabled
        self._has_stage_start = has_stage_start
        self._has_metrics = has_metrics
        self._has_units = has_units
        self._has_concepts = has_concepts

    def get_stage_start(self, effect_key: str) -> GenerationStageStart | None:
        if not self._has_stage_start:
            return None
        row = self._fetch(
            "SELECT effect_key, run_id, stage, unit_slot, started_at, deadline_at "
            "FROM workflow_generation_stage_start WHERE effect_key = ?",
            (effect_key,),
        )
        if row is None:
            return None
        try:
            record = GenerationStageStart(
                effect_key=str(row["effect_key"]),
                run_id=canonical_uuid(str(row["run_id"])),
                stage=cast(Stage, row["stage"]),
                started_at=str(row["started_at"]),
                deadline_at=str(row["deadline_at"]),
                unit_slot=int(row["unit_slot"]),
            )
            self._validate_concept_stage(record)
            return record
        except (InvalidDataError, ValueError):
            raise StorageError("generation stage start is corrupt") from None

    def start_stage(self, record: GenerationStageStart) -> None:
        if not self._has_stage_start:
            raise StorageError("generation stage storage is unavailable")
        with self._generation_transaction():
            self._validate_concept_stage(record)
            self._connection.execute(
                "INSERT INTO workflow_generation_stage_start "
                "(effect_key, run_id, stage, unit_slot, started_at, deadline_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    record.effect_key,
                    str(record.run_id),
                    record.stage,
                    record.unit_slot,
                    record.started_at,
                    record.deadline_at,
                ),
            )

    def _validate_concept_stage(self, record: GenerationStageStart) -> None:
        if record.stage != "concept_brief":
            return
        if not self._has_concepts:
            raise StorageError("concept generation stage requires version 7 storage")
        unit = self.get_unit(record.run_id, record.stage, record.unit_slot)
        if unit is None or unit.effect_key != record.effect_key:
            raise StorageError("concept generation stage does not match its unit")

    def get_binding(self, run_id: UUID) -> GenerationBinding | None:
        if not self._enabled:
            return None
        row = self._fetch(
            "SELECT run_id, schema_version, generation_mode, source_kind, "
            "source_sha256, policy_fingerprint, policy_json, story_options_json, "
            "recipe_revision FROM workflow_generation_binding WHERE run_id = ?",
            (str(run_id),),
        )
        if row is None:
            return None
        binding = self._binding(row)
        if binding.generation_mode == "visual-development" and not self._has_concepts:
            raise StorageError("concept generation binding uses an unsupported storage version")
        return binding

    def bind(self, binding: GenerationBinding) -> GenerationBinding:
        with self._generation_transaction():
            return self._bind(binding)

    def _bind(self, binding: GenerationBinding) -> GenerationBinding:
        existing = self.get_binding(binding.run_id)
        if existing is not None:
            if existing != binding:
                raise StorageError("generation binding conflicts with stored data")
            return existing
        if _RunStore(self._connection)._get_request(binding.run_id) is None:
            raise StorageError("generation run is not registered")
        self._connection.execute(
            "INSERT INTO workflow_generation_binding (run_id, schema_version, "
            "generation_mode, source_kind, source_sha256, policy_fingerprint, "
            "policy_json, story_options_json, recipe_revision) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                str(binding.run_id),
                binding.schema_version,
                binding.generation_mode,
                binding.source_kind,
                binding.source_sha256,
                binding.policy_fingerprint,
                binding.policy_json.encode("utf-8"),
                binding.story_options_json.encode("utf-8"),
                binding.recipe_revision,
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

    def get_unit(
        self,
        run_id: UUID,
        graph_stage: Stage,
        slot: int,
    ) -> GenerationUnitRecord | None:
        if not self._has_units:
            return None
        row = self._fetch(
            _UNIT_COLUMNS + " WHERE run_id = ? AND graph_stage = ? AND unit_slot = ?",
            (str(run_id), graph_stage, slot),
        )
        return None if row is None else self._unit(row)

    def get_unit_by_effect_key(self, effect_key: str) -> GenerationUnitRecord | None:
        if not self._has_units:
            return None
        row = self._fetch(_UNIT_COLUMNS + " WHERE effect_key = ?", (effect_key,))
        return None if row is None else self._unit(row)

    def units_for_run(self, run_id: UUID) -> tuple[GenerationUnitRecord, ...]:
        if not self._has_units:
            return ()
        rows = self._fetch_all(
            _UNIT_COLUMNS + " WHERE run_id = ? ORDER BY graph_stage, unit_slot",
            (str(run_id),),
        )
        return tuple(self._unit(row) for row in rows)

    def register_unit(self, record: GenerationUnitRecord) -> GenerationUnitRecord:
        if not self._has_units:
            raise StorageError("story plan unit storage is unavailable")
        with self._generation_transaction():
            self._validate_unit_scope(record)
            row = self._fetch(
                _UNIT_COLUMNS + " WHERE effect_key = ? OR (run_id = ? AND graph_stage = ? "
                "AND unit_slot = ?)",
                (
                    record.effect_key,
                    str(record.run_id),
                    record.graph_stage,
                    record.slot,
                ),
            )
            if row is not None:
                existing = self._unit(row)
                if existing != record:
                    raise StorageError("story plan unit conflicts with stored data")
                return existing
            self._connection.execute(
                "INSERT INTO workflow_story_plan_unit (run_id, graph_stage, unit_slot, "
                "kind, effect_key, cache_key, input_digest, source_digest, spec_digest, "
                "input_digests, coordinates) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(record.run_id),
                    record.graph_stage,
                    record.slot,
                    record.kind,
                    record.effect_key,
                    record.cache_key,
                    record.input_digest,
                    record.source_digest,
                    record.spec_digest,
                    canonical_json_bytes({"values": list(record.input_digests)}),
                    canonical_json_bytes({"values": [list(item) for item in record.coordinates]}),
                ),
            )
            return record

    def record_unit_findings(
        self,
        effect_key: str,
        attempt_number: int,
        findings: tuple[dict[str, object], ...],
    ) -> None:
        if not self._has_units:
            return
        encoded = canonical_json_bytes({"findings": list(findings)})
        with self._generation_transaction():
            existing = self._fetch(
                "SELECT findings FROM workflow_story_plan_attempt_finding "
                "WHERE effect_key = ? AND attempt_number = ?",
                (effect_key, attempt_number),
            )
            if existing is not None:
                if bytes(existing["findings"]) != encoded:
                    raise StorageError("story plan attempt findings conflict")
                return
            self._connection.execute(
                "INSERT INTO workflow_story_plan_attempt_finding "
                "(effect_key, attempt_number, findings) VALUES (?, ?, ?)",
                (effect_key, attempt_number, encoded),
            )

    def unit_findings(
        self,
        effect_key: str,
        attempt_number: int,
    ) -> tuple[dict[str, object], ...]:
        if not self._has_units:
            return ()
        row = self._fetch(
            "SELECT findings FROM workflow_story_plan_attempt_finding "
            "WHERE effect_key = ? AND attempt_number = ?",
            (effect_key, attempt_number),
        )
        if row is None:
            return ()
        return _findings_payload(bytes(row["findings"]))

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
        if self._has_units:
            query += " UNION ALL SELECT 1 FROM workflow_story_plan_unit WHERE run_id = :run_id"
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

    def _unit(self, row: sqlite3.Row) -> GenerationUnitRecord:
        try:
            record = GenerationUnitRecord(
                run_id=canonical_uuid(str(row["run_id"])),
                graph_stage=cast(Stage, str(row["graph_stage"])),
                slot=int(row["unit_slot"]),
                kind=str(row["kind"]),  # type: ignore[arg-type]
                effect_key=str(row["effect_key"]),
                cache_key=str(row["cache_key"]),
                input_digest=str(row["input_digest"]),
                source_digest=str(row["source_digest"]),
                spec_digest=str(row["spec_digest"]),
                input_digests=tuple(_string_list(bytes(row["input_digests"]))),
                coordinates=tuple(_coordinate_list(bytes(row["coordinates"]))),
            )
            self._validate_unit_scope(record)
            return record
        except (InvalidDataError, ValueError, KeyError):
            raise StorageError("story plan unit is corrupt") from None

    def _validate_unit_scope(self, record: GenerationUnitRecord) -> None:
        store = _RunStore(self._connection)
        request = store._get_request(record.run_id)
        if request is None:
            raise StorageError("generation unit run is not registered")
        if request.generation_mode == "story-plan" and record.kind in ("segmentation", "scene"):
            stage = "script_parse" if record.kind == "segmentation" else "narrative_plan"
            if record.graph_stage != stage:
                raise StorageError("story plan unit stage does not match its kind")
            return
        if request.generation_mode == "panel-direction" and record.kind == "direction_page":
            inputs = request.direction
            if (
                inputs is None
                or record.graph_stage != "direction"
                or not 1 <= record.slot <= len(inputs.seed_digests)
            ):
                raise StorageError("direction unit does not match its run recipe")
            selector = inputs.seed_digests[record.slot - 1]
            row = self._fetch(
                "SELECT seed_sha256 FROM workflow_direction_seed "
                "WHERE run_id = ? AND page_number = ?",
                (str(record.run_id), record.slot),
            )
            if (
                selector.page_number != record.slot
                or selector.seed_sha256 != record.source_digest
                or row is None
                or str(row["seed_sha256"]) != record.source_digest
            ):
                raise StorageError("direction unit seed does not match the run")
            return
        if request.concept is None or not self._has_concepts or record.kind != "concept_brief":
            raise StorageError("generation unit does not match its run recipe")
        concept_store = SQLiteConceptStore(
            self._connection, store.get, enabled=True, writable=False
        )
        registered = concept_store.get_round_input(record.run_id, record.slot - 1)
        if (
            registered is None
            or registered.projection_sha256 != record.input_digest
            or registered.schema_sha256 != record.spec_digest
            or registered.effect_key != record.effect_key
            or registered.cache_key != record.cache_key
            or request.concept.story_plan_id != record.source_digest
        ):
            raise StorageError("concept unit does not match the registered round input")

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
                story_options_json=_blob_text(row["story_options_json"]),
                recipe_revision=int(row["recipe_revision"]),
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


class _StoryPlanStore:
    """Content-addressed StoryPlan publication independent of creative revisions."""

    def __init__(self, connection: sqlite3.Connection, *, writable: bool) -> None:
        self._connection = connection
        self._writable = writable

    def publish(self, run_id: UUID, effect_key: str, plan: StoryPlan) -> StoryPlanRef:
        if not self._writable:
            raise StorageError("story plan storage is read-only")
        payload = encode_story_plan(plan)
        if len(payload) > MAX_STORY_PLAN_ARTIFACT_BYTES:
            raise StorageError("story plan artifact is too large")
        plan_id = story_plan_digest(payload)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                run_row = self._connection.execute(
                    "SELECT revision_id FROM workflow_run WHERE run_id = ?",
                    (str(run_id),),
                ).fetchone()
                if run_row is None:
                    raise StorageError("story plan run is not registered")
                if str(run_row["revision_id"]) != str(plan.base_revision_id):
                    raise StorageError("story plan revision does not match the run")
                if self._failure_row(run_id) is not None:
                    raise StorageError("story plan run already has a terminal failure")
                existing_plan = self._connection.execute(
                    "SELECT project_id, chapter_id, base_revision_id, schema_version, payload "
                    "FROM workflow_story_plan WHERE plan_id = ?",
                    (plan_id,),
                ).fetchone()
                if existing_plan is not None:
                    if (
                        str(existing_plan["project_id"]) != str(plan.project_id)
                        or str(existing_plan["chapter_id"]) != str(plan.chapter_id)
                        or str(existing_plan["base_revision_id"]) != str(plan.base_revision_id)
                        or int(existing_plan["schema_version"]) != plan.schema_version
                        or bytes(existing_plan["payload"]) != payload
                    ):
                        raise StorageError("story plan artifact conflicts with stored data")
                else:
                    self._connection.execute(
                        "INSERT INTO workflow_story_plan (plan_id, project_id, chapter_id, "
                        "base_revision_id, schema_version, payload) VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            plan_id,
                            str(plan.project_id),
                            str(plan.chapter_id),
                            str(plan.base_revision_id),
                            plan.schema_version,
                            payload,
                        ),
                    )
                existing_link = self._connection.execute(
                    "SELECT effect_key, plan_id FROM workflow_story_plan_run WHERE run_id = ?",
                    (str(run_id),),
                ).fetchone()
                if existing_link is not None:
                    if (
                        str(existing_link["effect_key"]) != effect_key
                        or str(existing_link["plan_id"]) != plan_id
                    ):
                        raise StorageError("story plan run link conflicts with stored data")
                else:
                    self._connection.execute(
                        "INSERT INTO workflow_story_plan_run (run_id, effect_key, plan_id) "
                        "VALUES (?, ?, ?)",
                        (str(run_id), effect_key, plan_id),
                    )
                self._connection.commit()
            except BaseException:
                try:
                    self._connection.rollback()
                except sqlite3.Error:
                    pass
                raise
        except sqlite3.Error:
            raise StorageError("story plan could not be published") from None
        return StoryPlanRef(
            plan_id=plan_id,
            revision_id=plan.base_revision_id,
            schema_version=plan.schema_version,
        )

    def get_by_id(self, plan_id: str) -> StoryPlan:
        row = self._fetch(
            "SELECT project_id, chapter_id, base_revision_id, schema_version, payload "
            "FROM workflow_story_plan WHERE plan_id = ?",
            (plan_id,),
        )
        if row is None:
            raise NotFoundError("story plan not found")
        return self._plan(row, plan_id)

    def get_for_run(self, run_id: UUID) -> StoryPlanRef | None:
        row = self._fetch(
            "SELECT link.plan_id AS plan_id, plan.base_revision_id AS base_revision_id, "
            "plan.schema_version AS schema_version FROM workflow_story_plan_run AS link "
            "JOIN workflow_story_plan AS plan ON plan.plan_id = link.plan_id "
            "WHERE link.run_id = ?",
            (str(run_id),),
        )
        if row is None:
            return None
        try:
            return StoryPlanRef(
                plan_id=str(row["plan_id"]),
                revision_id=canonical_uuid(str(row["base_revision_id"])),
                schema_version=int(row["schema_version"]),
            )
        except (InvalidDataError, ValueError):
            raise StorageError("story plan association is corrupt") from None

    def has_plan(self, run_id: UUID) -> bool:
        return (
            self._fetch(
                "SELECT 1 FROM workflow_story_plan_run WHERE run_id = ? LIMIT 1",
                (str(run_id),),
            )
            is not None
        )

    def get_run_request(self, run_id: UUID) -> StartWorkflow | None:
        row = self._fetch(
            "SELECT request_json FROM workflow_run WHERE run_id = ?",
            (str(run_id),),
        )
        if row is None:
            return None
        return _decode_request(bytes(row["request_json"]))

    def put_parse(self, record: StoryPlanParseRecord) -> StoryPlanParseRecord:
        if not self._writable:
            raise StorageError("story plan storage is read-only")
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                existing = self._parse_row(record.run_id)
                if existing is not None:
                    if self._parse(existing) != record:
                        raise StorageError("story plan parse metadata conflicts")
                    self._connection.commit()
                    return record
                self._connection.execute(
                    "INSERT INTO workflow_story_plan_parse (run_id, effect_key, "
                    "metadata_version, digest, payload) VALUES (?, ?, ?, ?, ?)",
                    (
                        str(record.run_id),
                        record.effect_key,
                        record.metadata_version,
                        record.digest,
                        record.payload,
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
        except sqlite3.Error:
            raise StorageError("story plan parse metadata could not be committed") from None

    def get_parse(self, run_id: UUID) -> StoryPlanParseRecord | None:
        row = self._parse_row(run_id)
        return None if row is None else self._parse(row)

    def record_failure(self, failure: StoryPlanFailure) -> StoryPlanFailure:
        if not self._writable:
            raise StorageError("story plan storage is read-only")
        if self.has_plan(failure.run_id):
            raise StorageError("story plan run already published an artifact")
        encoded = canonical_json_bytes({"findings": list(failure.findings)})
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                existing = self._failure_row(failure.run_id)
                if existing is not None:
                    stored = self._failure(existing)
                    if stored != failure:
                        raise StorageError("story plan failure record conflicts")
                    self._connection.commit()
                    return failure
                self._connection.execute(
                    "INSERT INTO workflow_story_plan_failure (run_id, failed_stage, "
                    "error_code, findings, findings_truncated) VALUES (?, ?, ?, ?, ?)",
                    (
                        str(failure.run_id),
                        failure.failed_stage,
                        failure.error_code,
                        encoded,
                        int(failure.findings_truncated),
                    ),
                )
                self._connection.commit()
                return failure
            except BaseException:
                try:
                    self._connection.rollback()
                except sqlite3.Error:
                    pass
                raise
        except sqlite3.Error:
            raise StorageError("story plan failure could not be committed") from None

    def get_failure(self, run_id: UUID) -> StoryPlanFailure | None:
        row = self._failure_row(run_id)
        return None if row is None else self._failure(row)

    def _plan(self, row: sqlite3.Row, plan_id: str) -> StoryPlan:
        payload = bytes(row["payload"])
        if story_plan_digest(payload) != plan_id:
            raise StorageError("story plan digest does not match its payload")
        if int(row["schema_version"]) != STORY_PLAN_SCHEMA_VERSION:
            raise StorageError("story plan schema version is unsupported")
        try:
            plan = decode_story_plan(payload)
        except ValueError:
            raise StorageError("story plan is corrupt") from None
        if (
            str(plan.project_id) != str(row["project_id"])
            or str(plan.chapter_id) != str(row["chapter_id"])
            or str(plan.base_revision_id) != str(row["base_revision_id"])
        ):
            raise StorageError("story plan provenance does not match its record")
        return plan

    def _parse_row(self, run_id: UUID) -> sqlite3.Row | None:
        return self._fetch(
            "SELECT run_id, effect_key, metadata_version, digest, payload "
            "FROM workflow_story_plan_parse WHERE run_id = ?",
            (str(run_id),),
        )

    def _parse(self, row: sqlite3.Row) -> StoryPlanParseRecord:
        try:
            return StoryPlanParseRecord(
                run_id=canonical_uuid(str(row["run_id"])),
                effect_key=str(row["effect_key"]),
                metadata_version=int(row["metadata_version"]),
                digest=str(row["digest"]),
                payload=bytes(row["payload"]),
            )
        except (InvalidDataError, ValueError):
            raise StorageError("story plan parse metadata is corrupt") from None

    def _failure_row(self, run_id: UUID) -> sqlite3.Row | None:
        return self._fetch(
            "SELECT run_id, failed_stage, error_code, findings, findings_truncated "
            "FROM workflow_story_plan_failure WHERE run_id = ?",
            (str(run_id),),
        )

    def _failure(self, row: sqlite3.Row) -> StoryPlanFailure:
        try:
            return StoryPlanFailure(
                run_id=canonical_uuid(str(row["run_id"])),
                failed_stage=cast(Stage, str(row["failed_stage"])),
                error_code=str(row["error_code"]),
                findings=_findings_payload(bytes(row["findings"])),
                findings_truncated=bool(int(row["findings_truncated"])),
            )
        except (InvalidDataError, ValueError):
            raise StorageError("story plan failure record is corrupt") from None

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
            raise StorageError("story plan storage could not be read") from None


_UNIT_COLUMNS = (
    "SELECT run_id, graph_stage, unit_slot, kind, effect_key, cache_key, input_digest, "
    "source_digest, spec_digest, input_digests, coordinates "
    "FROM workflow_story_plan_unit"
)


def _string_list(data: bytes) -> list[str]:
    try:
        payload = decode_payload(data)
        values = payload.get("values")
    except (InvalidDataError, ValueError):
        raise StorageError("story plan unit record is corrupt") from None
    if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
        raise StorageError("story plan unit record is corrupt")
    return [str(item) for item in values]


def _coordinate_list(data: bytes) -> list[tuple[int, int, int]]:
    try:
        payload = decode_payload(data)
        values = payload.get("values")
    except (InvalidDataError, ValueError):
        raise StorageError("story plan unit record is corrupt") from None
    if not isinstance(values, list):
        raise StorageError("story plan unit record is corrupt")
    coordinates: list[tuple[int, int, int]] = []
    for item in values:
        if (
            not isinstance(item, list)
            or len(item) != 3
            or not all(type(value) is int for value in item)
        ):
            raise StorageError("story plan unit record is corrupt")
        coordinates.append((int(item[0]), int(item[1]), int(item[2])))
    return coordinates


def _findings_payload(data: bytes) -> tuple[dict[str, object], ...]:
    try:
        payload = decode_payload(data)
        values = payload.get("findings")
    except (InvalidDataError, ValueError):
        raise StorageError("story plan findings are corrupt") from None
    if not isinstance(values, list):
        raise StorageError("story plan findings are corrupt")
    findings: list[dict[str, object]] = []
    for item in values:
        if not isinstance(item, dict):
            raise StorageError("story plan findings are corrupt")
        findings.append(dict(item))
    return tuple(findings)


def _blob_text(value: object) -> str:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8")
    return "" if value is None else str(value)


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


class _ContinuityStore:
    """Content-addressed continuity publication and its verified run link."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        *,
        writable: bool,
        enabled: bool = True,
    ) -> None:
        self._connection = connection
        self._writable = writable
        self._enabled = enabled

    def publish(
        self,
        run_id: UUID,
        effect_key: str,
        artifact: ContinuityArtifactV1,
    ) -> PublishedContinuity:
        if not self._writable:
            raise StorageError("continuity storage is read-only")
        if not self._enabled:
            raise StorageError("continuity storage schema is unsupported")
        payload = encode_continuity_artifact(artifact)
        continuity_id = continuity_artifact_digest(payload)
        request = self.get_run_request(run_id)
        self._verify_scope(request, artifact, effect_key)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                existing = self._fetch(
                    "SELECT schema_version, payload FROM workflow_continuity_artifact "
                    "WHERE continuity_id = ?",
                    (continuity_id,),
                )
                if existing is not None:
                    if int(existing["schema_version"]) != artifact.schema_version:
                        raise StorageError("continuity artifact conflicts with stored data")
                    if bytes(existing["payload"]) != payload:
                        raise StorageError("continuity artifact conflicts with stored data")
                else:
                    self._connection.execute(
                        "INSERT INTO workflow_continuity_artifact "
                        "(continuity_id, schema_version, payload) VALUES (?, ?, ?)",
                        (continuity_id, artifact.schema_version, payload),
                    )
                link = self._fetch(
                    "SELECT effect_key, continuity_id FROM workflow_continuity_publication "
                    "WHERE run_id = ?",
                    (str(run_id),),
                )
                if link is not None:
                    if (
                        str(link["effect_key"]) != effect_key
                        or str(link["continuity_id"]) != continuity_id
                    ):
                        raise StorageError("continuity run link conflicts with stored data")
                else:
                    self._connection.execute(
                        "INSERT INTO workflow_continuity_publication "
                        "(run_id, effect_key, continuity_id) VALUES (?, ?, ?)",
                        (str(run_id), effect_key, continuity_id),
                    )
                self._connection.commit()
            except BaseException:
                try:
                    self._connection.rollback()
                except sqlite3.Error:
                    pass
                raise
        except sqlite3.Error:
            raise StorageError("continuity artifact could not be published") from None
        return PublishedContinuity(
            continuity_id=continuity_id,
            schema_version=artifact.schema_version,
            effect_key=effect_key,
            run_id=run_id,
            payload=payload,
            artifact=artifact,
        )

    def get_for_run(self, run_id: UUID) -> PublishedContinuity | None:
        if not self._enabled:
            return None
        link = self._fetch(
            "SELECT effect_key, continuity_id FROM workflow_continuity_publication "
            "WHERE run_id = ?",
            (str(run_id),),
        )
        if link is None:
            return None
        continuity_id = str(link["continuity_id"])
        row = self._fetch(
            "SELECT schema_version, payload FROM workflow_continuity_artifact "
            "WHERE continuity_id = ?",
            (continuity_id,),
        )
        if row is None:
            raise StorageError("continuity publication is dangling")
        payload = bytes(row["payload"])
        if continuity_artifact_digest(payload) != continuity_id:
            raise StorageError("continuity digest does not match its payload")
        try:
            artifact = decode_continuity_artifact(payload)
        except ValueError:
            raise StorageError("continuity artifact is corrupt") from None
        try:
            canonical = encode_continuity_artifact(artifact)
        except (NemuError, ValueError):
            raise StorageError("continuity artifact is corrupt") from None
        if canonical != payload:
            raise StorageError("continuity artifact is not canonical")
        request = self.get_run_request(run_id)
        try:
            self._verify_scope(request, artifact, str(link["effect_key"]))
            return PublishedContinuity(
                continuity_id=continuity_id,
                schema_version=int(row["schema_version"]),
                effect_key=str(link["effect_key"]),
                run_id=run_id,
                payload=payload,
                artifact=artifact,
            )
        except (InvalidDataError, ValueError):
            raise StorageError("continuity artifact provenance is invalid") from None

    def has_publication(self, run_id: UUID) -> bool:
        if not self._enabled:
            return False
        return (
            self._fetch(
                "SELECT 1 FROM workflow_continuity_publication WHERE run_id = ? LIMIT 1",
                (str(run_id),),
            )
            is not None
        )

    def get_run_request(self, run_id: UUID) -> StartWorkflow:
        row = self._fetch(
            "SELECT request_json FROM workflow_run WHERE run_id = ?",
            (str(run_id),),
        )
        if row is None:
            raise NotFoundError("workflow run not found")
        request = _decode_request(bytes(row["request_json"]))
        if request.generation_mode == "visual-continuity" and not self._enabled:
            raise StorageError("continuity run requires the continuity storage schema")
        return request

    def _verify_scope(
        self,
        request: StartWorkflow,
        artifact: ContinuityArtifactV1,
        effect_key: str,
    ) -> None:
        inputs = request.continuity
        if request.generation_mode != "visual-continuity" or inputs is None:
            raise StorageError("continuity run is not a continuity run")
        if (
            artifact.project_id != request.project_id
            or artifact.chapter_id != request.chapter_id
            or artifact.base_revision_id != request.revision_id
            or artifact.story_plan_id != inputs.story_plan_id
            or artifact.input_sha256 != inputs.input_sha256
            or artifact.storyboard_sha256 != inputs.storyboard_sha256
            or artifact.catalog_sha256 != inputs.catalog_sha256
            or artifact.recipe_version != CONTINUITY_RECIPE_REVISION
        ):
            raise StorageError("continuity artifact provenance does not match the run")
        expected = compute_effect_key(
            request,
            "continuity",
            storyboard_sha256=inputs.storyboard_sha256,
            upstream=(),
        )
        if expected != effect_key:
            raise StorageError("continuity effect key does not match the run")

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
            raise StorageError("continuity storage could not be read") from None


@dataclass(frozen=True, slots=True)
class WorkflowSession:
    run_store: _RunStore
    effect_store: _EffectStore
    generation_store: _GenerationStore
    story_plan_store: _StoryPlanStore
    continuity_store: _ContinuityStore
    direction_store: _PanelDirectionStore
    concept_store: SQLiteConceptStore
    checkpointer: Any
    state: WorkflowStorageState

    @property
    def concept_media_cache(self) -> SQLiteConceptStore:
        return self.concept_store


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
    if request.generation_mode == "story-plan":
        payload["schema_version"] = _RUN_SCHEMA_VERSION_STORY_PLAN
        payload["generation_mode"] = request.generation_mode
        payload["story_options"] = (
            None if request.story_options is None else request.story_options.model_dump(mode="json")
        )
    elif request.generation_mode == "visual-continuity":
        inputs = request.continuity
        if inputs is None:
            raise InvalidDataError("continuity inputs are missing")
        payload["schema_version"] = _RUN_SCHEMA_VERSION_CONTINUITY
        payload["generation_mode"] = request.generation_mode
        payload["continuity"] = {
            "story_plan_run_id": str(inputs.story_plan_run_id),
            "story_plan_id": inputs.story_plan_id,
            "input_sha256": inputs.input_sha256,
            "storyboard_sha256": inputs.storyboard_sha256,
            "catalog_sha256": inputs.catalog_sha256,
            "recipe_version": inputs.recipe_version,
        }
    elif request.generation_mode == "visual-development":
        if request.concept is None:
            raise InvalidDataError("concept inputs are missing")
        payload["schema_version"] = _RUN_SCHEMA_VERSION_CONCEPT
        payload["generation_mode"] = request.generation_mode
        payload["concept"] = request.concept.model_dump(mode="json")
    elif request.generation_mode == "panel-direction":
        direction_inputs = request.direction
        if direction_inputs is None:
            raise InvalidDataError("direction inputs are missing")
        payload["schema_version"] = _RUN_SCHEMA_VERSION_DIRECTION
        payload["generation_mode"] = request.generation_mode
        payload["direction"] = direction_inputs.model_dump(mode="json")
    elif request.generation_mode != "offline":
        payload["schema_version"] = _RUN_SCHEMA_VERSION_STRUCTURED
        payload["generation_mode"] = request.generation_mode
    return payload


def _decode_request(data: bytes) -> StartWorkflow:
    payload = decode_payload(data)
    version = payload.get("schema_version")
    if version not in (
        _RUN_SCHEMA_VERSION,
        _RUN_SCHEMA_VERSION_STRUCTURED,
        _RUN_SCHEMA_VERSION_STORY_PLAN,
        _RUN_SCHEMA_VERSION_CONTINUITY,
        _RUN_SCHEMA_VERSION_CONCEPT,
        _RUN_SCHEMA_VERSION_DIRECTION,
    ):
        raise StorageError("workflow run schema version is unsupported")
    try:
        options = None
        if version == _RUN_SCHEMA_VERSION_STORY_PLAN:
            raw_options = payload.get("story_options")
            if not isinstance(raw_options, dict):
                raise StorageError("workflow story options are invalid")
            options = StoryPlanOptions.model_validate(raw_options)
        continuity = None
        if version == _RUN_SCHEMA_VERSION_CONTINUITY:
            raw_continuity = payload.get("continuity")
            if not isinstance(raw_continuity, dict):
                raise StorageError("workflow continuity inputs are invalid")
            continuity = ContinuityRunInputs(
                story_plan_run_id=canonical_uuid(raw_continuity["story_plan_run_id"]),
                story_plan_id=str(raw_continuity["story_plan_id"]),
                input_sha256=str(raw_continuity["input_sha256"]),
                storyboard_sha256=str(raw_continuity["storyboard_sha256"]),
                catalog_sha256=str(raw_continuity["catalog_sha256"]),
                recipe_version=int(raw_continuity["recipe_version"]),
            )
        concept = None
        if version == _RUN_SCHEMA_VERSION_CONCEPT:
            if type(version) is not int or payload.get("generation_mode") != "visual-development":
                raise StorageError("visual-development registry request is invalid")
            concept = ConceptRunInputsV1.model_validate(payload.get("concept"))
        elif payload.get("generation_mode") == "visual-development" or "concept" in payload:
            raise StorageError("visual development requires a version 5 registry request")
        direction = None
        if version == _RUN_SCHEMA_VERSION_DIRECTION:
            if payload.get("generation_mode") != "panel-direction":
                raise StorageError("panel-direction registry request is invalid")
            raw_direction = payload.get("direction")
            if not isinstance(raw_direction, dict):
                raise StorageError("workflow direction inputs are invalid")
            direction = DirectionRunInputsV1.model_validate(raw_direction)
        elif payload.get("generation_mode") == "panel-direction" or "direction" in payload:
            raise StorageError("panel direction requires a version 6 registry request")
        request = StartWorkflow(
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
            story_options=options,
            continuity=continuity,
            concept=concept,
            direction=direction,
        )
        if concept is not None and canonical_json_bytes(_request_payload(request)) != data:
            raise StorageError("visual-development registry request is not canonical")
        if direction is not None and canonical_json_bytes(_request_payload(request)) != data:
            raise StorageError("panel-direction registry request is not canonical")
        return request
    except (KeyError, InvalidDataError, TypeError, ValueError):
        raise StorageError("workflow run inputs are invalid") from None


class WorkflowRuntimeRepository:
    """Owns the three runtime databases for one explicit project root."""

    def __init__(
        self,
        root: Path,
        *,
        checkpointer_factory: Callable[[sqlite3.Connection], Any] | None = None,
    ) -> None:
        # ``owned_path`` compares the resolved target with the project root, so
        # a relative root such as ``./demo-manga`` must be resolved first.
        self._root = Path(root).expanduser().resolve()
        self._paths = _paths(self._root)
        self._checkpointer_factory = checkpointer_factory or _default_checkpointer

    @property
    def paths(self) -> WorkflowPaths:
        return self._paths

    def _review_progress_exists(self) -> bool:
        from nemu_graph.repositories.revision_reviews import RevisionReviewRepository

        try:
            return RevisionReviewRepository(Workspace(self._root)).has_progress()
        except NotFoundError:
            return False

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
                if _has_any_progress(
                    effects,
                    effects_schema_version,
                    review_progress=self._review_progress_exists(),
                ):
                    raise StorageError("workflow effects exist without checkpoint progress")
                if initialize:
                    checkpoints = _connect(self._paths.checkpoints)
                    checkpoints.execute(f"PRAGMA application_id = {_CHECKPOINT_APPLICATION_ID}")
                elif registry_empty:
                    raise NotFoundError("workflow run not found")

            if migrate:
                effects_schema_version = _migrate_effects(effects, effects_schema_version)
            saver = None if checkpoints is None else self._checkpointer_factory(checkpoints)
            run_store = _RunStore(effects)
            session = WorkflowSession(
                run_store=run_store,
                effect_store=_EffectStore(effects),
                generation_store=_GenerationStore(
                    effects,
                    enabled=effects_schema_version >= GENERATION_LEDGER_STORAGE_VERSION,
                    has_stage_start=effects_schema_version >= GENERATION_STAGE_STORAGE_VERSION,
                    has_metrics=effects_schema_version >= GENERATION_METRICS_STORAGE_VERSION,
                    has_units=effects_schema_version >= GENERATION_STORY_PLAN_STORAGE_VERSION,
                    has_concepts=effects_schema_version >= GENERATION_CONCEPT_STORAGE_VERSION,
                ),
                story_plan_store=_StoryPlanStore(effects, writable=True),
                continuity_store=_ContinuityStore(
                    effects,
                    writable=True,
                    enabled=effects_schema_version >= GENERATION_CONTINUITY_STORAGE_VERSION,
                ),
                direction_store=_PanelDirectionStore(
                    effects,
                    writable=effects_schema_version >= GENERATION_DIRECTION_STORAGE_VERSION,
                ),
                concept_store=SQLiteConceptStore(
                    effects,
                    run_store.get,
                    enabled=effects_schema_version >= GENERATION_CONCEPT_STORAGE_VERSION,
                    writable=True,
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

    @contextmanager
    def _open_effects_read(self) -> Iterator[tuple[sqlite3.Connection, int]]:
        effects_size = _file_size(self._paths.effects)
        if effects_size is None or effects_size == 0:
            raise NotFoundError("workflow run not found")
        try:
            connection = sqlite3.connect(
                f"file:{self._paths.effects}?mode=ro",
                uri=True,
                isolation_level=None,
                timeout=_DATABASE_TIMEOUT_MS / 1000,
            )
            connection.row_factory = sqlite3.Row
            connection.execute(f"PRAGMA busy_timeout = {_DATABASE_TIMEOUT_MS}")
        except sqlite3.Error:
            raise StorageError("workflow storage could not be opened") from None
        try:
            version = _validate_effects_schema(connection)
            yield connection, version
        finally:
            try:
                connection.close()
            except sqlite3.Error:
                pass

    @contextmanager
    def open_concept_read(self) -> Iterator[SQLiteConceptStore]:
        """Inspect committed concept data independently of the saver."""

        with self._open_effects_read() as (connection, version):
            yield SQLiteConceptStore(
                connection,
                _RunStore(connection).get,
                enabled=version >= GENERATION_CONCEPT_STORAGE_VERSION,
                writable=False,
            )

    def list_run_requests(self) -> tuple[StartWorkflow, ...]:
        """Read registered workflow requests without touching checkpoints."""

        with self._open_effects_read() as (connection, _version):
            return _RunStore(connection).list()

    @contextmanager
    def open_visual_write(self) -> Iterator[SQLiteConceptStore]:
        """Publish derived overlays under the project gate without opening the saver."""
        gate = _acquire_gate(self._paths.gate, create=False)
        connection: sqlite3.Connection | None = None
        try:
            connection = _connect(self._paths.effects)
            version = _migrate_effects(connection, _validate_effects_schema(connection))
            yield SQLiteConceptStore(
                connection,
                _RunStore(connection).get,
                enabled=version >= GENERATION_CONCEPT_STORAGE_VERSION,
                writable=True,
            )
        finally:
            if connection is not None:
                connection.close()
            _release_gate(gate)

    @contextmanager
    def open_continuity_read(self) -> Iterator[_ContinuityStore]:
        with self._open_effects_read() as (connection, version):
            yield _ContinuityStore(
                connection,
                writable=False,
                enabled=version >= GENERATION_CONTINUITY_STORAGE_VERSION,
            )

    @contextmanager
    def open_story_plan_read(self) -> Iterator[_StoryPlanStore]:
        with self._open_effects_read() as (connection, version):
            if version < GENERATION_STORY_PLAN_STORAGE_VERSION:
                raise StorageError("workflow effects schema version is unsupported")
            yield _StoryPlanStore(connection, writable=False)

    @contextmanager
    def open_direction_read(self) -> Iterator[_PanelDirectionStore]:
        with self._open_effects_read() as (connection, version):
            if version < GENERATION_DIRECTION_STORAGE_VERSION:
                raise StorageError("workflow effects schema version is unsupported")
            yield _PanelDirectionStore(connection, writable=False)


def _default_checkpointer(connection: sqlite3.Connection) -> Any:
    from langgraph.checkpoint.sqlite import SqliteSaver

    return SqliteSaver(connection)


__all__ = [
    "WorkflowPaths",
    "WorkflowRuntimeRepository",
    "WorkflowSession",
    "WorkflowStorageState",
]
