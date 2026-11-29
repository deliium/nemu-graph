"""Workspace conventions, canonical JSON, and exclusive file publication."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, ValidationError

from nemu_graph.domain.revisions import ProjectDescriptor
from nemu_graph.errors import InvalidDataError, NotFoundError, StorageError

WORKSPACE_DIRECTORIES = (
    "scripts",
    "knowledge",
    "visual-bible",
    "visual-bible/concepts",
    "storyboard/revisions",
    "renders",
    "pages/layered",
    "pages/exported",
    "krita",
    ".nemu",
)

# Directories whose contents are written by Core. Artist-owned directories such
# as ``scripts`` and ``krita`` are created when missing but may be symlinked.
_MACHINE_OWNED_DIRECTORIES = frozenset(
    {
        "storyboard/revisions",
        "renders",
        "pages/layered",
        "pages/exported",
        ".nemu",
    }
)


def encode_json(model: BaseModel) -> bytes:
    """Encode a model as canonical UTF-8 JSON with one trailing newline."""

    payload = model.model_dump(mode="json")
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return (text + "\n").encode("utf-8")


def publish_exclusive(path: Path, data: bytes) -> None:
    """Publish ``data`` at ``path`` without ever replacing an existing file.

    A complete temporary file is written in the destination directory and then
    hard-linked to the final name. ``FileExistsError`` is reported to the caller
    for collision handling; every other OS error becomes ``StorageError``.
    """

    temporary_name: str | None = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary_name, path)
    except FileExistsError:
        raise
    except OSError:
        raise StorageError("could not publish file") from None
    finally:
        if temporary_name is not None:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass


def owned_path(root: Path, relative: str) -> Path:
    """Resolve a machine-owned project-relative POSIX path safely.

    Rejects absolute paths, traversal, backslashes, non-canonical spellings, and
    any component that is a static symlink. Reading never creates directories.
    """

    if not relative or "\\" in relative:
        raise InvalidDataError("path: invalid")
    pure = PurePosixPath(relative)
    if pure.is_absolute() or not pure.parts or any(part in {".", ".."} for part in pure.parts):
        raise InvalidDataError("path: invalid")
    if pure.as_posix() != relative:
        raise InvalidDataError("path: non_canonical")

    current = root
    for part in pure.parts:
        current = current / part
        if current.is_symlink():
            raise InvalidDataError("path: symlink")

    resolved = current.resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError:
        raise InvalidDataError("path: escapes_root") from None
    return current


class Workspace:
    """An explicitly selected local project root."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root).expanduser().resolve()

    @property
    def root(self) -> Path:
        return self._root

    @property
    def descriptor_path(self) -> Path:
        return owned_path(self._root, "project.json")

    def descriptor(self) -> ProjectDescriptor:
        """Read the workspace descriptor without creating anything."""

        path = self.descriptor_path
        if not path.exists():
            raise NotFoundError("project descriptor not found")
        if not path.is_file():
            raise InvalidDataError("project descriptor is not a file")
        try:
            raw = path.read_bytes()
        except OSError:
            raise StorageError("project descriptor could not be read") from None
        try:
            return ProjectDescriptor.model_validate_json(raw)
        except (ValidationError, ValueError, UnicodeDecodeError):
            raise InvalidDataError("project descriptor is invalid") from None

    def initialize(self, descriptor: ProjectDescriptor) -> None:
        """Create the workspace tree and publish its descriptor exactly once."""

        if self.descriptor_path.exists():
            existing = self.descriptor()
            if existing != descriptor:
                raise InvalidDataError("workspace descriptor does not match")
            self._create_directories()
            return

        self._create_directories()
        try:
            publish_exclusive(self.descriptor_path, encode_json(descriptor))
        except FileExistsError:
            winner = self.descriptor()
            if winner != descriptor:
                raise InvalidDataError("workspace descriptor does not match") from None

    def _create_directories(self) -> None:
        machine_paths = {
            relative: owned_path(self._root, relative)
            for relative in WORKSPACE_DIRECTORIES
            if relative in _MACHINE_OWNED_DIRECTORIES
        }
        try:
            for relative in WORKSPACE_DIRECTORIES:
                path = machine_paths.get(relative, self._root / relative)
                path.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise StorageError("workspace directories could not be created") from None
