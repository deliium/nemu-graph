"""Immutable concept rounds, review intents, and fixture media in effects SQLite."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from uuid import UUID

from nemu_graph.domain.assets import CatalogBlobRef
from nemu_graph.domain.concepts import (
    MAX_CONCEPT_PACKAGE_BYTES,
    CandidatePackageV1,
    ConceptDecisionRecordV1,
    ConceptDecisionResultV1,
    ConceptRegistrationV1,
    ConceptRoundInputV1,
    PlannedBriefV1,
    VisualProjectionV1,
    concept_digest,
    concept_review_id,
    decode_concept,
    encode_concept,
)
from nemu_graph.domain.project_codec import decode_json_object, encode_json
from nemu_graph.domain.visual_bible import ApprovalDecision, EntrySubject
from nemu_graph.errors import InvalidDataError, NotFoundError, StorageError, WorkflowConflictError
from nemu_graph.services.workflow_effects import (
    ConceptPackage,
    ConceptPackageStage,
    PublishedConceptRound,
    StartWorkflow,
    canonical_json_bytes,
    validate_concept_seed,
)

_LOGGER = logging.getLogger("nemu_graph.repositories.concept_sqlite")
CONCEPT_TABLES = {
    "workflow_concept_input": """
        run_id TEXT NOT NULL PRIMARY KEY REFERENCES workflow_run(run_id),
        input_sha256 TEXT NOT NULL,
        payload BLOB NOT NULL
    """,
    "workflow_concept_round_input": """
        run_id TEXT NOT NULL REFERENCES workflow_run(run_id),
        round INTEGER NOT NULL CHECK(round BETWEEN 0 AND 2),
        input_sha256 TEXT NOT NULL,
        payload BLOB NOT NULL,
        PRIMARY KEY(run_id,round)
    """,
    "workflow_concept_package": """
        package_id TEXT NOT NULL PRIMARY KEY,
        schema_version INTEGER NOT NULL,
        payload BLOB NOT NULL
    """,
    "workflow_concept_round": """
        run_id TEXT NOT NULL REFERENCES workflow_run(run_id),
        round INTEGER NOT NULL CHECK(round BETWEEN 0 AND 2),
        stage TEXT NOT NULL CHECK(stage IN ('brief','candidates')),
        effect_key TEXT NOT NULL UNIQUE,
        package_id TEXT NOT NULL REFERENCES workflow_concept_package(package_id),
        PRIMARY KEY(run_id,round,stage)
    """,
    "workflow_concept_decision": """
        decision_id TEXT NOT NULL PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES workflow_run(run_id),
        round INTEGER NOT NULL CHECK(round BETWEEN 0 AND 2),
        review_id TEXT NOT NULL,
        interrupt_id TEXT NOT NULL,
        command_sha256 TEXT NOT NULL,
        payload BLOB NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('intent','applied','conflict')),
        published_revision_id TEXT UNIQUE,
        UNIQUE(run_id,round)
    """,
    "workflow_concept_media": """
        cache_key TEXT NOT NULL PRIMARY KEY,
        payload BLOB NOT NULL
    """,
    "workflow_visual_projection": """
        artifact_id TEXT NOT NULL PRIMARY KEY,
        schema_version INTEGER NOT NULL,
        payload BLOB NOT NULL
    """,
    "workflow_visual_projection_revision": """
        artifact_id TEXT NOT NULL REFERENCES workflow_visual_projection(artifact_id),
        revision_id TEXT NOT NULL,
        PRIMARY KEY(artifact_id,revision_id)
    """,
}
CONCEPT_PROGRESS_TABLES = (
    "workflow_concept_round_input",
    "workflow_concept_round",
    "workflow_concept_decision",
)


def install_concept_schema(connection: sqlite3.Connection) -> None:
    for table, definition in CONCEPT_TABLES.items():
        connection.execute(f"CREATE TABLE IF NOT EXISTS {table} ({definition})")
    validate_concept_schema(connection)


def validate_concept_schema(connection: sqlite3.Connection) -> None:
    try:
        for table, definition in CONCEPT_TABLES.items():
            expected = [
                (*line.split()[:2], int("NOT NULL" in line))
                for raw in definition.splitlines()
                if (line := raw.strip()) and not line.startswith(("PRIMARY KEY", "UNIQUE"))
            ]
            actual = [
                (row[1], row[2], row[3])
                for row in connection.execute(f"PRAGMA table_info({table})")
            ]
            if actual != expected:
                raise StorageError("concept storage table has an invalid shape")
    except sqlite3.Error:
        raise StorageError("concept storage schema could not be read") from None


def _blob(value: object) -> bytes:
    if not isinstance(value, bytes):
        raise StorageError("concept storage payload is corrupt")
    return value


def _digest(value: object) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(letter not in "0123456789abcdef" for letter in value)
    ):
        raise StorageError("concept storage digest is corrupt")
    return value


def registration_payload(request: StartWorkflow, registration: ConceptRegistrationV1) -> bytes:
    validate_concept_seed(request, registration.seed)
    assert request.concept is not None
    snapshot = registration.artist_media
    if request.concept.artist_manifest_sha256 != (
        None if snapshot is None else snapshot.manifest_sha256
    ):
        raise ValueError("concept artist snapshot does not match the run")
    return encode_concept(registration)


def read_registration(
    connection: sqlite3.Connection, request: StartWorkflow
) -> ConceptRegistrationV1:
    try:
        row = connection.execute(
            "SELECT input_sha256,payload FROM workflow_concept_input WHERE run_id = ?",
            (str(request.run_id),),
        ).fetchone()
        if row is None:
            raise StorageError("concept seed is missing")
        data = _blob(row["payload"])
        registration = decode_concept(
            data,
            ConceptRegistrationV1,
            expected_sha256=_digest(row["input_sha256"]),
            limit=MAX_CONCEPT_PACKAGE_BYTES,
        )
        if registration_payload(request, registration) != data:
            raise StorageError("concept registration does not match the run")
        return registration
    except (sqlite3.Error, ValueError):
        raise StorageError("concept seed could not be verified") from None


class SQLiteConceptStore:
    def __init__(
        self,
        connection: sqlite3.Connection,
        lookup_run: Callable[[UUID], StartWorkflow | None],
        *,
        enabled: bool,
        writable: bool,
    ) -> None:
        self._connection = connection
        self._lookup_run = lookup_run
        self._enabled = enabled
        self._writable = writable

    def _read(self, sql: str, args: tuple[object, ...]) -> sqlite3.Row | None:
        try:
            row: sqlite3.Row | None = self._connection.execute(sql, args).fetchone()
            return row
        except sqlite3.Error:
            raise StorageError("concept storage could not be read") from None

    @contextmanager
    def _write(self) -> Iterator[None]:
        if not self._enabled or not self._writable:
            raise StorageError("concept storage is not writable")
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield
                self._connection.commit()
            except BaseException:
                self._connection.rollback()
                raise
        except sqlite3.Error:
            raise StorageError("concept storage could not be written") from None

    def _run(self, run_id: UUID) -> StartWorkflow:
        request = self._lookup_run(run_id)
        if request is None or request.concept is None:
            raise NotFoundError("concept run not found")
        if not self._enabled:
            raise StorageError("concept run uses an unsupported storage version")
        return request

    def get_seed(self, run_id: UUID) -> ConceptRegistrationV1:
        return read_registration(self._connection, self._run(run_id))

    def _predecessor(self, run_id: UUID, round: int) -> ConceptDecisionRecordV1 | None:
        if round == 0:
            return None
        previous = self.find_round_decision(run_id, round - 1)
        if (
            previous is None
            or previous.result is None
            or previous.result.outcome != "applied"
            or previous.command.action != "revise"
        ):
            raise StorageError("concept round does not have a revision decision")
        return previous

    def _check_projection(self, request: StartWorkflow, record: ConceptRoundInputV1) -> None:
        selectors = request.concept
        assert selectors is not None
        projection = record.projection
        if (
            projection.story_plan_id != selectors.story_plan_id
            or projection.track != selectors.track
            or projection.subject != selectors.subject
            or projection.sheet_kinds != selectors.sheet_kinds
            or projection.media != selectors.media
            or projection.reference_fingerprints != selectors.reference_fingerprints
        ):
            raise StorageError("concept round projection does not match the run")
        previous = self._predecessor(request.run_id, record.round)
        feedback = projection.feedback
        if previous is None and feedback is None:
            return
        if (
            previous is None
            or feedback is None
            or feedback.candidate != previous.command.candidate
            or feedback.note != previous.command.note
            or feedback.decision_sha256 != concept_digest(encode_concept(previous.command))
        ):
            raise StorageError("concept revision feedback does not match its decision")
        published = self.get_round(request.run_id, record.round - 1, "candidates")
        if published is None or not isinstance(published.package, CandidatePackageV1):
            raise StorageError("concept revision feedback package is missing")
        selected = next(
            (item for item in published.package.candidates if item.ref == feedback.candidate), None
        )
        if selected is None or feedback.candidate_sha256 != concept_digest(encode_json(selected)):
            raise StorageError("concept revision feedback candidate does not match")

    def get_round_input(self, run_id: UUID, round: int) -> ConceptRoundInputV1 | None:
        request = self._run(run_id)
        row = self._read(
            "SELECT input_sha256,payload FROM workflow_concept_round_input WHERE run_id=? AND round=?",
            (str(run_id), round),
        )
        if row is None:
            return None
        try:
            record = decode_concept(
                _blob(row["payload"]),
                ConceptRoundInputV1,
                expected_sha256=_digest(row["input_sha256"]),
                limit=MAX_CONCEPT_PACKAGE_BYTES,
            )
        except ValueError:
            raise StorageError("concept round input could not be verified") from None
        if record.round != round:
            raise StorageError("concept round input has the wrong round")
        self._check_projection(request, record)
        return record

    def put_round_input(self, run_id: UUID, record: ConceptRoundInputV1) -> ConceptRoundInputV1:
        with self._write():
            self._check_projection(self._run(run_id), record)
            previous = self.get_round_input(run_id, record.round)
            if previous is not None:
                if previous != record:
                    raise WorkflowConflictError("concept round input has changed")
                return previous
            payload = encode_concept(record)
            self._connection.execute(
                "INSERT INTO workflow_concept_round_input VALUES (?,?,?,?)",
                (str(run_id), record.round, concept_digest(payload), payload),
            )
        return record

    def _round_effect_key(
        self,
        request: StartWorkflow,
        round: int,
        stage: ConceptPackageStage,
        package: ConceptPackage,
    ) -> str:
        record = self.get_round_input(request.run_id, round)
        if record is None:
            raise StorageError("concept round input is missing")
        brief = package.brief
        design = brief.design
        subject = (
            EntrySubject(kind="project_style")
            if brief.subject is None
            else EntrySubject(kind=brief.subject.kind, ref=brief.subject.ref)
        )
        if (
            design is None
            or design.track != record.projection.track
            or subject != record.projection.subject
            or design.sheet_kinds != record.projection.sheet_kinds
            or design.planner_digest != record.cache_key
            or brief.source.source_sha256 != record.projection_sha256
            or design.facts != record.projection.facts
            or brief.constraints != record.projection.constraints
        ):
            raise StorageError("concept package does not match its projection")
        predecessors = [record.effect_key]
        if record.projection.feedback is not None:
            predecessors.append(record.projection.feedback.decision_sha256)
        if stage == "candidates":
            planned = self.get_round(request.run_id, round, "brief")
            if (
                planned is None
                or not isinstance(planned.package, PlannedBriefV1)
                or not isinstance(package, CandidatePackageV1)
                or package.round != round
                or planned.package.brief != brief
                or package.alternatives
                != tuple(sorted(planned.package.alternatives, key=lambda item: item.key))
                or len(package.media) != len(package.assets)
            ):
                raise StorageError("concept candidate package does not match its brief")
            predecessors.append(planned.package_id)
        assert request.concept is not None
        return concept_digest(
            canonical_json_bytes(
                {
                    "namespace": "nemu-graph/concept-publication/v1",
                    "run": str(request.run_id),
                    "recipe": request.generation_mode,
                    "round": round,
                    "stage": stage,
                    "selectors": concept_digest(encode_json(request.concept)),
                    "predecessors": predecessors,
                }
            )
        )

    def get_round(
        self, run_id: UUID, round: int, stage: ConceptPackageStage
    ) -> PublishedConceptRound | None:
        request = self._run(run_id)
        row = self._read(
            "SELECT r.package_id,r.effect_key,p.schema_version,p.payload "
            "FROM workflow_concept_round r LEFT JOIN workflow_concept_package p "
            "ON p.package_id=r.package_id WHERE r.run_id=? AND r.round=? AND r.stage=?",
            (str(run_id), round, stage),
        )
        if row is None:
            return None
        if row["schema_version"] != 1:
            raise StorageError("concept package version is corrupt")
        package_id = _digest(row["package_id"])
        try:
            package: ConceptPackage
            if stage == "brief":
                package = decode_concept(
                    _blob(row["payload"]),
                    PlannedBriefV1,
                    expected_sha256=package_id,
                    limit=MAX_CONCEPT_PACKAGE_BYTES,
                )
            else:
                package = decode_concept(
                    _blob(row["payload"]),
                    CandidatePackageV1,
                    expected_sha256=package_id,
                    limit=MAX_CONCEPT_PACKAGE_BYTES,
                )
        except ValueError:
            raise StorageError("concept package could not be verified") from None
        effect_key = self._round_effect_key(request, round, stage, package)
        if effect_key != _digest(row["effect_key"]):
            raise StorageError("concept package effect key does not match")
        self._verify_receipt(run_id, effect_key, package_id)
        return PublishedConceptRound(package_id, effect_key, package)

    def _verify_receipt(self, run_id: UUID, effect_key: str, package_id: str) -> None:
        receipt = self._read(
            "SELECT run_id,payload_sha256,payload FROM workflow_effect WHERE effect_key=?",
            (effect_key,),
        )
        if receipt is None:
            return
        payload = _blob(receipt["payload"])
        try:
            recorded = decode_json_object(payload).get("package_id")
        except ValueError:
            raise StorageError("concept receipt is corrupt") from None
        if (
            receipt["run_id"] != str(run_id)
            or receipt["payload_sha256"] != concept_digest(payload)
            or recorded != package_id
        ):
            raise StorageError("concept receipt does not agree with its package")

    def put_round(self, run_id: UUID, round: int, package: ConceptPackage) -> PublishedConceptRound:
        stage: ConceptPackageStage = (
            "brief" if isinstance(package, PlannedBriefV1) else "candidates"
        )
        payload = encode_concept(package)
        package_id = concept_digest(payload)
        with self._write():
            request = self._run(run_id)
            effect_key = self._round_effect_key(request, round, stage, package)
            existing = self.get_round(run_id, round, stage)
            if existing is not None:
                if existing != PublishedConceptRound(package_id, effect_key, package):
                    raise WorkflowConflictError("concept package conflicts with stored data")
                return existing
            self._connection.execute(
                "INSERT OR IGNORE INTO workflow_concept_package VALUES (?,1,?)",
                (package_id, payload),
            )
            recorded = self._read(
                "SELECT schema_version,payload FROM workflow_concept_package WHERE package_id=?",
                (package_id,),
            )
            if (
                recorded is None
                or recorded["schema_version"] != 1
                or recorded["payload"] != payload
            ):
                raise StorageError("concept package conflicts with its digest")
            self._connection.execute(
                "INSERT INTO workflow_concept_round VALUES (?,?,?,?,?)",
                (str(run_id), round, stage, effect_key, package_id),
            )
        _LOGGER.debug(
            "concept package committed",
            extra={
                "event": "concept_package_committed",
                "run_id": str(run_id),
                "stage": stage,
                "round": round,
            },
        )
        return PublishedConceptRound(package_id, effect_key, package)

    def _decision(self, sql: str, args: tuple[object, ...]) -> ConceptDecisionRecordV1 | None:
        if not self._enabled:
            return None
        row = self._read("SELECT * FROM workflow_concept_decision WHERE " + sql, args)
        if row is None:
            return None
        payload = _blob(row["payload"])
        try:
            record = decode_concept(payload, ConceptDecisionRecordV1)
        except ValueError:
            raise StorageError("concept decision could not be verified") from None
        result = record.result
        if (
            encode_concept(record) != payload
            or row["decision_id"] != str(record.command.decision_id)
            or row["run_id"] != str(record.run_id)
            or row["round"] != record.round
            or row["review_id"] != str(record.command.review_id)
            or row["interrupt_id"] != record.interrupt_id
            or row["command_sha256"] != concept_digest(encode_concept(record.command))
            or row["state"] != ("intent" if result is None else result.outcome)
            or row["published_revision_id"]
            != (None if result is None or result.revision_id is None else str(result.revision_id))
        ):
            raise StorageError("concept decision does not match its metadata")
        try:
            self._validate_decision(record)
        except (WorkflowConflictError, NotFoundError):
            raise StorageError("concept decision does not match its review") from None
        return record

    def get_decision(self, decision_id: UUID) -> ConceptDecisionRecordV1 | None:
        return self._decision("decision_id=?", (str(decision_id),))

    def find_round_decision(self, run_id: UUID, round: int) -> ConceptDecisionRecordV1 | None:
        return self._decision("run_id=? AND round=?", (str(run_id), round))

    def find_revision_decision(self, revision_id: UUID) -> ConceptDecisionRecordV1 | None:
        return self._decision("published_revision_id=?", (str(revision_id),))

    def _validate_decision(self, record: ConceptDecisionRecordV1) -> None:
        request = self._run(record.run_id)
        package = self.get_round(record.run_id, record.round, "candidates")
        if (
            package is None
            or not isinstance(package.package, CandidatePackageV1)
            or concept_review_id(record.run_id, record.round, package.package_id)
            != record.command.review_id
            or request.revision_id != record.command.expected_head
            or not any(
                candidate.ref == record.command.candidate
                for candidate in package.package.review_set()
            )
        ):
            raise WorkflowConflictError("concept decision does not match its review")
        if record.rejection is not None:
            chosen = next(
                item
                for item in package.package.review_set()
                if item.ref == record.command.candidate
            )
            if record.rejection.variant != chosen.variant or record.rejection.version != 1:
                raise WorkflowConflictError("concept rejection does not match its candidate")

    def reserve_decision(self, record: ConceptDecisionRecordV1) -> ConceptDecisionRecordV1:
        if record.result is not None:
            raise InvalidDataError("concept decision must begin as intent")
        with self._write():
            existing = self.get_decision(record.command.decision_id)
            if existing is not None:
                if existing.model_copy(update={"result": None, "rejection": None}) != record:
                    raise WorkflowConflictError("concept decision id has already been used")
                return existing
            if self.find_round_decision(record.run_id, record.round) is not None:
                raise WorkflowConflictError("concept round has already consumed a decision")
            self._validate_decision(record)
            self._connection.execute(
                "INSERT INTO workflow_concept_decision VALUES (?,?,?,?,?,?,?,'intent',NULL)",
                (
                    str(record.command.decision_id),
                    str(record.run_id),
                    record.round,
                    str(record.command.review_id),
                    record.interrupt_id,
                    concept_digest(encode_concept(record.command)),
                    encode_concept(record),
                ),
            )
        return record

    def finish_decision(
        self, result: ConceptDecisionResultV1, *, rejection: ApprovalDecision | None = None
    ) -> ConceptDecisionRecordV1:
        with self._write():
            existing = self.get_decision(result.decision_id)
            if existing is None:
                raise StorageError("concept decision intent is missing")
            if existing.result is not None:
                if existing.result != result or existing.rejection != rejection:
                    raise WorkflowConflictError("concept decision has a different result")
                return existing
            try:
                finished = ConceptDecisionRecordV1(
                    run_id=existing.run_id,
                    round=existing.round,
                    interrupt_id=existing.interrupt_id,
                    command=existing.command,
                    result=result,
                    rejection=rejection,
                )
            except ValueError:
                raise StorageError("concept decision result does not match its intent") from None
            self._validate_decision(finished)
            self._connection.execute(
                "UPDATE workflow_concept_decision SET payload=?,state=?,published_revision_id=? "
                "WHERE decision_id=? AND state='intent'",
                (
                    encode_concept(finished),
                    result.outcome,
                    None if result.revision_id is None else str(result.revision_id),
                    str(result.decision_id),
                ),
            )
            return finished

    def has_progress(self, run_id: UUID) -> bool:
        if not self._enabled:
            return False
        query = " UNION ALL ".join(
            f"SELECT 1 FROM {table} WHERE run_id=?" for table in CONCEPT_PROGRESS_TABLES
        )
        return (
            self._read(query + " LIMIT 1", (str(run_id),) * len(CONCEPT_PROGRESS_TABLES))
            is not None
        )

    def get(self, key: str) -> CatalogBlobRef | None:
        if not self._enabled:
            return None
        _digest(key)
        row = self._read("SELECT payload FROM workflow_concept_media WHERE cache_key=?", (key,))
        if row is None:
            return None
        payload = _blob(row["payload"])
        try:
            ref = CatalogBlobRef.model_validate(decode_json_object(payload))
            if encode_json(ref) != payload:
                raise ValueError("noncanonical concept cache record")
        except ValueError:
            raise StorageError("concept media cache is corrupt") from None
        return ref

    def put(self, key: str, ref: CatalogBlobRef) -> CatalogBlobRef:
        with self._write():
            existing = self.get(key)
            if existing is not None:
                if existing != ref:
                    raise StorageError("concept media cache conflicts with stored bytes")
                return existing
            self._connection.execute(
                "INSERT INTO workflow_concept_media VALUES (?,?)", (key, encode_json(ref))
            )
        return ref

    def get_visual(self, artifact_id: str) -> VisualProjectionV1:
        if not self._enabled:
            raise NotFoundError("visual artifact not found")
        _digest(artifact_id)
        row = self._read(
            "SELECT p.schema_version,p.payload,EXISTS (SELECT 1 FROM workflow_visual_projection_revision r "
            "WHERE r.artifact_id=p.artifact_id) AS linked FROM workflow_visual_projection p WHERE p.artifact_id=?",
            (artifact_id,),
        )
        if row is None:
            raise NotFoundError("visual artifact not found")
        if row["schema_version"] != 1 or row["linked"] != 1:
            raise StorageError("visual artifact has no valid publication")
        try:
            artifact = decode_concept(
                _blob(row["payload"]),
                VisualProjectionV1,
                expected_sha256=artifact_id,
                limit=MAX_CONCEPT_PACKAGE_BYTES,
            )
        except ValueError:
            raise StorageError("visual artifact could not be verified") from None
        self._verify_render_direction(artifact)
        return artifact

    def _verify_render_direction(self, artifact: VisualProjectionV1) -> None:
        if artifact.direction_id is None:
            return
        # Decode the upstream as a direction only; never follow a chain of render links.
        row = self._read(
            "SELECT p.schema_version,p.payload,EXISTS (SELECT 1 FROM workflow_visual_projection_revision r "
            "WHERE r.artifact_id=p.artifact_id) AS linked FROM workflow_visual_projection p WHERE p.artifact_id=?",
            (artifact.direction_id,),
        )
        if row is None or row["schema_version"] != 1 or row["linked"] != 1:
            raise StorageError("fixture render direction has no valid publication")
        try:
            direction = decode_concept(
                _blob(row["payload"]),
                VisualProjectionV1,
                expected_sha256=artifact.direction_id,
                limit=MAX_CONCEPT_PACKAGE_BYTES,
            )
        except ValueError:
            raise StorageError("fixture render direction could not be verified") from None
        if direction.kind != "panel_direction" or (
            artifact.model_copy(
                update={
                    "kind": "panel_direction",
                    "direction_id": None,
                    "render": None,
                    "render_request_sha256": None,
                }
            )
            != direction
        ):
            raise StorageError("fixture render direction does not match")

    def find_render(self, request_sha256: str) -> tuple[str, VisualProjectionV1] | None:
        _digest(request_sha256)
        row = self._read(
            "SELECT artifact_id FROM workflow_visual_projection "
            "WHERE json_extract(CAST(payload AS TEXT),'$.render_request_sha256')=? ORDER BY artifact_id LIMIT 1",
            (request_sha256,),
        )
        if row is None:
            return None
        artifact_id = _digest(row["artifact_id"])
        artifact = self.get_visual(artifact_id)
        if artifact.kind != "panel_render" or artifact.render_request_sha256 != request_sha256:
            raise StorageError("fixture render has the wrong request identity")
        return artifact_id, artifact

    def put_visual(self, revision_id: UUID, artifact: VisualProjectionV1) -> str:
        payload = encode_concept(artifact)
        artifact_id = concept_digest(payload)
        with self._write():
            self._verify_render_direction(artifact)
            self._connection.execute(
                "INSERT OR IGNORE INTO workflow_visual_projection VALUES (?,1,?)",
                (artifact_id, payload),
            )
            row = self._read(
                "SELECT schema_version,payload FROM workflow_visual_projection WHERE artifact_id=?",
                (artifact_id,),
            )
            if row is None or row["schema_version"] != 1 or row["payload"] != payload:
                raise StorageError("visual artifact does not match its digest")
            self._connection.execute(
                "INSERT OR IGNORE INTO workflow_visual_projection_revision VALUES (?,?)",
                (artifact_id, str(revision_id)),
            )
        return artifact_id
