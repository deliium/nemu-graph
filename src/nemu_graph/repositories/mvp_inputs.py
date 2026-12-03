"""Bounded owned inputs and exclusive locks for the v1-14 MVP façades.

This module owns only filesystem access that the transport façade needs before
the existing publication services can be called. It never mutates published
creative state directly.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from nemu_graph.domain.assets import AssetManifest
from nemu_graph.domain.continuity import ContinuityInputV1, encode_continuity_input
from nemu_graph.domain.project_codec import decode_json_object, encode_json
from nemu_graph.domain.values import WorkspacePath
from nemu_graph.errors import (
    InvalidDataError,
    NotFoundError,
    StorageError,
    WorkflowConflictError,
)
from nemu_graph.repositories.workspace import Workspace, owned_path, publish_exclusive

try:  # pragma: no cover - platform import guard
    import fcntl as _fcntl
except ImportError:  # pragma: no cover
    _fcntl = None  # type: ignore[assignment]

MAX_MVP_INPUT_BYTES = 512 * 1024
_INIT_INTENT = ".nemu/init-v1.json"
_INIT_LOCK = ".nemu/init-v1.lock"


class InitSeedIntentV1(BaseModel):
    """The exact, replayable identity pinned before descriptor publication."""

    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    title: str
    chapter_id: UUID
    chapter_title: str


def encode_intent(intent: InitSeedIntentV1) -> bytes:
    payload = intent.model_dump(mode="json")
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return (text + "\n").encode("utf-8")


def decode_intent(data: bytes) -> InitSeedIntentV1:
    try:
        payload = decode_json_object(data)
        return InitSeedIntentV1.model_validate(payload)
    except (ValidationError, ValueError):
        raise InvalidDataError("project seed intent is invalid") from None


def acquire_init_lock(workspace: Workspace) -> Any:
    """Hold one project-scoped initialization lock without blocking."""

    directory = owned_path(workspace.root, ".nemu")
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise StorageError("project state directory could not be created") from None
    path = owned_path(workspace.root, _INIT_LOCK)
    try:
        handle = path.open("a+b")
    except OSError:
        raise StorageError("project initialization lock could not be opened") from None
    if _fcntl is None:  # pragma: no cover - non-POSIX fallback
        return handle
    try:
        _fcntl.flock(handle.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise StorageError("project initialization is busy") from None
    except OSError:
        handle.close()
        raise StorageError("project initialization lock could not be acquired") from None
    return handle


def release_init_lock(handle: Any) -> None:
    try:
        if _fcntl is not None:
            _fcntl.flock(handle.fileno(), _fcntl.LOCK_UN)
    finally:
        handle.close()


def read_init_intent(workspace: Workspace) -> InitSeedIntentV1 | None:
    path = owned_path(workspace.root, _INIT_INTENT)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        raise StorageError("project seed intent could not be read") from None
    return decode_intent(data)


def publish_init_intent(workspace: Workspace, intent: InitSeedIntentV1) -> bytes:
    data = encode_intent(intent)
    path = owned_path(workspace.root, _INIT_INTENT)
    try:
        publish_exclusive(path, data)
    except FileExistsError:
        existing = path.read_bytes()
        if existing != data:
            raise InvalidDataError("project seed intent does not match") from None
        return existing
    except OSError:
        raise StorageError("project seed intent could not be published") from None
    return data


def prepare_destination(root: Path) -> Workspace:
    """Inspect a requested project root before any workspace state is created."""

    root = Path(root).expanduser()
    try:
        exists = root.exists()
    except OSError:
        raise StorageError("project destination could not be inspected") from None
    if exists:
        if root.is_symlink() or not root.is_dir():
            raise InvalidDataError("project destination is not a directory")
        try:
            entries = list(root.iterdir())
        except OSError:
            raise StorageError("project destination could not be read") from None
        if entries and not (root / "project.json").is_file():
            raise InvalidDataError("project destination is not a project")
    return Workspace(root)


def descriptor_exists(workspace: Workspace) -> bool:
    path = workspace.descriptor_path
    try:
        return path.exists()
    except OSError:
        raise StorageError("project descriptor could not be inspected") from None


def publish_owned_exclusive(workspace: Workspace, relative_path: str, data: bytes) -> None:
    """Publish exact bytes beneath the workspace without replacing other bytes."""

    path = owned_path(workspace.root, relative_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise StorageError("owned input directory could not be created") from None
    try:
        publish_exclusive(path, data)
    except FileExistsError:
        try:
            existing = path.read_bytes()
        except OSError:
            raise StorageError("owned input could not be read") from None
        if existing != data:
            raise WorkflowConflictError("owned input already exists with other bytes") from None
    except OSError:
        raise StorageError("owned input could not be published") from None


def ensure_empty_continuity(workspace: Workspace, story_plan_id: str) -> str:
    """Publish the canonical empty continuity input for one story plan."""

    document = ContinuityInputV1(story_plan_id=story_plan_id)
    data = encode_continuity_input(document)
    relative = f"scripts/nemu-generated/continuity/{story_plan_id}.json"
    publish_owned_exclusive(workspace, relative, data)
    return relative


def read_owned_bytes(
    workspace: Workspace,
    relative_path: str,
    *,
    max_bytes: int,
    missing_message: str = "owned input not found",
    invalid_message: str = "owned input is invalid",
) -> bytes:
    """Read one bounded, regular, non-symlinked workspace file."""

    try:
        owned_path(workspace.root, relative_path)
    except InvalidDataError:
        raise InvalidDataError(invalid_message) from None
    path = owned_path(workspace.root, relative_path)
    try:
        status = path.stat()
    except FileNotFoundError:
        raise NotFoundError(missing_message) from None
    except OSError:
        raise StorageError("owned input could not be read") from None
    if not path.is_file():
        raise InvalidDataError(invalid_message)
    if status.st_size > max_bytes:
        raise InvalidDataError(invalid_message)
    try:
        data = path.read_bytes()
    except OSError:
        raise StorageError("owned input could not be read") from None
    if len(data) > max_bytes:
        raise InvalidDataError(invalid_message)
    return data


def read_owned_json(workspace: Workspace, relative_path: str) -> tuple[str, bytes]:
    """Read one bounded canonical JSON document beneath ``scripts/``."""

    try:
        relative = TypeAdapter(WorkspacePath).validate_python(relative_path)
    except (ValidationError, ValueError):
        raise InvalidDataError("input path is invalid") from None
    pure = PurePosixPath(relative)
    if pure.suffix != ".json" or len(pure.parts) < 2 or pure.parts[0] != "scripts":
        raise InvalidDataError("input path is not an allowed JSON file")
    path = owned_path(workspace.root, relative)
    try:
        status = path.stat()
    except FileNotFoundError:
        raise NotFoundError("input file not found") from None
    except OSError:
        raise StorageError("input file could not be read") from None
    if not path.is_file():
        raise InvalidDataError("input file is not a regular file")
    if status.st_size > MAX_MVP_INPUT_BYTES:
        raise InvalidDataError("input file is too large")
    try:
        raw = path.read_bytes()
    except OSError:
        raise StorageError("input file could not be read") from None
    if len(raw) > MAX_MVP_INPUT_BYTES:
        raise InvalidDataError("input file is too large")
    return relative, raw


def read_asset_manifest(
    workspace: Workspace, relative_path: str
) -> tuple[str, AssetManifest, bytes]:
    relative, raw = read_owned_json(workspace, relative_path)
    try:
        payload = decode_json_object(raw)
        manifest = AssetManifest.model_validate(payload)
    except (ValidationError, ValueError):
        raise InvalidDataError("asset manifest is invalid") from None
    canonical = encode_json(manifest)
    return relative, manifest, canonical


def assets_digest(manifest: AssetManifest) -> str:
    return hashlib.sha256(encode_json(manifest)).hexdigest()


def is_empty_catalog(manifest: AssetManifest) -> bool:
    visual_bible = manifest.visual_bible
    return not any(
        (
            manifest.sources,
            manifest.references,
            manifest.concepts,
            manifest.renders,
            manifest.pages,
            visual_bible.characters,
            visual_bible.appearances,
            visual_bible.locations,
            visual_bible.props,
            visual_bible.briefs,
            visual_bible.variants,
            visual_bible.approvals,
            visual_bible.entries,
        )
    )


def has_imported_approvals(manifest: AssetManifest) -> bool:
    if manifest.visual_bible.approvals:
        return True
    return any(
        entry.approval is not None or entry.status == "approved"
        for entry in manifest.visual_bible.entries
    )


__all__ = [
    "InitSeedIntentV1",
    "acquire_init_lock",
    "assets_digest",
    "decode_intent",
    "descriptor_exists",
    "encode_intent",
    "ensure_empty_continuity",
    "has_imported_approvals",
    "is_empty_catalog",
    "prepare_destination",
    "publish_init_intent",
    "publish_owned_exclusive",
    "read_asset_manifest",
    "read_init_intent",
    "read_owned_bytes",
    "read_owned_json",
    "release_init_lock",
]
