"""Thin wrapper around public LibKis operations used by the docker.

All pixel and document mutations stay on the Krita UI thread. Host-free tests
import this module without a real ``krita`` package; only explicit host calls
raise ``HostError``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, List, Optional, Tuple

try:  # pragma: no cover - exercised only inside Krita
    import krita  # type: ignore

    try:  # Krita 6 / Qt 6
        from PyQt6.QtCore import QByteArray, QUuid  # type: ignore
    except ImportError:  # Krita 5 / Qt 5
        from PyQt5.QtCore import QByteArray, QUuid  # type: ignore
except ImportError:  # pragma: no cover - host-free import path
    krita = None  # type: ignore
    QByteArray = None  # type: ignore
    QUuid = None  # type: ignore


class HostError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class HostNodeInfo:
    uuid: str
    name: str
    kind: str
    parent_uuid: Optional[str]
    visible: bool


@dataclass(frozen=True)
class HostDocumentInfo:
    path: str
    modified: bool
    width: int
    height: int
    nodes: Tuple[HostNodeInfo, ...]


def _require_host() -> None:
    if krita is None:
        raise HostError("host_unavailable", "Krita LibKis is not available")


def _node_kind(node: Any) -> str:
    try:
        return "group" if node.type() == "grouplayer" else "layer"
    except Exception:
        return "layer"


def inspect_document(document: Any) -> HostDocumentInfo:
    _require_host()
    nodes: List[HostNodeInfo] = []

    def walk(node: Any, parent_uuid: Optional[str]) -> None:
        for child in node.childNodes():
            identifier = child.uniqueId().toString()
            entry = HostNodeInfo(
                uuid=identifier,
                name=child.name(),
                kind=_node_kind(child),
                parent_uuid=parent_uuid,
                visible=bool(child.visible()),
            )
            nodes.append(entry)
            if entry.kind == "group":
                walk(child, identifier)

    walk(document.rootNode(), None)
    return HostDocumentInfo(
        path=str(document.fileName() or ""),
        modified=bool(document.modified()),
        width=int(document.width()),
        height=int(document.height()),
        nodes=tuple(nodes),
    )


def open_document(path: str) -> Any:
    _require_host()
    document = krita.Krita.instance().openDocument(path)
    if document is None:
        raise HostError("open_failed", "Krita could not open the document")
    window = krita.Krita.instance().activeWindow()
    if window is not None:
        window.addView(document)
    return document


def active_document() -> Any:
    _require_host()
    app = krita.Krita.instance()
    window = app.activeWindow() if app is not None else None
    if window is None:
        return None
    view = window.activeView()
    return None if view is None else view.document()


def save_new(document: Any, path: str) -> bool:
    _require_host()
    try:
        return bool(document.saveAs(path))
    except Exception:
        raise HostError("save_failed", "Krita could not save the working document") from None


def write_annotation(document: Any, data: bytes) -> None:
    _require_host()
    if QByteArray is None:
        raise HostError("host_unavailable", "Qt byte arrays are unavailable")
    document.setAnnotation(
        "nemugraph-working-map-v1",
        "NemuGraph working map",
        QByteArray(data),
    )


def read_annotation(document: Any) -> bytes:
    _require_host()
    value = document.annotation("nemugraph-working-map-v1")
    if value is None:
        return b""
    try:
        return bytes(value)
    except TypeError:
        return bytes(value.data())


def select_node(document: Any, node_uuid: str) -> str:
    _require_host()
    if QUuid is None:
        raise HostError("host_unavailable", "Qt UUID support is unavailable")
    node = document.nodeByUniqueID(QUuid(node_uuid))
    if node is None:
        raise HostError("node_missing", "the selected working layer no longer exists")
    document.setActiveNode(node)
    active = document.activeNode()
    if active is None or active.uniqueId().toString() != node_uuid:
        raise HostError("selection_failed", "Krita did not activate the requested layer")
    return node_uuid


def decode_png_to_rgba(data: bytes) -> Tuple[int, int, bytes]:
    _require_host()
    try:  # Krita 6 / Qt 6
        from PyQt6.QtGui import QImage  # type: ignore

        qt6 = True
    except ImportError:
        try:  # Krita 5 / Qt 5
            from PyQt5.QtGui import QImage  # type: ignore[no-redef]

            qt6 = False
        except ImportError:
            raise HostError("host_unavailable", "Qt image support is unavailable") from None
    image = QImage()
    if not image.loadFromData(data):
        raise HostError("invalid_layer_png", "the layer image could not be decoded")
    target_format = QImage.Format.Format_RGBA8888 if qt6 else QImage.Format_RGBA8888
    converted = image.convertToFormat(target_format)
    width = converted.width()
    height = converted.height()
    if width <= 0 or height <= 0 or width * height > 4096 * 4096:
        raise HostError("invalid_layer_png", "the layer image dimensions are invalid")
    pointer = converted.constBits()
    pointer.setsize(converted.sizeInBytes() if qt6 else converted.byteCount())
    return width, height, bytes(pointer)


def add_group(document: Any, *, name: str, above_uuid: Optional[str] = None) -> str:
    _require_host()
    if QUuid is None:
        raise HostError("host_unavailable", "Qt UUID support is unavailable")
    root = document.rootNode()
    group = document.createNode(name, "grouplayer")
    if group is None:
        raise HostError("group_create_failed", "Krita could not create a group layer")
    above = None
    if above_uuid is not None:
        above = document.nodeByUniqueID(QUuid(above_uuid))
    root.addChildNode(group, above)
    document.refreshProjection()
    return group.uniqueId().toString()


def add_paint_layer(
    document: Any,
    *,
    name: str,
    group_uuid: str,
    x: int,
    y: int,
    width: int,
    height: int,
    pixels_bgra: bytes,
) -> str:
    _require_host()
    if QUuid is None:
        raise HostError("host_unavailable", "Qt UUID support is unavailable")
    if document.colorModel() != "RGBA" or document.colorDepth() != "U8":
        raise HostError("unsupported_colorspace", "the working document must be RGBA/U8")
    group = document.nodeByUniqueID(QUuid(group_uuid))
    if group is None or group.type() != "grouplayer":
        raise HostError("group_missing", "the generated-drafts group is missing")
    node = document.createNode(name, "paintlayer")
    if node is None:
        raise HostError("layer_create_failed", "Krita could not create a paint layer")
    group.addChildNode(node, None)
    try:
        node.setVisible(False)
        node.setPixelData(pixels_bgra, x, y, width, height)
        readback = node.pixelData(x, y, width, height)
    except Exception:
        try:
            document.removeNode(node)
        except Exception:
            pass
        raise HostError("pixel_write_failed", "Krita could not write the generated draft") from None
    if readback is None or len(readback) != len(pixels_bgra):
        try:
            document.removeNode(node)
        except Exception:
            pass
        raise HostError("pixel_readback_failed", "Krita pixel readback did not match")
    try:
        if bytes(readback) != pixels_bgra:
            raise HostError("pixel_readback_failed", "Krita pixel readback did not match")
    except TypeError:
        pass
    document.refreshProjection()
    return node.uniqueId().toString()


def remove_node(document: Any, node_uuid: str) -> None:
    _require_host()
    if QUuid is None:
        raise HostError("host_unavailable", "Qt UUID support is unavailable")
    node = document.nodeByUniqueID(QUuid(node_uuid))
    if node is not None:
        document.removeNode(node)


def canvas_size(document: Any) -> Tuple[int, int]:
    _require_host()
    return int(document.width()), int(document.height())


def export_png(document: Any, path: str) -> None:
    """Export the document to a private PNG using explicit RGBA/sRGB settings."""

    _require_host()
    try:
        from krita import InfoObject  # type: ignore
    except ImportError:
        raise HostError("host_unavailable", "Krita image info is unavailable") from None
    info = InfoObject()
    for key, value in (("alpha", True), ("compression", 6), ("sRGB", True)):
        try:
            info.setProperty(key, value)
        except Exception:
            pass
    try:
        document.exportImage(path, info)
    except Exception:
        raise HostError("export_failed", "Krita could not export the document") from None


__all__ = [
    "HostDocumentInfo",
    "HostError",
    "HostNodeInfo",
    "add_group",
    "add_paint_layer",
    "canvas_size",
    "decode_png_to_rgba",
    "export_png",
    "inspect_document",
    "open_document",
    "read_annotation",
    "remove_node",
    "save_new",
    "select_node",
    "write_annotation",
]
