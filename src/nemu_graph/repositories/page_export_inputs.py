"""Read the explicit page-export inputs document and pinned author files."""

from __future__ import annotations

import hashlib
from pathlib import Path

from nemu_graph.domain.page_composition import (
    PAGE_EXPORT_FONT_LIMIT,
    PAGE_EXPORT_INPUT_LIMIT,
    PAGE_EXPORT_OVERLAY_LIMIT,
    PageExportFontV1,
    PageExportOverlayRequestV1,
    PageExportRequestV1,
)
from nemu_graph.domain.project_codec import decode_json_object
from nemu_graph.errors import InvalidDataError, StorageError
from nemu_graph.repositories.workspace import Workspace, owned_path

_FONT_SUFFIXES = (".ttf", ".otf", ".ttc")
_OVERLAY_SUFFIXES = (".png",)


def _read_bounded(path: Path, *, limit: int) -> bytes:
    try:
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
    except OSError:
        raise StorageError("page export input could not be read") from None
    if len(data) > limit:
        raise InvalidDataError("page export input exceeds its bound")
    return data


class PageExportInputRepository:
    """Workspace-confined reads for the request, font and overlay snapshots."""

    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace

    @property
    def root(self) -> Path:
        return self._workspace.root

    def _scripts_path(self, relative: str, suffixes: tuple[str, ...]) -> Path:
        if not relative.startswith("scripts/"):
            raise InvalidDataError("page export input path is not under scripts")
        if not relative.endswith(suffixes):
            raise InvalidDataError("page export input path has an unsupported suffix")
        path = owned_path(self.root, relative)
        if path.is_symlink():
            raise InvalidDataError("page export input path is a symlink")
        if not path.is_file():
            raise InvalidDataError("page export input path is not a regular file")
        return path

    def read_request(self, relative: str) -> PageExportRequestV1:
        path = self._scripts_path(relative, (".json",))
        data = _read_bounded(path, limit=PAGE_EXPORT_INPUT_LIMIT)
        try:
            payload = decode_json_object(data)
        except ValueError:
            raise InvalidDataError("page export request is not valid JSON") from None
        try:
            return PageExportRequestV1.model_validate(payload)
        except ValueError:
            raise InvalidDataError("page export request is invalid") from None

    def read_font(self, font: PageExportFontV1, *, max_bytes: int) -> bytes:
        limit = min(PAGE_EXPORT_FONT_LIMIT, max_bytes)
        path = self._scripts_path(font.path, _FONT_SUFFIXES)
        data = _read_bounded(path, limit=limit)
        if hashlib.sha256(data).hexdigest() != font.sha256:
            raise InvalidDataError("page export font digest does not match")
        return data

    def read_overlay(
        self,
        overlay: PageExportOverlayRequestV1,
        *,
        max_bytes: int,
    ) -> bytes:
        limit = min(PAGE_EXPORT_OVERLAY_LIMIT, max_bytes)
        path = self._scripts_path(overlay.path, _OVERLAY_SUFFIXES)
        data = _read_bounded(path, limit=limit)
        if hashlib.sha256(data).hexdigest() != overlay.sha256:
            raise InvalidDataError("page export overlay digest does not match")
        return data


__all__ = ["PageExportInputRepository"]
