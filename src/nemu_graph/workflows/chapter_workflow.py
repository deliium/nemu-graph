"""Guarded StateGraph definition for one chapter run.

LangGraph exclusively decides scheduling. The graph definition receives an
injected dependency bundle; it never imports storage, provider, or renderer
implementations.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Hashable
from typing import Any, cast

from langgraph.graph import END, START, StateGraph

from nemu_graph.errors import WorkflowInterruptedError
from nemu_graph.services.workflow_runs import STAGES, Stage
from nemu_graph.workflows.workflow_nodes import StageDeps, StageNodes
from nemu_graph.workflows.workflow_state import WorkflowState

_LOGGER = logging.getLogger("nemu_graph.workflows.chapter_workflow")

Route = Callable[[WorkflowState], str]


def _stage_status(state: WorkflowState, stage: Stage) -> str:
    statuses = state.get("stage_statuses", {})
    return statuses.get(stage, "pending")


def _guarded(route: Route) -> Route:
    """Sanitize unexpected route-predicate failures before LangGraph sees them."""

    def guarded(state: WorkflowState) -> str:
        try:
            return route(state)
        except Exception:
            _LOGGER.error(
                "workflow transition interrupted",
                extra={"event": "workflow_transition_interrupted"},
            )
            raise WorkflowInterruptedError() from None

    return guarded


def _simple_route(stage: Stage, next_stage: str) -> Route:
    def route(state: WorkflowState) -> str:
        status = _stage_status(state, stage)
        if status == "retry_pending":
            return stage
        if status in ("failed", "rejected") or state.get("outcome") == "failed":
            return END
        return next_stage

    return route


def _narrative_plan_route(state: WorkflowState) -> str:
    status = _stage_status(state, "narrative_plan")
    if status == "retry_pending":
        return "narrative_plan"
    if status in ("failed", "rejected") or state.get("outcome") == "failed":
        return END
    return END


def _concept_route(state: WorkflowState) -> str:
    status = _stage_status(state, "concept")
    if status == "retry_pending":
        return "concept"
    if status in ("failed", "rejected") or state.get("outcome") == "failed":
        return END
    return "concept_approval" if state.get("require_concept_approval") else "direction"


def _continuity_route(state: WorkflowState) -> str:
    status = _stage_status(state, "continuity")
    if status == "retry_pending":
        return "continuity"
    if status in ("failed", "rejected") or state.get("outcome") == "failed":
        return END
    return "concept" if state.get("develop_concept") else "direction"


def _continuity_recipe_route(state: WorkflowState) -> str:
    status = _stage_status(state, "continuity")
    if status == "retry_pending":
        return "continuity"
    return END


def _direction_recipe_route(state: WorkflowState) -> str:
    status = _stage_status(state, "direction")
    if status == "retry_pending":
        return "direction"
    return END


def _approval_route(state: WorkflowState) -> str:
    status = _stage_status(state, "concept_approval")
    if status == "retry_pending":
        return "concept_approval"
    if status in ("failed", "rejected") or state.get("outcome") == "rejected":
        return END
    # Only a committed approval may advance; pending/skipped fail closed.
    return "direction" if status == "done" else END


def _layout_route(state: WorkflowState) -> str:
    status = _stage_status(state, "layout")
    if status == "retry_pending":
        return "layout"
    if status in ("failed", "rejected") or state.get("outcome") == "failed":
        return END
    return "render" if state.get("mode") == "comfyui" else "compose"


def _export_route(state: WorkflowState) -> str:
    status = _stage_status(state, "export")
    if status == "retry_pending":
        return "export"
    if status in ("failed", "rejected") or state.get("outcome") == "failed":
        return END
    return END


# Destination maps stay explicit so conditional branches are inspectable.
_ROUTE_MAPS: dict[str, dict[Hashable, str]] = {
    "load": {
        "load": "load",
        "script_parse": "script_parse",
        "continuity": "continuity",
        "direction": "direction",
        END: END,
    },
    "script_parse": {
        "script_parse": "script_parse",
        "narrative_plan": "narrative_plan",
        END: END,
    },
    "narrative_plan": {
        "narrative_plan": "narrative_plan",
        "continuity": "continuity",
        END: END,
    },
    "continuity": {
        "continuity": "continuity",
        "concept": "concept",
        "direction": "direction",
        END: END,
    },
    "concept": {
        "concept": "concept",
        "concept_approval": "concept_approval",
        "direction": "direction",
        END: END,
    },
    "concept_approval": {
        "concept_approval": "concept_approval",
        "direction": "direction",
        END: END,
    },
    "direction": {"direction": "direction", "layout": "layout", END: END},
    "layout": {
        "layout": "layout",
        "render": "render",
        "compose": "compose",
        END: END,
    },
    "render": {"render": "render", "compose": "compose", END: END},
    "compose": {"compose": "compose", "review": "review", END: END},
    "review": {"review": "review", "export": "export", END: END},
    "export": {"export": "export", END: END},
}


def build_chapter_graph(deps: StageDeps, checkpointer: object) -> object:
    """Compile the complete guarded stub graph for one registered run."""

    nodes = StageNodes(deps)
    graph = StateGraph(WorkflowState)
    for stage in STAGES:
        graph.add_node(cast(str, stage), cast(Any, nodes.node(stage)))

    graph.add_edge(START, "load")

    visual_continuity = deps.request.generation_mode == "visual-continuity"
    panel_direction = deps.request.generation_mode == "panel-direction"
    routes: dict[str, Route] = {
        "load": _simple_route(
            "load",
            "continuity"
            if visual_continuity
            else ("direction" if panel_direction else "script_parse"),
        ),
        "script_parse": _simple_route("script_parse", "narrative_plan"),
        "narrative_plan": (
            _guarded(_narrative_plan_route)
            if deps.request.generation_mode == "story-plan"
            else _simple_route("narrative_plan", "continuity")
        ),
        "continuity": _guarded(
            _continuity_recipe_route if visual_continuity else _continuity_route
        ),
        "concept": _guarded(_concept_route),
        "concept_approval": _guarded(_approval_route),
        "direction": (
            _guarded(_direction_recipe_route)
            if panel_direction
            else _simple_route("direction", "layout")
        ),
        "layout": _guarded(_layout_route),
        "render": _simple_route("render", "compose"),
        "compose": _simple_route("compose", "review"),
        "review": _simple_route("review", "export"),
        "export": _guarded(_export_route),
    }
    for stage in STAGES:
        graph.add_conditional_edges(
            cast(str, stage), cast(Any, _guarded(routes[stage])), _ROUTE_MAPS[stage]
        )

    return graph.compile(checkpointer=checkpointer)  # type: ignore[arg-type]


__all__ = ["build_chapter_graph"]
