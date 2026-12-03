"""Host-local workspace binding and canonical ``krita/*.kra`` resolution.

The Core never receives an absolute host path.  The docker binds one local
workspace root to the negotiated project and derives the canonical relative
locator only after rejecting traversal, symlinks, and non-``krita`` files.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID


class WorkspaceBindingError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class WorkspaceBinding:
    root: Path
    project_id: str


def bind_workspace(root: str, expected_project_id: str) -> WorkspaceBinding:
    """Bind one local project root to the negotiated project identifier."""

    if not isinstance(root, str) or not root.strip():
        raise WorkspaceBindingError("workspace_required", "select the local project root")
    candidate = Path(root).expanduser()
    if candidate.is_symlink():
        raise WorkspaceBindingError("workspace_symlink", "the workspace root must not be a symlink")
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        raise WorkspaceBindingError(
            "workspace_missing", "the workspace root does not exist"
        ) from None
    descriptor = resolved / "project.json"
    if descriptor.is_symlink() or not descriptor.is_file():
        raise WorkspaceBindingError(
            "workspace_not_project", "the selected root has no project descriptor"
        )
    try:
        payload = json.loads(descriptor.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise WorkspaceBindingError(
            "workspace_descriptor_invalid", "the project descriptor could not be read"
        ) from None
    if not isinstance(payload, dict):
        raise WorkspaceBindingError(
            "workspace_descriptor_invalid", "the project descriptor could not be read"
        )
    project_id = payload.get("project_id")
    if not isinstance(project_id, str):
        raise WorkspaceBindingError(
            "workspace_descriptor_invalid", "the project descriptor has no identifier"
        )
    try:
        expected = str(UUID(expected_project_id)).lower()
        actual = str(UUID(project_id)).lower()
    except (TypeError, ValueError):
        raise WorkspaceBindingError(
            "workspace_descriptor_invalid", "the project identifier is invalid"
        ) from None
    if actual != expected:
        raise WorkspaceBindingError(
            "workspace_project_mismatch", "the selected root belongs to another project"
        )
    return WorkspaceBinding(root=resolved, project_id=actual)


def krita_relative_path(binding: WorkspaceBinding, document_path: str) -> str:
    """Return the canonical relative locator for a saved working document."""

    if not isinstance(document_path, str) or not document_path.strip():
        raise WorkspaceBindingError("unsaved_document", "save the working file before syncing")
    normalized = _normalize(binding, document_path)
    relative = _relative_krita_path(binding, normalized)
    _reject_symlinks(binding, relative)
    if not normalized.is_file():
        raise WorkspaceBindingError("working_file_missing", "the working file does not exist")
    return relative.as_posix()


def new_krita_save_path(binding: WorkspaceBinding, path: str) -> str:
    """Validate one operator-chosen Save As target without overwriting a file."""

    if not isinstance(path, str) or not path.strip():
        raise WorkspaceBindingError("save_path_required", "choose a new .kra destination")
    normalized = _normalize(binding, path)
    relative = _relative_krita_path(binding, normalized)
    _reject_symlinks(binding, relative)
    if normalized.exists():
        raise WorkspaceBindingError("save_exists", "the selected .kra already exists")
    return relative.as_posix()


def krita_save_directory(binding: WorkspaceBinding) -> Path:
    """Return the workspace ``krita/`` directory, creating it on explicit save."""

    path = binding.root / "krita"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise WorkspaceBindingError(
            "save_directory_failed", "the krita folder could not be used"
        ) from None
    if path.is_symlink() or not path.is_dir():
        raise WorkspaceBindingError("save_directory_failed", "the krita folder could not be used")
    return path


def _normalize(binding: WorkspaceBinding, path: str) -> Path:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = binding.root / candidate
    return Path(os.path.normpath(str(candidate)))


def _relative_krita_path(binding: WorkspaceBinding, path: Path) -> Path:
    try:
        relative = path.relative_to(binding.root)
    except ValueError:
        raise WorkspaceBindingError(
            "working_path_outside_workspace", "the selected file is outside the workspace"
        ) from None
    if len(relative.parts) < 2 or relative.parts[0] != "krita" or relative.suffix != ".kra":
        raise WorkspaceBindingError(
            "working_path_not_krita", "the selected file must be krita/<name>.kra"
        )
    return relative


def _reject_symlinks(binding: WorkspaceBinding, relative: Path) -> None:
    current = binding.root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise WorkspaceBindingError(
                "working_path_symlink", "the selected path must not contain symlinks"
            )


__all__ = [
    "WorkspaceBinding",
    "WorkspaceBindingError",
    "bind_workspace",
    "krita_relative_path",
    "krita_save_directory",
    "new_krita_save_path",
]
