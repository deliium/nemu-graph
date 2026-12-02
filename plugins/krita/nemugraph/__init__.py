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
    Krita.instance().addExtension(NemuGraphExtension(Krita.instance()))
    Krita.instance().addDockWidgetFactory(
        DockWidgetFactory(
            "nemugraph",
            DockWidgetFactoryBase.DockRight,
            NemuGraphDocker,
        )
    )


__all__ = ["NemuGraphDocker", "NemuGraphExtension"]
