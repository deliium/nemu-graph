"""NemuGraph Krita plugin entry point.

Registration is skipped only when the host ``krita`` module is absent (offline
tests and packaging checks). A real host import error is never suppressed.
"""

from __future__ import annotations

try:
    from krita import DockWidgetFactory, DockWidgetFactoryBase, Krita
except ImportError:  # host-free import
    DockWidgetFactory = None  # type: ignore
    DockWidgetFactoryBase = None  # type: ignore
    Krita = None  # type: ignore

from .docker import NemuGraphDocker
from .extension import NemuGraphExtension

if Krita is not None:
    dock_position = getattr(DockWidgetFactoryBase, "DockPosition", DockWidgetFactoryBase)
    dock_right = getattr(dock_position, "DockRight", None)
    if dock_right is None:
        dock_right = DockWidgetFactoryBase.DockRight
    Krita.instance().addExtension(NemuGraphExtension(Krita.instance()))
    Krita.instance().addDockWidgetFactory(
        DockWidgetFactory(
            "nemugraph",
            dock_right,
            NemuGraphDocker,
        )
    )


__all__ = ["NemuGraphDocker", "NemuGraphExtension"]
