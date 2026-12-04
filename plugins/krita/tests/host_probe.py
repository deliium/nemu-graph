"""Scripter- and kritarunner-compatible LibKis probe for Krita 5/6.

Supports Krita 6 (Qt 6/PyQt6) and Krita 5 (Qt 5/PyQt5). Run this file from
Krita's Scripter on a disposable workspace, or copy it to
``~/.local/share/krita/pythonscripts/nemugraph_host_probe.py`` and run:

    kritarunner -s nemugraph_host_probe

It prints a JSON record; it never installs the plugin, writes artist files, or
touches a project.
"""

from __future__ import annotations

import json
import platform
import sys


def _version(module: object, name: str) -> str:
    return str(getattr(module, "__version__", getattr(module, "VERSION", "")))


def main() -> int:
    record = {
        "krita_version": None,
        "python": sys.version,
        "platform": platform.platform(),
        "qt": None,
        "pyqt": None,
        "open_document": False,
        "annotation_round_trip": False,
        "uuid_round_trip": False,
        "selection": False,
        "pixel_round_trip": False,
        "errors": [],
    }
    try:
        from krita import Krita  # type: ignore

        record["krita_version"] = str(Krita.instance().version())
    except Exception as error:
        record["errors"].append(f"krita_import:{type(error).__name__}")
        print(json.dumps(record, sort_keys=True))
        return 1
    try:  # Krita 6 / Qt 6
        from PyQt6.QtCore import (  # type: ignore
            PYQT_VERSION_STR,
            QT_VERSION_STR,
            QByteArray,
        )

        record["qt"] = QT_VERSION_STR
        record["pyqt"] = PYQT_VERSION_STR
    except ImportError:
        try:  # Krita 5 / Qt 5
            from PyQt5.QtCore import (  # type: ignore[no-redef]
                PYQT_VERSION_STR,
                QT_VERSION_STR,
                QByteArray,
            )

            record["qt"] = QT_VERSION_STR
            record["pyqt"] = PYQT_VERSION_STR
        except ImportError:
            QByteArray = None  # type: ignore
            record["errors"].append("pyqt_import")
    try:
        document = Krita.instance().createDocument(
            64, 64, "nemugraph-probe", "RGBA", "U8", "", 72.0
        )
        record["open_document"] = document is not None
        if document is not None:
            document.setAnnotation(
                "nemugraph-working-map-v1",
                "probe",
                QByteArray(b"probe-annotation"),
            )
            record["annotation_round_trip"] = (
                bytes(document.annotation("nemugraph-working-map-v1")) == b"probe-annotation"
            )
            layer = document.createNode("probe", "paintlayer")
            document.rootNode().addChildNode(layer, None)
            identifier = layer.uniqueId().toString()
            record["uuid_round_trip"] = (
                document.nodeByUniqueID(layer.uniqueId()).uniqueId().toString() == identifier
            )
            pixels = bytes([0, 0, 255, 255]) * (64 * 64)
            layer.setPixelData(pixels, 0, 0, 64, 64)
            readback = layer.pixelData(0, 0, 64, 64)
            record["pixel_round_trip"] = bool(readback) and len(readback) == len(pixels)
            document.close()
    except Exception as error:
        record["errors"].append(f"probe:{type(error).__name__}")
    print(json.dumps(record, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
