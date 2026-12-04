"""Host-independent connection, selection, and job state for the docker."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .client import ApiClient, ClientError

JSON = Dict[str, Any]
Change = Optional[Callable[[], None]]


class ControllerError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class ControllerState:
    status: str = "disconnected"
    epoch: int = 0
    capabilities: Dict[str, Any] = field(default_factory=dict)
    projects: List[JSON] = field(default_factory=list)
    project_id: Optional[str] = None
    revision_id: Optional[str] = None
    pages: List[JSON] = field(default_factory=list)
    panels: List[JSON] = field(default_factory=list)
    next_cursor: Optional[int] = None
    selected_page_id: Optional[str] = None
    selected_panel_id: Optional[str] = None
    concept_runs: List[JSON] = field(default_factory=list)
    selected_concept_run_id: Optional[str] = None
    concept_round: Optional[JSON] = None
    jobs: Dict[str, JSON] = field(default_factory=dict)
    last_error: Optional[str] = None


class NemuController:
    """Pure controller; every network result is epoch-tagged and late-safe."""

    def __init__(
        self,
        client: ApiClient,
        *,
        on_change: Change = None,
        schedule: Optional[Callable[[int, Callable[[], None]], None]] = None,
    ) -> None:
        self._client = client
        self._on_change = on_change
        self._schedule = schedule
        self.state = ControllerState()

    def _changed(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def _guard(
        self, epoch: int, callback: Callable[[Optional[JSON], Optional[ClientError]], None]
    ) -> Callable[[Optional[JSON], Optional[ClientError]], None]:
        def guarded(payload: Optional[JSON], error: Optional[ClientError]) -> None:
            if epoch != self.state.epoch:
                return
            callback(payload, error)

        return guarded

    def connect(self) -> None:
        self.state.epoch += 1
        self.state.status = "negotiating"
        self.state.last_error = None
        epoch = self.state.epoch
        self._client.capabilities(self._guard(epoch, self._on_capabilities))
        self._changed()

    def _on_capabilities(self, payload: Optional[JSON], error: Optional[ClientError]) -> None:
        if error is not None or payload is None:
            self._fail(error)
            return
        api_version = payload.get("api_version")
        extensions = payload.get("extensions")
        if type(api_version) is not int or api_version != 1:
            self.state.status = "unsupported"
            self.state.last_error = "incompatible_api"
            self._changed()
            return
        if not isinstance(extensions, dict) or extensions.get("editor_reads") != 1:
            self.state.status = "unsupported"
            self.state.last_error = "editor_reads_unavailable"
            self._changed()
            return
        self.state.capabilities = payload
        self.state.status = "connected"
        self._changed()
        self._load_projects(self.state.epoch)

    def _load_projects(self, epoch: int) -> None:
        def loaded(payload: Optional[JSON], error: Optional[ClientError]) -> None:
            if error is not None or payload is None:
                self._fail(error)
                return
            rows = payload.get("projects")
            self.state.projects = (
                [item for item in rows if isinstance(item, dict)] if isinstance(rows, list) else []
            )
            visible = {
                str(project.get("project_id"))
                for project in self.state.projects
                if project.get("project_id")
            }
            if self.state.project_id not in visible:
                self.state.project_id = None
                self.state.revision_id = None
                self.state.pages = []
                self.state.panels = []
                self.state.selected_page_id = None
                self.state.selected_panel_id = None
                self.state.concept_round = None
            self._changed()
            if self.state.project_id is None and self.state.projects:
                first = self.state.projects[0].get("project_id")
                if isinstance(first, str):
                    self.select_project(first)
            elif self.state.project_id is not None:
                project = next(
                    (
                        item
                        for item in self.state.projects
                        if str(item.get("project_id")) == self.state.project_id
                    ),
                    None,
                )
                head = None if project is None else project.get("head_revision_id")
                if isinstance(head, str):
                    self.load_pages(self.state.project_id, head)

        self._client.projects(self._guard(epoch, loaded))

    def load_projects(self) -> None:
        if self.state.status != "connected":
            raise ControllerError("not_connected", "connection is not ready")
        self._load_projects(self.state.epoch)

    def select_project(self, project_id: str) -> None:
        project = next(
            (item for item in self.state.projects if str(item.get("project_id")) == project_id),
            None,
        )
        if project is None:
            raise ControllerError("project_not_found", "the selected project is unavailable")
        head = project.get("head_revision_id")
        if not isinstance(head, str):
            raise ControllerError("revision_not_found", "the project has no published head")
        self.state.project_id = project_id
        self.state.revision_id = head
        self.state.pages = []
        self.state.panels = []
        self.state.selected_page_id = None
        self.state.selected_panel_id = None
        self.state.concept_round = None
        self._changed()
        self.load_pages(project_id, head)

    def _fail(self, error: Optional[ClientError]) -> None:
        self.state.status = "disconnected"
        self.state.last_error = None if error is None else error.code
        self._changed()

    def can_mutate(self) -> bool:
        extensions = self.state.capabilities.get("extensions", {})
        return (
            self.state.status == "connected"
            and isinstance(extensions, dict)
            and extensions.get("editor_commands") == 1
        )

    def load_pages(
        self,
        project_id: str,
        revision_id: str,
        *,
        offset: int = 0,
        limit: int = 100,
    ) -> None:
        if self.state.status != "connected":
            raise ControllerError("not_connected", "connection is not ready")
        self.state.project_id = project_id
        self.state.revision_id = revision_id
        self.state.pages = []
        self.state.next_cursor = None
        epoch = self.state.epoch
        self._request_pages(epoch, offset, limit)

    def _request_pages(self, epoch: int, offset: int, limit: int) -> None:
        def loaded(payload: Optional[JSON], error: Optional[ClientError]) -> None:
            if error is not None or payload is None:
                self._fail(error)
                return
            rows = payload.get("pages")
            if not isinstance(rows, list):
                self._fail(ClientError("invalid_response", "page list is invalid"))
                return
            self.state.pages.extend(item for item in rows if isinstance(item, dict))
            cursor = payload.get("next_cursor")
            self.state.next_cursor = cursor if isinstance(cursor, int) else None
            self._changed()
            if self.state.next_cursor is not None:
                self._request_pages(epoch, self.state.next_cursor, limit)

        assert self.state.project_id is not None
        assert self.state.revision_id is not None
        self._client.pages(
            self.state.project_id,
            self.state.revision_id,
            self._guard(epoch, loaded),
            offset=offset,
            limit=limit,
        )

    def select_page(self, page_id: str) -> None:
        self.state.selected_page_id = page_id
        self.state.selected_panel_id = None
        self.state.panels = []
        self.state.concept_round = None
        self._changed()
        if self.state.project_id is not None and self.state.revision_id is not None:
            self.load_panels(self.state.project_id, self.state.revision_id, page_id)

    def load_panels(self, project_id: str, revision_id: str, page_id: str) -> None:
        if self.state.status != "connected":
            raise ControllerError("not_connected", "connection is not ready")
        epoch = self.state.epoch

        def loaded(payload: Optional[JSON], error: Optional[ClientError]) -> None:
            if error is not None or payload is None:
                self._fail(error)
                return
            rows = payload.get("panels")
            self.state.panels = (
                [item for item in rows if isinstance(item, dict)] if isinstance(rows, list) else []
            )
            visible = {
                str(panel.get("panel_id")) for panel in self.state.panels if panel.get("panel_id")
            }
            if self.state.selected_panel_id not in visible:
                self.state.selected_panel_id = None
                if self.state.panels:
                    first = self.state.panels[0].get("panel_id")
                    if isinstance(first, str):
                        self.state.selected_panel_id = first
            self._changed()

        self._client.panels(project_id, revision_id, page_id, self._guard(epoch, loaded))

    def load_concepts(self, project_id: str, chapter_id: str) -> None:
        if self.state.status != "connected":
            raise ControllerError("not_connected", "connection is not ready")
        epoch = self.state.epoch

        def loaded(payload: Optional[JSON], error: Optional[ClientError]) -> None:
            if error is not None or payload is None:
                self._fail(error)
                return
            runs = payload.get("runs")
            if isinstance(runs, list):
                self.state.concept_runs = [item for item in runs if isinstance(item, dict)]
            self._changed()

        self._client.concept_runs(project_id, chapter_id, self._guard(epoch, loaded))

    def select_concept_run(self, run_id: str) -> None:
        self.state.selected_concept_run_id = run_id
        self.state.concept_round = None
        self._changed()
        run = next(
            (item for item in self.state.concept_runs if str(item.get("run_id")) == run_id),
            None,
        )
        if run is None or self.state.project_id is None:
            return
        round_number = run.get("round")
        if not isinstance(round_number, int):
            round_number = 0
        self.load_concept_round(self.state.project_id, run_id, round_number)

    def load_concept_round(self, project_id: str, run_id: str, round_number: int) -> None:
        if self.state.status != "connected":
            raise ControllerError("not_connected", "connection is not ready")
        epoch = self.state.epoch

        def loaded(payload: Optional[JSON], error: Optional[ClientError]) -> None:
            if self.state.project_id != project_id or self.state.selected_concept_run_id != run_id:
                return
            if error is not None or payload is None:
                self._fail(error)
                return
            self.state.concept_round = payload
            self._changed()

        self._client.concept_round(project_id, run_id, round_number, self._guard(epoch, loaded))

    def load_job(self, command_id: str) -> None:
        if self.state.project_id is None:
            raise ControllerError("not_connected", "connection is not ready")
        project_id = self.state.project_id
        epoch = self.state.epoch
        self.state.jobs[command_id] = {"phase": "checking", "command_id": command_id}
        self._changed()

        def loaded(payload: Optional[JSON], error: Optional[ClientError]) -> None:
            if epoch != self.state.epoch or project_id != self.state.project_id:
                return
            if error is not None:
                if error.code in {"not_found", "http_404"}:
                    self.state.jobs[command_id] = {
                        "phase": "missing",
                        "command_id": command_id,
                    }
                else:
                    self.state.jobs[command_id] = {
                        "phase": "unreachable",
                        "command_id": command_id,
                        "error_code": error.code,
                    }
                self._changed()
                return
            if payload is None:
                self.state.jobs[command_id] = {
                    "phase": "missing",
                    "command_id": command_id,
                }
                self._changed()
                return
            self.state.jobs[command_id] = payload
            self._changed()
            if payload.get("phase") == "running":
                self._poll(command_id)

        self._client.job_status(project_id, command_id, self._guard(epoch, loaded))

    def select_panel(self, panel_id: str) -> None:
        self.state.selected_panel_id = panel_id
        self._changed()

    def submit(self, command: JSON) -> None:
        """Reserve and execute one command in callback order, deduplicated by ID."""

        if not self.can_mutate():
            raise ControllerError("commands_unavailable", "editor commands are not negotiated")
        command_id = str(command.get("command_id", ""))
        if not command_id:
            raise ControllerError("invalid_command", "command id is required")
        existing = self.state.jobs.get(command_id)
        if isinstance(existing, dict):
            phase = existing.get("phase")
            if phase in {"succeeded", "failed", "conflict"}:
                return
            if phase == "reserved":
                self.execute(command)
                return
            if phase == "running":
                self._poll(command_id)
                return
            if phase == "reserving":
                return
        project_id = self.state.project_id
        if project_id is None:
            raise ControllerError("not_connected", "connection is not ready")
        epoch = self.state.epoch
        self.state.jobs[command_id] = {"phase": "reserving", "command_id": command_id}
        self._changed()

        def reserved(payload: Optional[JSON], error: Optional[ClientError]) -> None:
            if epoch != self.state.epoch or project_id != self.state.project_id:
                return
            if error is not None or payload is None:
                self.state.jobs[command_id] = {
                    "phase": "failed",
                    "command_id": command_id,
                    "error_code": "reserve_failed" if error is None else error.code,
                }
                self._fail(error)
                return
            self.state.jobs[command_id] = payload
            self._changed()
            phase = payload.get("phase")
            if phase == "reserved":
                self.execute(command)
            elif phase == "running":
                self._poll(command_id)

        self._client.reserve_job(project_id, command, self._guard(epoch, reserved))

    def reserve(self, command: JSON) -> None:
        if not self.can_mutate():
            raise ControllerError("commands_unavailable", "editor commands are not negotiated")
        command_id = str(command.get("command_id", ""))
        if not command_id:
            raise ControllerError("invalid_command", "command id is required")
        if command_id in self.state.jobs:
            return
        epoch = self.state.epoch

        def reserved(payload: Optional[JSON], error: Optional[ClientError]) -> None:
            if error is not None or payload is None:
                self._fail(error)
                return
            self.state.jobs[command_id] = payload
            self._changed()

        assert self.state.project_id is not None
        self._client.reserve_job(self.state.project_id, command, self._guard(epoch, reserved))

    def execute(self, command: JSON) -> None:
        if not self.can_mutate():
            raise ControllerError("commands_unavailable", "editor commands are not negotiated")
        command_id = str(command.get("command_id", ""))
        receipt = self.state.jobs.get(command_id)
        if not isinstance(receipt, dict):
            raise ControllerError("not_reserved", "command must be reserved first")
        phase = receipt.get("phase")
        if phase in {"succeeded", "failed", "conflict"}:
            return
        if phase != "reserved":
            raise ControllerError("not_reserved", "command must be reserved first")
        epoch = self.state.epoch

        def executed(payload: Optional[JSON], error: Optional[ClientError]) -> None:
            if error is not None or payload is None:
                self._fail(error)
                return
            self.state.jobs[command_id] = payload
            self._changed()
            if payload.get("phase") in {"reserved", "running"}:
                self._poll(command_id)

        assert self.state.project_id is not None
        self._client.execute_job(self.state.project_id, command, self._guard(epoch, executed))

    def _poll(self, command_id: str) -> None:
        epoch = self.state.epoch

        def polled(payload: Optional[JSON], error: Optional[ClientError]) -> None:
            if error is not None or payload is None:
                return
            self.state.jobs[command_id] = payload
            self._changed()
            if payload.get("phase") in {"reserved", "running"}:
                delay = payload.get("poll_after_ms", 750)
                if self._schedule is not None and isinstance(delay, int):
                    self._schedule(
                        max(100, min(delay, 5000)),
                        lambda: self._poll(command_id),
                    )

        if self.state.project_id is None:
            return
        self._client.job_status(self.state.project_id, command_id, self._guard(epoch, polled))

    def disconnect(self) -> None:
        self.state.epoch += 1
        self.state.status = "disconnected"
        self.state.jobs = {}
        self._changed()

    def reconnect(self) -> None:
        self.state.status = "reconnecting"
        self.connect()

    def teardown(self) -> None:
        self.state.epoch += 1
        self.state.status = "disconnected"
        self.state.capabilities = {}
        self.state.pages = []
        self.state.jobs = {}
        self.state.concept_runs = []
        self.state.selected_concept_run_id = None
        self.state.selected_page_id = None
        self.state.selected_panel_id = None
        self._changed()


__all__ = ["ControllerError", "ControllerState", "NemuController"]
