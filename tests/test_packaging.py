"""Packaging and offline-guard smoke tests."""

from __future__ import annotations

import importlib.metadata
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import clean_environment
from pytest_socket import SocketBlockedError

import nemu_graph


def test_package_import_and_distribution_version() -> None:
    assert nemu_graph.__name__ == "nemu_graph"
    assert importlib.metadata.version("nemu-graph") == "0.1.0"


def test_package_import_does_not_configure_logging(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            ("import logging, nemu_graph; assert logging.getLogger('nemu_graph').handlers == []"),
        ],
        cwd=tmp_path,
        env=clean_environment(),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_socket_guard_rejects_direct_network_access() -> None:
    with pytest.raises(SocketBlockedError):
        socket.create_connection(("127.0.0.1", 9), timeout=0.05)
