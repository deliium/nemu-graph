"""LangGraph project-status workflow."""

from __future__ import annotations

from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from nemu_graph.services.ports import ProjectStore
from nemu_graph.services.projects import ProjectStatus, inspect_project


class ProjectStatusState(TypedDict, total=False):
    status: ProjectStatus


def run_project_status(store: ProjectStore) -> ProjectStatus:
    """Run a minimal, process-local graph that reads project status."""

    def inspect_node(state: ProjectStatusState) -> ProjectStatusState:
        return {"status": inspect_project(store)}

    graph = StateGraph(ProjectStatusState)
    graph.add_node("inspect", inspect_node)
    graph.add_edge(START, "inspect")
    graph.add_edge("inspect", END)
    compiled = graph.compile()
    result = compiled.invoke({})

    status = result.get("status")
    if not isinstance(status, ProjectStatus):
        raise RuntimeError("project status workflow produced no status")
    return status
