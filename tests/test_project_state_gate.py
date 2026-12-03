"""Project-state write gate used by accepted panel exports."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import mvp_support
import pytest

from nemu_graph.errors import WorkflowBusyError
from nemu_graph.repositories.project_state_gate import project_state_write_gate
from nemu_graph.repositories.workspace import Workspace


def test_project_state_gate_commits_a_short_mutation(tmp_path: Path) -> None:
    root = tmp_path / "project"
    mvp_support.init_project(root)
    with project_state_write_gate(Workspace(root)):
        pass


def test_busy_project_state_maps_to_workflow_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / ".nemu").mkdir()
    (root / ".nemu" / "state.sqlite3").write_bytes(b"")

    def locked(*args, **kwargs):
        del args, kwargs
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(sqlite3, "connect", locked)
    with pytest.raises(WorkflowBusyError):
        with project_state_write_gate(Workspace(root)):
            pass
