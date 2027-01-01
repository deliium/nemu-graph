"""Immutable, content-addressed composition plans, guides, and approvals."""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

from nemu_graph.domain.panel_composition import (
    CompositionApprovalV1,
    CompositionGuideV1,
    PanelCompositionV1,
    composition_digest,
    decode_approval,
    decode_composition,
    encode_approval,
    encode_composition,
)
from nemu_graph.errors import InvalidDataError, NotFoundError, StorageError
from nemu_graph.repositories.workspace import Workspace, owned_path, publish_exclusive

_BASE = ".nemu/composition"
_PLANS = f"{_BASE}/plans"
_GUIDES = f"{_BASE}/guides"
_APPROVALS = f"{_BASE}/approvals"
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_MAX_PLAN_BYTES = 256 * 1024
_MAX_APPROVAL_BYTES = 16 * 1024
_MAX_GUIDE_BYTES = 32 * 1024 * 1024
_MAX_APPROVALS = 64
_HEX = frozenset("0123456789abcdef")


def _key(value: str) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(item not in _HEX for item in value):
        raise InvalidDataError("composition key is invalid")
    return value


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _png_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 33 or not data.startswith(_PNG_SIGNATURE):
        raise InvalidDataError("composition guide is not a PNG")
    return struct.unpack(">II", data[16:24])


class CompositionPlanRepository:
    """One project's read-mostly composition store under ``.nemu/composition``."""

    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace

    @property
    def root(self) -> Path:
        return self._workspace.root

    def plan_path(self, composition_id: str) -> str:
        return f"{_PLANS}/{_key(composition_id)}.json"

    def guide_path(self, sha256: str) -> str:
        return f"{_GUIDES}/{_key(sha256)}.png"

    def _path(self, relative: str) -> Path:
        return owned_path(self.root, relative)

    def _read(self, relative: str, limit: int, message: str) -> bytes:
        path = self._path(relative)
        if not path.exists() or not path.is_file():
            raise NotFoundError(message)
        try:
            with path.open("rb") as handle:
                data = handle.read(limit + 1)
        except OSError:
            raise StorageError(message) from None
        if len(data) > limit:
            raise StorageError(message)
        return data

    def _publish(self, relative: str, data: bytes, message: str) -> None:
        path = self._path(relative)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            publish_exclusive(path, data)
        except FileExistsError:
            existing = self._read(relative, len(data) + 1, message)
            if existing != data:
                raise StorageError(message) from None
        except OSError:
            raise StorageError(message) from None

    def publish_plan(self, composition: PanelCompositionV1) -> str:
        payload = encode_composition(composition)
        digest = composition_digest(composition)
        self._publish(
            self.plan_path(digest),
            payload,
            "composition plan collided with different bytes",
        )
        return digest

    def read_plan(self, composition_id: str) -> PanelCompositionV1:
        key = _key(composition_id)
        data = self._read(self.plan_path(key), _MAX_PLAN_BYTES, "composition plan not found")
        if _sha256(data) != key:
            raise StorageError("composition plan digest does not match its bytes")
        try:
            composition = decode_composition(data)
        except ValueError:
            raise StorageError("composition plan is corrupt") from None
        if encode_composition(composition) != data:
            raise StorageError("composition plan is not canonical")
        if composition_digest(composition) != key:
            raise StorageError("composition plan identity is inconsistent")
        return composition

    def publish_guide(self, guide: CompositionGuideV1, data: bytes) -> None:
        if len(data) > _MAX_GUIDE_BYTES:
            raise InvalidDataError("composition guide exceeds its bound")
        if _sha256(data) != guide.sha256:
            raise InvalidDataError("composition guide digest is inconsistent")
        if _png_dimensions(data) != (guide.width, guide.height):
            raise InvalidDataError("composition guide dimensions are inconsistent")
        self._publish(
            self.guide_path(guide.sha256),
            data,
            "composition guide collided with different bytes",
        )

    def read_guide(self, composition: PanelCompositionV1) -> bytes:
        data = self.read_guide_bytes(composition.guide.sha256)
        if _png_dimensions(data) != (composition.guide.width, composition.guide.height):
            raise StorageError("composition guide dimensions are inconsistent")
        return data

    def read_guide_bytes(self, sha256: str) -> bytes:
        key = _key(sha256)
        data = self._read(self.guide_path(key), _MAX_GUIDE_BYTES, "composition guide not found")
        if _sha256(data) != key:
            raise StorageError("composition guide digest does not match its bytes")
        return data

    def publish_approval(self, approval: CompositionApprovalV1) -> None:
        relative = f"{_APPROVALS}/{_key(approval.composition_id)}/{approval.decision_id}.json"
        payload = encode_approval(approval)
        self._publish(
            relative,
            payload,
            "composition approval collided with different bytes",
        )

    def read_approvals(self, composition_id: str) -> tuple[CompositionApprovalV1, ...]:
        key = _key(composition_id)
        directory = self._path(f"{_APPROVALS}/{key}")
        if not directory.exists():
            return ()
        if not directory.is_dir():
            raise StorageError("composition approval store is invalid")
        try:
            entries = sorted(directory.iterdir(), key=lambda item: item.name)
        except OSError:
            raise StorageError("composition approvals could not be read") from None
        if len(entries) > _MAX_APPROVALS:
            raise StorageError("composition approval store exceeds its bound")
        approvals: list[CompositionApprovalV1] = []
        for entry in entries:
            if entry.suffix != ".json" or not entry.name.endswith(".json"):
                continue
            if entry.is_symlink() or not entry.is_file():
                raise StorageError("composition approval is not a regular file")
            try:
                with entry.open("rb") as handle:
                    data = handle.read(_MAX_APPROVAL_BYTES + 1)
            except OSError:
                raise StorageError("composition approval could not be read") from None
            if len(data) > _MAX_APPROVAL_BYTES:
                raise StorageError("composition approval exceeds its bound")
            try:
                approval = decode_approval(data)
            except ValueError:
                raise StorageError("composition approval is corrupt") from None
            if encode_approval(approval) != data:
                raise StorageError("composition approval is not canonical")
            if approval.composition_id != key:
                raise StorageError("composition approval identity is inconsistent")
            approvals.append(approval)
        return tuple(approvals)


__all__ = ["CompositionPlanRepository"]
