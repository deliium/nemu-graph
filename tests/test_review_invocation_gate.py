"""Project-scoped review invocation gate tests."""

from __future__ import annotations

from pathlib import Path

from nemu_graph.repositories.review_invocation import review_invocation_gate


def test_gate_creates_and_reuses_the_workspace_file(tmp_path: Path) -> None:
    with review_invocation_gate(tmp_path):
        assert (tmp_path / ".nemu" / "review-invocation.sqlite3").is_file()
    with review_invocation_gate(tmp_path):
        assert (tmp_path / ".nemu" / "review-invocation.sqlite3").is_file()
