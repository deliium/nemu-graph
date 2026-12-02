"""Bounded, workspace-relative reads for review commands."""

from __future__ import annotations

import hashlib
import json
import stat
from pathlib import Path
from uuid import UUID

from nemu_graph.domain.concepts import ConceptDecisionRecordV1
from nemu_graph.domain.incremental_review import (
    AcceptedBaselineV1,
    RevisionDecisionV1,
    RevisionReviewStartV1,
)
from nemu_graph.errors import InvalidDataError, NotFoundError, StorageError, WorkflowConflictError
from nemu_graph.repositories.workspace import Workspace, owned_path

_MAX_REQUEST_BYTES = 256 * 1024


def _read_bounded(workspace: Workspace, relative: str) -> bytes:
    path = owned_path(workspace.root, relative)
    try:
        status = path.stat()
    except FileNotFoundError:
        raise NotFoundError("review input file not found") from None
    except OSError:
        raise StorageError("review input file could not be inspected") from None
    if not stat.S_ISREG(status.st_mode):
        raise InvalidDataError("review input is not a regular file")
    if status.st_size > _MAX_REQUEST_BYTES:
        raise InvalidDataError("review input exceeds the bound")
    try:
        return path.read_bytes()
    except OSError:
        raise StorageError("review input file could not be read") from None


def find_workspace_file_by_sha256(
    root: Path,
    digest: str,
    *,
    directory: str = "scripts",
    suffixes: tuple[str, ...] = (".md", ".json"),
    max_files: int = 256,
) -> bytes:
    """Locate one bounded workspace source by its verified content digest."""

    if not isinstance(digest, str) or len(digest) != 64:
        raise InvalidDataError("review source digest is invalid")
    base = owned_path(root, directory)
    try:
        if not base.is_dir():
            raise NotFoundError("review source directory not found")
    except OSError:
        raise StorageError("review source directory could not be inspected") from None
    inspected = 0
    for path in sorted(base.rglob("*")):
        inspected += 1
        if inspected > max_files:
            break
        if path.is_symlink():
            continue
        try:
            status = path.stat()
        except OSError:
            continue
        if not stat.S_ISREG(status.st_mode) or path.suffix not in suffixes:
            continue
        if status.st_size > _MAX_REQUEST_BYTES:
            continue
        try:
            data = path.read_bytes()
        except OSError:
            raise StorageError("review source file could not be read") from None
        if hashlib.sha256(data).hexdigest() == digest:
            return data
    raise NotFoundError("review stage source not found")


def _decode(data: bytes) -> dict[str, object]:
    try:
        payload = json.loads(data)
    except (TypeError, ValueError):
        raise InvalidDataError("review input is not valid JSON") from None
    if not isinstance(payload, dict):
        raise InvalidDataError("review input must be a JSON object")
    return payload


def read_review_start(
    root: Path, relative: str
) -> tuple[RevisionReviewStartV1, bytes | None]:
    """Read one start request plus a verified accepted-baseline snapshot.

    A ``published`` baseline returns ``None`` so the composition root can derive
    the round-zero snapshot from the exact published direction, structural
    layout and optional page export named by the request.
    """

    workspace = Workspace(root)
    payload = _decode(_read_bounded(workspace, relative))
    try:
        start = RevisionReviewStartV1.model_validate(payload)
    except ValueError:
        raise InvalidDataError("review start request is invalid") from None
    baseline = start.baseline
    if not isinstance(baseline, AcceptedBaselineV1):
        return start, None
    from nemu_graph.repositories.revision_reviews import RevisionReviewRepository

    reviews = RevisionReviewRepository(workspace)
    accepted = reviews.accepted(start.chapter_id)
    if (
        accepted is None
        or accepted.revision_id != baseline.accepted_revision_id
        or accepted.manifest_digest != baseline.manifest_digest
    ):
        raise WorkflowConflictError("accepted review baseline changed")
    candidate = reviews.get_candidate(accepted.revision_id)
    if candidate is None:
        raise NotFoundError("accepted review candidate not found")
    manifest, _ = candidate
    data = reviews.read_member(manifest.candidate_id, "snapshot")
    if start.concept_run_id is not None:
        data = _with_concept_decision(workspace, start, data)
    return start, data


def _with_concept_decision(
    workspace: Workspace, start: RevisionReviewStartV1, data: bytes
) -> bytes:
    from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository

    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open_concept_read() as store:
        record = store.get_decision(start.concept_decision_id or UUID(int=0))
    if record is None or record.run_id != start.concept_run_id:
        raise NotFoundError("concept decision not found")
    snapshot = _apply_concept_decision(_decode(data), start, record)
    return json.dumps(
        snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _apply_concept_decision(
    snapshot: dict[str, object],
    start: RevisionReviewStartV1,
    record: ConceptDecisionRecordV1,
) -> dict[str, object]:
    result = record.result
    if result is None or result.outcome != "applied":
        raise WorkflowConflictError("concept decision is not applied")
    if result.action != "approve" or result.entry is None:
        raise WorkflowConflictError("concept decision did not approve an entry")
    slot = start.concept_slot
    if slot is None:
        raise InvalidDataError("concept slot is required")
    slots = snapshot.get("concept_slots")
    if not isinstance(slots, list):
        raise InvalidDataError("review baseline slots are invalid")
    entry = result.entry
    digest = hashlib.sha256(
        json.dumps(
            {
                "run_id": str(record.run_id),
                "round": record.round,
                "entry": entry.model_dump(mode="json"),
                "decision_id": str(result.decision_id),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    found = False
    for item in slots:
        if isinstance(item, dict) and item.get("slot") == slot:
            item["version"] = str(entry.version)
            item["digest"] = digest
            found = True
    if not found:
        raise InvalidDataError("review baseline does not carry the concept slot")
    return snapshot


def read_review_decision(root: Path, relative: str) -> RevisionDecisionV1:
    workspace = Workspace(root)
    payload = _decode(_read_bounded(workspace, relative))
    try:
        return RevisionDecisionV1.model_validate(payload)
    except ValueError:
        raise InvalidDataError("review decision is invalid") from None


__all__ = ["read_review_decision", "read_review_start"]
