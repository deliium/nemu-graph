"""Krita extension that exposes an explicit NemuGraph action per window."""

from __future__ import annotations

try:  # pragma: no cover - only inside Krita
    from krita import Extension, Krita
except ImportError:  # host-free import
    Krita = None  # type: ignore
    Extension = object  # type: ignore

try:  # Krita 6 / Qt 6
    from PyQt6.QtGui import QAction
except ImportError:
    try:  # Krita 5 / Qt 5
        from PyQt5.QtWidgets import QAction  # type: ignore[no-redef]
    except ImportError:  # host-free import
        QAction = None  # type: ignore


class NemuGraphExtension(Extension):  # type: ignore[misc]
    """Adds a menu action that reveals the NemuGraph docker."""

    def __init__(self, parent: object) -> None:
        super().__init__(parent)
        self._window = None

    def setup(self) -> None:
        return

    def createActions(self, window: object) -> None:
        self._window = window
        if QAction is None or window is None:
            return
        action = QAction("NemuGraph", window)
        action.setObjectName("nemugraph_show_docker")
        action.triggered.connect(self._show_docker)
        window.addAction(action)
        menu = getattr(window, "menuBar", lambda: None)()
        if menu is not None:
            menu.addAction(action)

    def _show_docker(self) -> None:
        if self._window is None:
            return
        docker = self._window.findChild(object, "nemugraph")
        if docker is not None and hasattr(docker, "show"):
            docker.show()
            if hasattr(docker, "raise_"):
                docker.raise_()


__all__ = ["NemuGraphExtension"]
