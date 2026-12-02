"""Krita docker for project/page/panel selection and explicit artist actions."""

from __future__ import annotations

try:  # pragma: no cover - only inside Krita
    from krita import DockWidget
    from PyQt5.QtCore import QTimer
    from PyQt5.QtWidgets import (
        QComboBox,
        QFormLayout,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QPlainTextEdit,
        QPushButton,
        QVBoxLayout,
        QWidget,
    )
except ImportError:  # host-free import
    DockWidget = object  # type: ignore
    QTimer = None  # type: ignore
    QComboBox = QFormLayout = QHBoxLayout = QLabel = object  # type: ignore
    QLineEdit = QPlainTextEdit = QPushButton = QVBoxLayout = QWidget = object  # type: ignore

from .client import ApiClient, ClientError, QtTransport
from .controller import NemuController
from .page_workflow import PageWorkflow


class KritaHostAdapter:
    """Public LibKis adapter used only from explicit artist actions."""

    def __init__(self) -> None:
        from . import krita_host

        self._host = krita_host

    def inspect(self, document: object) -> object:
        return self._host.inspect_document(document)

    def write_annotation(self, document: object, data: bytes) -> None:
        self._host.write_annotation(document, data)

    def open(self, path: str) -> object:
        return self._host.open_document(path)

    def select(self, document: object, node_uuid: str) -> str:
        return self._host.select_node(document, node_uuid)

    def add_layer(self, document: object, **kwargs: object) -> str:
        return self._host.add_paint_layer(document, **kwargs)


class NemuGraphDocker(DockWidget):  # type: ignore[misc]
    """One docker owns one connection and invalidates callbacks on view changes."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("nemugraph")
        self.setWindowTitle("NemuGraph")
        self._controller = None
        self._host = None
        self._document = None
        self._working_map = None
        self._pending_draft = None
        self._build()
        self.canvasChanged()

    def _build(self) -> None:
        if QWidget is object:
            return
        root = QWidget()
        layout = QVBoxLayout()
        form = QFormLayout()
        self._port = QLineEdit("8765")
        self._token = QLineEdit()
        self._token.setEchoMode(QLineEdit.Password)
        self._connect = QPushButton("Connect")
        self._connect.clicked.connect(self.connect_to_core)
        form.addRow("Port", self._port)
        form.addRow("Session token", self._token)
        form.addRow("", self._connect)
        layout.addLayout(form)

        selectors = QHBoxLayout()
        self._projects = QComboBox()
        self._pages = QComboBox()
        self._panels = QComboBox()
        self._concepts = QComboBox()
        selectors.addWidget(self._projects)
        selectors.addWidget(self._pages)
        selectors.addWidget(self._panels)
        selectors.addWidget(self._concepts)
        layout.addLayout(selectors)

        self._status = QLabel("Disconnected")
        self._status.setWordWrap(True)
        layout.addWidget(self._status)
        self._log = QPlainTextEdit()
        self._log.setReadOnly(True)
        self._log.setMaximumBlockCount(200)
        layout.addWidget(self._log)

        actions = QHBoxLayout()
        self._refresh = QPushButton("Refresh")
        self._regenerate = QPushButton("Regenerate")
        self._sync = QPushButton("Sync page")
        self._draft = QPushButton("Refresh generated draft")
        self._open = QPushButton("Open Page")
        self._working = QPushButton("Working File")
        self._export = QPushButton("Export")
        self._approve = QPushButton("Approve")
        self._reject = QPushButton("Reject")
        for button in (
            self._refresh,
            self._regenerate,
            self._sync,
            self._draft,
            self._open,
            self._working,
            self._export,
            self._approve,
            self._reject,
        ):
            actions.addWidget(button)
        layout.addLayout(actions)

        self._refresh.clicked.connect(self._reload)
        self._regenerate.clicked.connect(self._regenerate_panel)
        self._sync.clicked.connect(self._sync_page)
        self._draft.clicked.connect(self._refresh_draft)
        self._open.clicked.connect(self._open_page)
        self._working.clicked.connect(self._open_working)
        self._export.clicked.connect(self._export_page)
        self._approve.clicked.connect(lambda: self._decide("approve"))
        self._reject.clicked.connect(lambda: self._decide("reject"))
        root.setLayout(layout)
        self.setWidget(root)
        self._update_actions()

    # -- lifecycle -------------------------------------------------------

    def canvasChanged(self) -> None:
        if self._controller is not None:
            self._controller.teardown()
        self._update_actions()

    def set_host(self, host: object) -> None:
        self._host = host

    def bind_document(self, document: object, working_map: object) -> None:
        self._document = document
        self._working_map = working_map
        self._update_actions()

    def set_pending_draft(self, plan: object) -> None:
        self._pending_draft = plan

    def _adapter(self) -> object:
        if self._host is not None:
            return self._host
        return KritaHostAdapter()

    def _page_row(self) -> object:
        if self._controller is None:
            return None
        state = self._controller.state
        return next(
            (page for page in state.pages if page.get("page_id") == state.selected_page_id),
            None,
        )

    def connect_to_core(self) -> None:
        if QLineEdit is object:
            return
        try:
            port = int(self._port.text())
            token = self._token.text()
            transport = QtTransport()
            client = ApiClient(transport, port=port, token=token)
            self._controller = NemuController(
                client,
                on_change=self._render_state,
                schedule=self._schedule,
            )
            self._controller.connect()
        except (ValueError, ClientError) as error:
            self._show_error(getattr(error, "code", "connect_failed"))

    def _schedule(self, delay_ms: int, callback: object) -> None:
        if QTimer is not None:
            QTimer.singleShot(delay_ms, callback)

    # -- rendering -------------------------------------------------------

    def _render_state(self) -> None:
        if self._controller is None or QLabel is object:
            return
        state = self._controller.state
        suffix = "" if state.last_error is None else f" ({state.last_error})"
        self._status.setText(f"{state.status}{suffix}")
        self._projects.clear()
        for page in state.pages:
            self._pages.addItem(f"Page {page.get('page_number')} {str(page.get('page_id'))[:8]}")
        self._concepts.clear()
        for run in state.concept_runs:
            self._concepts.addItem(f"Concept {str(run.get('run_id'))[:8]} r{run.get('round')}")
        self._update_actions()

    def _update_actions(self) -> None:
        if QPushButton is object:
            return
        enabled = self._controller is not None and self._controller.can_mutate()
        for button in (
            self._regenerate,
            self._sync,
            self._draft,
            self._approve,
            self._reject,
        ):
            button.setEnabled(enabled)
        has_selection = (
            self._controller is not None and self._controller.state.selected_page_id is not None
        )
        for button in (self._open, self._export):
            button.setEnabled(has_selection)
        self._working.setEnabled(has_selection)

    def _show_error(self, code: str) -> None:
        if QLabel is object:
            return
        self._status.setText(f"Error: {code}")

    def _reload(self) -> None:
        if self._controller is None:
            return
        state = self._controller.state
        if state.project_id and state.revision_id:
            self._controller.load_pages(state.project_id, state.revision_id)
            chapter_id = next(
                (
                    page.get("chapter_id")
                    for page in state.pages
                    if page.get("page_id") == state.selected_page_id
                ),
                None,
            )
            if chapter_id:
                self._controller.load_concepts(state.project_id, str(chapter_id))

    # -- explicit artist actions ----------------------------------------

    def _regenerate_panel(self) -> None:
        if self._controller is None:
            return
        state = self._controller.state
        row = self._page_row()
        if row is None or state.selected_panel_id is None or state.project_id is None:
            self._show_error("select_page_and_panel")
            return
        from uuid import uuid4

        command = {
            "kind": "panel_render",
            "command_id": str(uuid4()),
            "expected_head": str(row.get("current_head_revision_id")),
            "chapter_id": str(row.get("chapter_id")),
            "page_id": str(row.get("page_id")),
            "panel_id": str(state.selected_panel_id),
            "preset_id": None,
            "seed": None,
            "parent_draft_id": None,
        }
        try:
            self._controller.reserve(command)
            self._controller.execute(command)
        except Exception as error:
            self._show_error(getattr(error, "code", "regenerate_failed"))

    def _sync_page(self) -> None:
        if self._controller is None or self._document is None or self._working_map is None:
            self._show_error("working_map_unavailable")
            return
        row = self._page_row()
        if row is None:
            self._show_error("select_page_and_panel")
            return
        from uuid import uuid4

        try:
            plan = PageWorkflow(self._adapter(), self._controller).sync_page(
                self._document,
                self._working_map,
                expected_head=str(row.get("current_head_revision_id")),
                current_head=str(row.get("current_head_revision_id")),
                artist_save_id=str(uuid4()),
                previous_artist_save_id=getattr(self._working_map, "artist_save_id", None),
                document_path=str(getattr(self._document, "fileName", lambda: "")()),
                modified=bool(getattr(self._document, "modified", lambda: False)()),
            )
        except Exception as error:
            self._show_error(getattr(error, "code", "sync_failed"))
            return
        if not plan.can_sync:
            first = plan.issues[0].code if plan.issues else "sync_blocked"
            self._show_error(first)
            return
        self._status.setText("sync requested")

    def _refresh_draft(self) -> None:
        if self._controller is None or self._document is None or self._working_map is None:
            self._show_error("working_map_unavailable")
            return
        if self._pending_draft is None:
            self._show_error("select_a_published_variant")
            return
        try:
            updated, plan = PageWorkflow(self._adapter(), self._controller).append_generated_draft(
                self._document,
                self._working_map,
                **self._pending_draft,
            )
        except Exception as error:
            self._show_error(getattr(error, "code", "draft_append_failed"))
            return
        if not plan.can_append:
            self._show_error(plan.issue.code if plan.issue is not None else "draft_blocked")
            return
        self._working_map = updated
        self._pending_draft = None
        self._status.setText("generated draft added as a new hidden layer")

    def _open_page(self) -> None:
        if self._host is None:
            self._show_error("host_unavailable")
            return
        self._show_error("choose_an_export")

    def _open_working(self) -> None:
        if self._document is None or self._working_map is None:
            self._show_error("working_map_unavailable")
            return
        path = str(getattr(self._document, "fileName", lambda: "")())
        if not path:
            self._show_error("save_working_file_first")
            return
        try:
            self._document = self._adapter().open(path)
        except Exception as error:
            self._show_error(getattr(error, "code", "open_failed"))

    def _export_page(self) -> None:
        self._show_error("export_requires_confirmation")

    def _decide(self, action: str) -> None:
        self._show_error("decision_requires_exact_review")


__all__ = ["NemuGraphDocker"]
