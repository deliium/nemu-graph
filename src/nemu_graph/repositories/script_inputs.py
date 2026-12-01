"""Explicit, bounded UTF-8 script input owned by the artist."""

from __future__ import annotations

import hashlib
import logging
from pathlib import PurePosixPath

from pydantic import TypeAdapter, ValidationError

from nemu_graph.domain.concepts import MAX_CONCEPT_INPUT_BYTES
from nemu_graph.domain.continuity import MAX_CONTINUITY_INPUT_BYTES
from nemu_graph.domain.values import WorkspacePath
from nemu_graph.errors import InvalidDataError, NotFoundError, StorageError
from nemu_graph.repositories.workspace import Workspace, owned_path
from nemu_graph.services.ports import (
    ContinuitySource,
    MarkdownSource,
    ScriptSource,
    ScriptSpan,
)

_LOGGER = logging.getLogger("nemu_graph.repositories.script_inputs")

MAX_SCRIPT_BYTES = 64 * 1024
MAX_SCRIPT_SPANS = 512
_ALLOWED_SUFFIXES = frozenset({".txt", ".md"})


def load_script_source(workspace: Workspace, relative_path: str) -> ScriptSource:
    """Read one caller-selected script file without writing or auto-discovery.

    The path must be canonical, live under ``scripts/``, and contain no symlink
    component. Only the exact bounded bytes are hashed.
    """

    try:
        relative = TypeAdapter(WorkspacePath).validate_python(relative_path)
    except ValidationError:
        raise InvalidDataError("script path is invalid") from None

    pure = PurePosixPath(relative)
    if pure.suffix not in _ALLOWED_SUFFIXES or len(pure.parts) < 2 or pure.parts[0] != "scripts":
        raise InvalidDataError("script path is not an allowed text file")
    relative = pure.as_posix()

    path = owned_path(workspace.root, relative)
    try:
        status = path.stat()
    except FileNotFoundError:
        raise NotFoundError("script file not found") from None
    except OSError:
        raise StorageError("script file could not be read") from None
    if not path.is_file():
        raise InvalidDataError("script file is not a regular file")
    if status.st_size > MAX_SCRIPT_BYTES:
        raise InvalidDataError("script file is too large")
    try:
        with path.open("rb") as script:
            raw = script.read(MAX_SCRIPT_BYTES + 1)
    except OSError:
        raise StorageError("script file could not be read") from None
    if len(raw) > MAX_SCRIPT_BYTES:
        raise InvalidDataError("script file is too large")

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InvalidDataError("script file is not UTF-8") from None

    spans: list[ScriptSpan] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if len(spans) >= MAX_SCRIPT_SPANS:
            raise InvalidDataError("script file has too many spans")
        spans.append(ScriptSpan(span_id=f"sp{len(spans) + 1:04d}", text=stripped))
    if not spans:
        raise InvalidDataError("script file has no readable content")

    _LOGGER.debug(
        "script input loaded",
        extra={
            "event": "script_input_loaded",
            "operation": "load_script",
        },
    )
    return ScriptSource(
        relative_path=relative,
        sha256=hashlib.sha256(raw).hexdigest(),
        spans=tuple(spans),
    )


__all__ = [
    "MAX_SCRIPT_BYTES",
    "MAX_SCRIPT_SPANS",
    "load_continuity_source",
    "load_concept_input",
    "load_markdown_source",
    "load_script_source",
]


def load_markdown_source(workspace: Workspace, relative_path: str) -> MarkdownSource:
    """Read one owned ``.md`` chapter without normalizing its bytes."""

    relative, raw = _read_owned_text(workspace, relative_path, suffixes=frozenset({".md"}))
    _LOGGER.debug(
        "markdown input loaded",
        extra={"event": "markdown_input_loaded", "operation": "load_markdown"},
    )
    return MarkdownSource(
        relative_path=relative,
        sha256=hashlib.sha256(raw).hexdigest(),
        data=raw,
    )


def load_continuity_source(
    workspace: Workspace,
    relative_path: str,
) -> ContinuitySource:
    """Read one owned ``.json`` evidence document without normalizing bytes."""

    relative, raw = _read_owned_text(
        workspace,
        relative_path,
        suffixes=frozenset({".json"}),
        max_bytes=MAX_CONTINUITY_INPUT_BYTES,
    )
    _LOGGER.debug(
        "continuity input loaded",
        extra={"event": "continuity_input_loaded", "operation": "load_continuity"},
    )
    return ContinuitySource(
        relative_path=relative,
        sha256=hashlib.sha256(raw).hexdigest(),
        data=raw,
    )


def load_concept_input(workspace: Workspace, relative_path: str) -> bytes:
    """Read an explicitly selected JSON file from the owned concept-input directory."""

    _, raw = _read_owned_text(
        workspace,
        relative_path,
        suffixes=frozenset({".json"}),
        max_bytes=MAX_CONCEPT_INPUT_BYTES,
        directory="visual_bible/inputs",
    )
    return raw


def _read_owned_text(
    workspace: Workspace,
    relative_path: str,
    *,
    suffixes: frozenset[str],
    max_bytes: int = MAX_SCRIPT_BYTES,
    directory: str = "scripts",
) -> tuple[str, bytes]:
    input_kind = "script" if directory == "scripts" else "concept input"
    try:
        relative = TypeAdapter(WorkspacePath).validate_python(relative_path)
    except ValidationError:
        raise InvalidDataError(f"{input_kind} path is invalid") from None

    pure = PurePosixPath(relative)
    prefix = PurePosixPath(directory)
    if pure.suffix not in suffixes or prefix not in pure.parents:
        raise InvalidDataError(f"{input_kind} path is not an allowed text file")
    relative = pure.as_posix()

    path = owned_path(workspace.root, relative)
    try:
        status = path.stat()
    except FileNotFoundError:
        raise NotFoundError("script file not found") from None
    except OSError:
        raise StorageError("script file could not be read") from None
    if not path.is_file():
        raise InvalidDataError("script file is not a regular file")
    if status.st_size > max_bytes:
        raise InvalidDataError("script file is too large")
    try:
        with path.open("rb") as script:
            raw = script.read(max_bytes + 1)
    except OSError:
        raise StorageError("script file could not be read") from None
    if len(raw) > max_bytes:
        raise InvalidDataError("script file is too large")
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InvalidDataError("script file is not UTF-8") from None
    return relative, raw
