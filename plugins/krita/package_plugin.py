"""Create a deterministic, installer-ready Krita plugin zip.

This is a Core/developer packaging tool. It never installs into a user's Krita
Resources directory and never bundles the Core wheel or a Python environment.
"""

from __future__ import annotations

import argparse
import json
import zipfile
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent
MODULE = "nemugraph"
DESKTOP = "nemugraph.desktop"
_FIXED_TIME = (1980, 1, 1, 0, 0, 0)


def _members() -> list[tuple[str, bytes]]:
    files: list[tuple[str, bytes]] = []
    desktop = PLUGIN_ROOT / DESKTOP
    if not desktop.is_file():
        raise SystemExit("plugin desktop metadata is missing")
    files.append((DESKTOP, desktop.read_bytes()))
    module_root = PLUGIN_ROOT / MODULE
    for path in sorted(module_root.rglob("*.py")):
        if "__pycache__" in path.parts or "tests" in path.parts:
            continue
        relative = path.relative_to(PLUGIN_ROOT).as_posix()
        files.append((relative, path.read_bytes()))
    if not any(name.startswith(MODULE + "/") for name, _ in files):
        raise SystemExit("plugin module is empty")
    return sorted(files, key=lambda item: item[0])


def build(output: Path) -> dict[str, object]:
    output = output.expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    files = _members()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in files:
            if name.startswith("/") or ".." in name.split("/"):
                raise SystemExit("plugin member name is unsafe")
            info = zipfile.ZipInfo(name, date_time=_FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, data)
    return {
        "output": str(output),
        "members": [name for name, _ in files],
        "bytes": output.stat().st_size,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args(argv)
    summary = build(arguments.output)
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
