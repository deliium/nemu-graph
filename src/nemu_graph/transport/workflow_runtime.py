"""Dependency assembly for the durable chapter workflow runtime.

This is the only module that combines repository sessions, the official saver,
the published-revision reader, and offline stub producers.
"""

from __future__ import annotations

import logging
from contextlib import AbstractContextManager
from pathlib import Path
from typing import cast

from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.services.workflow_effects import WorkflowSessionPort
from nemu_graph.services.workflow_runs import (
    ApprovalResume,
    ContinueRun,
    StartWorkflow,
    WorkflowRunService,
    WorkflowStatus,
)
from nemu_graph.workflows.checkpoints import make_checkpointer
from nemu_graph.workflows.workflow_nodes import default_stub_producers
from nemu_graph.workflows.workflow_runtime import (
    LangGraphWorkflowRunService,
    WorkflowRuntime,
)

_LOGGER = logging.getLogger("nemu_graph.transport.workflow_runtime")


def open_workflow_service(project_root: Path) -> WorkflowRunService:
    """Assemble one project-scoped workflow service with offline stubs."""

    workspace = Workspace(project_root)
    repository = WorkflowRuntimeRepository(
        workspace.root,
        checkpointer_factory=make_checkpointer,
    )

    def open_reader() -> SQLiteProjectStore:
        return SQLiteProjectStore.open_existing(
            workspace,
            FilesystemArtifactStore(workspace),
        )

    runtime = WorkflowRuntime(
        open_session=lambda *, initialize: cast(
            AbstractContextManager[WorkflowSessionPort],
            repository.open(initialize=initialize),
        ),
        open_reader=open_reader,
        producers=default_stub_producers(),
    )
    _LOGGER.debug(
        "workflow service assembled",
        extra={"event": "workflow_service_assembled", "operation": "assemble"},
    )
    return LangGraphWorkflowRunService(runtime)


__all__ = [
    "ApprovalResume",
    "ContinueRun",
    "StartWorkflow",
    "WorkflowStatus",
    "open_workflow_service",
]
