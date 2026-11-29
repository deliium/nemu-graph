"""Official SQLite saver lifecycle, resume, and history coverage."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import TypedDict

import pytest
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from nemu_graph.workflows.checkpoints import make_checkpointer


class _State(TypedDict, total=False):
    step: int
    decision: str


def _config(thread_id: str) -> dict[str, object]:
    return {
        "configurable": {"thread_id": thread_id, "checkpoint_ns": ""},
        "recursion_limit": 64,
    }


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


def _approval_graph() -> object:
    def first(state: _State) -> _State:
        return {"step": 1}

    def ask(state: _State) -> _State:
        decision = interrupt({"kind": "test_approval"})
        return {"decision": str(decision["decision"])}

    def last(state: _State) -> _State:
        return {"step": 2}

    graph = StateGraph(_State)
    graph.add_node("first", first)
    graph.add_node("ask", ask)
    graph.add_node("last", last)
    graph.add_edge(START, "first")
    graph.add_edge("first", "ask")
    graph.add_edge("ask", "last")
    graph.add_edge("last", END)
    return graph


def test_saver_reopens_and_resumes_a_targeted_interrupt(tmp_path: Path) -> None:
    database = tmp_path / "checkpoints.sqlite3"
    connection = _connect(database)
    saver = make_checkpointer(connection)
    graph = _approval_graph().compile(checkpointer=saver)
    config = _config("thread-a")

    result = graph.invoke({"step": 0}, config, durability="sync")
    assert result["__interrupt__"]

    snapshot = graph.get_state(config)
    assert snapshot.values["step"] == 1
    assert snapshot.next == ("ask",)
    assert len(snapshot.interrupts) == 1
    interrupt_id = snapshot.interrupts[0].id
    assert snapshot.interrupts[0].value == {"kind": "test_approval"}
    connection.close()

    reopened = _connect(database)
    try:
        resumed_graph = _approval_graph().compile(checkpointer=make_checkpointer(reopened))
        again = resumed_graph.get_state(config)
        assert again.interrupts[0].id == interrupt_id
        history = list(resumed_graph.get_state_history(config, limit=2))
        assert len(history) == 2
        assert history[0].next == ("ask",)

        final = resumed_graph.invoke(
            Command(resume={interrupt_id: {"decision": "approve"}}),
            config,
            durability="sync",
        )
        assert final["step"] == 2
        assert final["decision"] == "approve"
    finally:
        reopened.close()


def test_threads_are_isolated(tmp_path: Path) -> None:
    connection = _connect(tmp_path / "checkpoints.sqlite3")
    try:
        graph = _approval_graph().compile(checkpointer=make_checkpointer(connection))
        graph.invoke({"step": 0}, _config("thread-a"), durability="sync")
        other = graph.get_state(_config("thread-b"))
        assert other.values == {}
        assert other.next == ()
        assert other.config["configurable"].get("checkpoint_id") is None
    finally:
        connection.close()


def test_pending_node_recovers_with_explicit_none_continuation(tmp_path: Path) -> None:
    attempts = {"count": 0}

    def flaky(state: _State) -> _State:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("private sentinel text")
        return {"step": 5}

    graph_builder = StateGraph(_State)
    graph_builder.add_node("flaky", flaky)
    graph_builder.add_edge(START, "flaky")
    graph_builder.add_edge("flaky", END)

    connection = _connect(tmp_path / "checkpoints.sqlite3")
    try:
        graph = graph_builder.compile(checkpointer=make_checkpointer(connection))
        config = _config("thread-flaky")
        with pytest.raises(RuntimeError):
            graph.invoke({"step": 0}, config, durability="sync")

        snapshot = graph.get_state(config)
        assert snapshot.next == ("flaky",)
        assert snapshot.values["step"] == 0

        final = graph.invoke(None, config, durability="sync")
        assert final["step"] == 5
        assert attempts["count"] == 2
    finally:
        connection.close()
