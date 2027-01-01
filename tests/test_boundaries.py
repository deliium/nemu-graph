"""Import-boundary and reserved-package regression tests."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "nemu_graph"
RESERVED = ("layout", "composition", "export", "transport")

ALLOWED: dict[str, set[str]] = {
    "domain": set(),
    "generation": {"domain"},
    "services": {"domain", "generation", "scene_sketch"},
    "repositories": {"domain", "services.ports", "services.workflow_effects"},
    "workflows": {"domain", "services"},
    "layout": {"domain"},
    "scene_sketch": {"domain"},
    "composition": {"domain", "layout"},
    "export": {"domain", "composition"},
    "integrations": {"domain", "generation", "services.ports", "settings"},
    "transport": {
        "settings",
        "domain",
        "generation",
        "services",
        "workflows",
        "repositories",
        "integrations",
        "layout",
        "composition",
        "export",
        "scene_sketch",
    },
    "cli": {"settings", "transport"},
    "__main__": {"cli"},
    "settings": {"errors"},
    "logging": set(),
    "errors": set(),
}


def _boundary(module: str) -> str | None:
    parts = module.split(".")
    if not parts or parts[0] != "nemu_graph":
        return None
    if len(parts) == 1:
        return "root"
    if parts[1] in {"errors", "logging"}:
        return "shared"
    return parts[1]


def _file_boundary(path: Path) -> str:
    relative = path.relative_to(SRC).with_suffix("")
    parts = relative.parts
    if len(parts) == 1:
        if parts[0] == "__init__":
            return "root"
        return parts[0]
    return parts[0]


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package = path.relative_to(SRC.parent).with_suffix("").parts[:-1]
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = list(package)
                for _ in range(node.level - 1):
                    base = base[:-1]
                if node.module:
                    base.append(node.module)
                modules.append(".".join(base))
            elif node.module:
                modules.append(node.module)
    return modules


def _allowed(boundary: str, imported_module: str, imported_boundary: str) -> bool:
    if imported_boundary in {"root", "shared"}:
        return True
    if imported_boundary == boundary:
        return True
    for allowed in ALLOWED.get(boundary, set()):
        prefix = f"nemu_graph.{allowed}"
        if imported_module == prefix or imported_module.startswith(f"{prefix}."):
            return True
    return False


def _project_files() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


def test_every_project_import_follows_the_boundary_table() -> None:
    violations: list[str] = []
    for path in _project_files():
        boundary = _file_boundary(path)
        for module in _imports(path):
            imported_boundary = _boundary(module)
            if imported_boundary is None:
                continue
            if not _allowed(boundary, module, imported_boundary):
                violations.append(f"{path.relative_to(SRC)} ({boundary}) imports {module}")

    assert violations == []


def test_core_never_imports_krita_or_qt() -> None:
    forbidden: list[str] = []
    for path in _project_files():
        for module in _imports(path):
            root = module.split(".")[0].lower()
            if root.startswith(("krita", "pyqt", "pyside")):
                forbidden.append(f"{path.relative_to(SRC)} imports {module}")

    assert forbidden == []


@pytest.mark.parametrize("boundary", ["domain", "repositories", "workflows", "services"])
def test_inner_layers_never_import_concrete_providers(boundary: str) -> None:
    violations: list[str] = []
    for path in _project_files():
        if _file_boundary(path) != boundary:
            continue
        for module in _imports(path):
            if module == "nemu_graph.integrations" or module.startswith("nemu_graph.integrations."):
                violations.append(f"{path.relative_to(SRC)} imports {module}")

    assert violations == []


@pytest.mark.parametrize("package", RESERVED)
def test_reserved_packages_are_docstring_only(package: str) -> None:
    init = SRC / package / "__init__.py"
    assert init.is_file()

    tree = ast.parse(init.read_text(encoding="utf-8"))
    assert len(tree.body) == 1
    statement = tree.body[0]
    assert isinstance(statement, ast.Expr)
    assert isinstance(statement.value, ast.Constant)
    assert isinstance(statement.value.value, str)
