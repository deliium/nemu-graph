"""Krita docker for project/page/panel selection and explicit artist actions."""

from __future__ import annotations

from typing import Optional

try:  # pragma: no cover - only inside Krita
    from krita import DockWidget
except ImportError:  # host-free import
    DockWidget = object  # type: ignore

try:  # Krita 6 / Qt 6
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import (
        QComboBox,
        QFileDialog,
        QFormLayout,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QPlainTextEdit,
        QPushButton,
        QVBoxLayout,
        QWidget,
    )
except ImportError:
    try:  # Krita 5 / Qt 5
        from PyQt5.QtCore import QTimer  # type: ignore[no-redef]
        from PyQt5.QtWidgets import (  # type: ignore[no-redef]
            QComboBox,
            QFileDialog,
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
        QTimer = None  # type: ignore
        QComboBox = QFileDialog = QFormLayout = QHBoxLayout = QLabel = object  # type: ignore
        QLineEdit = QPlainTextEdit = QPushButton = QVBoxLayout = QWidget = object  # type: ignore

from .client import ApiClient, ClientError, QtTransport
from .controller import NemuController
from .page_workflow import PageWorkflow
from .workspace_binding import (
    WorkspaceBinding,
    WorkspaceBindingError,
    bind_workspace,
    krita_relative_path,
    krita_save_directory,
    new_krita_save_path,
)


class KritaHostAdapter:
    """Public LibKis adapter used only from explicit artist actions."""

    def __init__(self) -> None:
        from . import krita_host

        self._host = krita_host

    def inspect(self, document: object) -> object:
        return self._host.inspect_document(document)

    def write_annotation(self, document: object, data: bytes) -> None:
        self._host.write_annotation(document, data)

    def read_annotation(self, document: object) -> bytes:
        return self._host.read_annotation(document)

    def open(self, path: str) -> object:
        return self._host.open_document(path)

    def active_document(self) -> object:
        return self._host.active_document()

    def save_new(self, document: object, path: str) -> bool:
        return self._host.save_new(document, path)

    def select(self, document: object, node_uuid: str) -> str:
        return self._host.select_node(document, node_uuid)

    def export_png(self, document: object, path: str) -> None:
        self._host.export_png(document, path)

    def canvas_size(self, document: object) -> object:
        return self._host.canvas_size(document)

    def canvas_width(self, document: object) -> int:
        return self._host.canvas_size(document)[0]

    def canvas_height(self, document: object) -> int:
        return self._host.canvas_size(document)[1]

    def decode_png(self, data: bytes) -> object:
        return self._host.decode_png_to_rgba(data)

    def add_layer(self, document: object, **kwargs: object) -> str:
        return self._host.add_paint_layer(document, **kwargs)

    def add_group(self, document: object, *, name: str, above_uuid: object = None) -> str:
        return self._host.add_group(document, name=name, above_uuid=above_uuid)


class NemuGraphDocker(DockWidget):  # type: ignore[misc]
    """One docker owns one connection and invalidates callbacks on view changes."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("nemugraph")
        self.setWindowTitle("NemuGraph")
        self._controller = None
        self._host = None
        self._client = None
        self._document = None
        self._working_map = None
        self._board = None
        self._working_path = None
        self._workspace_binding: Optional[WorkspaceBinding] = None
        self._pending_draft = None
        self._concept_round = None
        self._export_command_id = None
        self._export_target = None
        self._sync_applied = set()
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
        echo_mode = getattr(QLineEdit, "EchoMode", QLineEdit)
        self._token.setEchoMode(echo_mode.Password)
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

        layer_row = QHBoxLayout()
        self._layers = QComboBox()
        self._select_layer = QPushButton("Select layer")
        self._confirm_layer = QPushButton("Confirm active layer")
        layer_row.addWidget(self._layers)
        layer_row.addWidget(self._select_layer)
        layer_row.addWidget(self._confirm_layer)
        layout.addLayout(layer_row)

        working_row = QHBoxLayout()
        self._working_dir = QLineEdit()
        self._working_dir.setPlaceholderText("Local NemuGraph project workspace root")
        self._select_workspace = QPushButton("Select workspace")
        self._save_working_button = QPushButton("Save As .kra")
        working_row.addWidget(self._working_dir)
        working_row.addWidget(self._select_workspace)
        working_row.addWidget(self._save_working_button)
        layout.addLayout(working_row)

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

        concept_actions = QHBoxLayout()
        self._candidate = QComboBox()
        concept_actions.addWidget(self._candidate)
        self._compare = QPushButton("Compare candidates")
        self._open_concept = QPushButton("Open concept sheet")
        self._reimport = QPushButton("Re-import approved ref")
        self._snapshot = QPushButton("Submit snapshot")
        for button in (self._compare, self._open_concept, self._reimport, self._snapshot):
            concept_actions.addWidget(button)
        layout.addLayout(concept_actions)

        self._refresh.clicked.connect(self._reload)
        self._regenerate.clicked.connect(self._regenerate_panel)
        self._sync.clicked.connect(self._sync_page)
        self._draft.clicked.connect(self._refresh_draft)
        self._open.clicked.connect(self._open_page)
        self._working.clicked.connect(self._open_working)
        self._export.clicked.connect(self._export_page)
        self._approve.clicked.connect(lambda: self._decide("approve"))
        self._reject.clicked.connect(lambda: self._decide("reject"))
        self._select_layer.clicked.connect(self._select_layer_clicked)
        self._confirm_layer.clicked.connect(self._confirm_active_layer)
        self._select_workspace.clicked.connect(self._select_workspace_clicked)
        self._save_working_button.clicked.connect(self._save_working)
        self._compare.clicked.connect(self._compare_candidates)
        self._open_concept.clicked.connect(self._open_concept_sheet)
        self._reimport.clicked.connect(self._reimport_reference)
        self._snapshot.clicked.connect(self._submit_snapshot)
        self._projects.currentIndexChanged.connect(self._project_changed)
        self._pages.currentIndexChanged.connect(self._page_changed)
        self._panels.currentIndexChanged.connect(self._panel_changed)
        self._concepts.currentIndexChanged.connect(self._concept_changed)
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

    def _select_workspace_clicked(self) -> None:
        if QFileDialog is object:
            return
        path = QFileDialog.getExistingDirectory(None, "Select NemuGraph project root")
        if isinstance(path, str) and path:
            self._bind_workspace(path)

    def _bind_workspace(self, path: str) -> None:
        if self._controller is None or self._controller.state.project_id is None:
            self._show_error("connect_before_workspace")
            return
        try:
            binding = bind_workspace(path, self._controller.state.project_id)
        except WorkspaceBindingError as error:
            self._workspace_binding = None
            self._show_error(error.code)
            self._update_actions()
            return
        self._workspace_binding = binding
        self._working_dir.setText(str(binding.root))
        self._status.setText("workspace bound to the selected project")
        self._update_actions()

    def bind_document(self, document: object, working_map: object) -> None:
        self._document = document
        self._working_map = working_map
        pending = getattr(working_map, "pending_command_id", None)
        if (
            isinstance(pending, str)
            and self._controller is not None
            and self._controller.state.project_id is not None
        ):
            try:
                self._controller.load_job(pending)
            except Exception:
                self._show_error("pending_recovery_unavailable")
        self._refresh_layer_choices()
        self._update_actions()

    def set_pending_draft(self, plan: object) -> None:
        self._pending_draft = plan

    def set_concept_round(self, payload: object) -> None:
        self._concept_round = payload
        self._update_actions()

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
            self._workspace_binding = None
            transport = QtTransport()
            client = ApiClient(transport, port=port, token=token)
            self._client = client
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
        job_suffix = ""
        if state.jobs:
            job = list(state.jobs.values())[-1]
            if isinstance(job, dict):
                job_suffix = f" | {job.get('phase')}"
                if job.get("stage"):
                    job_suffix += f" {job.get('stage')}"
                if job.get("error_code"):
                    job_suffix += f" ({job.get('error_code')})"
        self._status.setText(f"{state.status}{suffix}{job_suffix}")
        self._fill_combo(
            self._projects,
            state.projects,
            "project_id",
            lambda item: str(item.get("title") or item.get("project_id")),
            state.project_id,
        )
        self._fill_combo(
            self._pages,
            state.pages,
            "page_id",
            lambda item: f"Page {item.get('page_number')} {str(item.get('page_id'))[:8]}",
            state.selected_page_id,
        )
        self._fill_combo(
            self._panels,
            state.panels,
            "panel_id",
            lambda item: f"Panel {str(item.get('panel_id'))[:8]} {item.get('intent', '')}",
            state.selected_panel_id,
        )
        self._fill_combo(
            self._concepts,
            state.concept_runs,
            "run_id",
            lambda item: f"Concept {str(item.get('run_id'))[:8]} r{item.get('round')}",
            state.selected_concept_run_id,
        )
        candidates = (
            []
            if not isinstance(state.concept_round, dict)
            else state.concept_round.get("candidates", [])
        )
        self._fill_combo(
            self._candidate,
            candidates if isinstance(candidates, list) else [],
            "candidate_id",
            lambda item: f"{item.get('label')} v{item.get('candidate_version')}",
            None,
        )
        self._refresh_layer_choices()
        self._apply_sync_result()
        self._update_actions()
        self._maybe_download_export()

    def _apply_sync_result(self) -> None:
        if self._controller is None or self._working_map is None or self._document is None:
            return
        pending = self._working_map.pending_command_id
        if not isinstance(pending, str) or pending in self._sync_applied:
            return
        job = self._controller.state.jobs.get(pending)
        if not isinstance(job, dict) or job.get("phase") != "succeeded":
            return
        result = job.get("result")
        committed = None if not isinstance(result, dict) else result.get("committed_revision_id")
        artist_revision_id = (
            None if not isinstance(result, dict) else result.get("artist_revision_id")
        )
        if not isinstance(committed, str) or not isinstance(artist_revision_id, str):
            return
        from dataclasses import replace

        self._sync_applied.add(pending)
        self._working_map = replace(
            self._working_map,
            creative_revision_id=committed,
            artist_save_id=artist_revision_id,
            pending_command_id=None,
        )
        self._status.setText("sync committed; reload the new head before rerendering")

    def _pending_sync_unresolved(self) -> bool:
        if self._controller is None or self._working_map is None:
            return False
        pending = self._working_map.pending_command_id
        if not isinstance(pending, str):
            return False
        job = self._controller.state.jobs.get(pending)
        if not isinstance(job, dict):
            return True
        return job.get("phase") not in {
            "succeeded",
            "failed",
            "conflict",
            "missing",
            "reserved",
        }

    @staticmethod
    def _fill_combo(combo, rows, key, label, selected) -> None:
        combo.blockSignals(True)
        combo.clear()
        for item in rows:
            value = item.get(key)
            if isinstance(value, str):
                combo.addItem(label(item), value)
        index = combo.findData(selected) if selected is not None else -1
        if index >= 0:
            combo.setCurrentIndex(index)
        combo.blockSignals(False)

    def _update_actions(self) -> None:
        if QPushButton is object:
            return
        enabled = self._controller is not None and self._controller.can_mutate()
        for button in (
            self._regenerate,
            self._draft,
            self._approve,
            self._reject,
        ):
            button.setEnabled(enabled)
        binding_ready = self._workspace_binding is not None
        self._sync.setEnabled(enabled and binding_ready)
        has_selection = (
            self._controller is not None and self._controller.state.selected_page_id is not None
        )
        for button in (self._open, self._export):
            button.setEnabled(has_selection)
        self._working.setEnabled(has_selection)
        self._save_working_button.setEnabled(self._document is not None and binding_ready)
        self._select_workspace.setEnabled(self._controller is not None)
        self._compare.setEnabled(self._concept_round is not None)
        self._open_concept.setEnabled(self._concept_round is not None)
        self._reimport.setEnabled(self._board is not None)
        self._snapshot.setEnabled(self._board is not None)
        self._select_layer.setEnabled(self._document is not None)
        self._confirm_layer.setEnabled(self._document is not None)

    def _show_error(self, code: str) -> None:
        if QLabel is object:
            return
        self._status.setText(f"Error: {code}")

    @staticmethod
    def _current_data(combo) -> object:
        if QComboBox is object:
            return None
        index = combo.currentIndex()
        if index < 0:
            return None
        return combo.itemData(index)

    def _project_changed(self) -> None:
        if self._controller is None:
            return
        project_id = self._current_data(self._projects)
        if isinstance(project_id, str):
            self._workspace_binding = None
            self._working_dir.clear()
            try:
                self._controller.select_project(project_id)
            except Exception as error:
                self._show_error(getattr(error, "code", "project_failed"))
            self._update_actions()

    def _page_changed(self) -> None:
        if self._controller is None:
            return
        page_id = self._current_data(self._pages)
        if not isinstance(page_id, str):
            return
        self._controller.select_page(page_id)
        state = self._controller.state
        chapter_id = next(
            (page.get("chapter_id") for page in state.pages if page.get("page_id") == page_id),
            None,
        )
        if state.project_id is not None and isinstance(chapter_id, str):
            self._controller.load_concepts(state.project_id, chapter_id)

    def _panel_changed(self) -> None:
        if self._controller is None:
            return
        panel_id = self._current_data(self._panels)
        if isinstance(panel_id, str):
            self._controller.select_panel(panel_id)
            self._refresh_layer_choices()

    def _concept_changed(self) -> None:
        if self._controller is None:
            return
        run_id = self._current_data(self._concepts)
        if isinstance(run_id, str):
            self._controller.select_concept_run(run_id)

    def _refresh_layer_choices(self) -> None:
        if QComboBox is object or self._working_map is None:
            return
        selected = None if self._controller is None else self._controller.state.selected_panel_id
        if selected is None:
            return
        choices = [
            record for record in self._working_map.layers if record.creative_panel_id == selected
        ]
        self._layers.blockSignals(True)
        self._layers.clear()
        for record in choices:
            label = f"{record.display_label} [{record.owner}/{record.kind}]"
            self._layers.addItem(label, record.node_uuid)
        self._layers.blockSignals(False)
        if len(choices) > 1:
            self._status.setText("choose an exact layer for this panel")

    def _select_layer_clicked(self) -> None:
        if self._document is None:
            self._show_error("working_map_unavailable")
            return
        node_uuid = self._current_data(self._layers)
        if not isinstance(node_uuid, str):
            self._show_error("no_layer_for_panel")
            return
        try:
            PageWorkflow(self._adapter(), self._controller).select_panel(
                self._document,
                self._working_map,
                self._controller.state.selected_panel_id or "",
            )
            self._adapter().select(self._document, node_uuid)
        except Exception as error:
            self._show_error(getattr(error, "code", "selection_failed"))
            return
        self._status.setText("active layer selected by stable UUID")

    def _confirm_active_layer(self) -> None:
        if self._document is None:
            self._show_error("working_map_unavailable")
            return
        node_uuid = self._current_data(self._layers)
        active = getattr(self._document, "activeNode", lambda: None)()
        active_uuid = None if active is None else active.uniqueId().toString()
        if not isinstance(node_uuid, str) or active_uuid != node_uuid:
            self._show_error("active_layer_does_not_match")
            return
        self._status.setText("active layer confirmed by stable UUID")

    def _pick_path(self, title: str, suffix: str) -> object:
        if self._workspace_binding is None:
            self._show_error("workspace_required")
            return None
        if suffix == ".kra":
            try:
                default_directory = krita_save_directory(self._workspace_binding)
            except WorkspaceBindingError as error:
                self._show_error(error.code)
                return None
            default_name = "working.kra"
        else:
            default_directory = self._workspace_binding.root / "exports"
            default_name = f"{title.lower().replace(' ', '-')}{suffix}"
            try:
                default_directory.mkdir(parents=True, exist_ok=True)
            except OSError:
                self._show_error("export_directory_failed")
                return None
        if QFileDialog is object:
            return str(default_directory / default_name)
        path, _selected = QFileDialog.getSaveFileName(
            None, title, str(default_directory / default_name), f"*{suffix}"
        )
        return path or None

    def _save_working(self) -> None:
        if self._document is None or self._working_map is None:
            self._show_error("working_map_unavailable")
            return
        if self._pending_sync_unresolved():
            self._show_error("pending_sync")
            return
        if self._workspace_binding is None:
            self._show_error("workspace_required")
            return
        path = self._pick_path("Save working .kra", ".kra")
        if not isinstance(path, str) or not path:
            return
        try:
            new_krita_save_path(self._workspace_binding, path)
        except WorkspaceBindingError as error:
            self._show_error(error.code)
            return
        from .working_map import encode_working_map

        try:
            self._adapter().write_annotation(self._document, encode_working_map(self._working_map))
        except Exception as error:
            self._show_error(getattr(error, "code", "annotation_failed"))
            return
        try:
            saved = self._adapter().save_new(self._document, path)
        except Exception as error:
            self._show_error(getattr(error, "code", "save_failed"))
            return
        if not saved:
            self._show_error("save_failed")
            return
        self._working_path = path
        self._status.setText("artist working file saved")

    def _maybe_download_export(self) -> None:
        if self._controller is None or self._client is None:
            return
        if self._export_command_id is None or not isinstance(self._export_target, str):
            return
        job = self._controller.state.jobs.get(self._export_command_id)
        if not isinstance(job, dict) or job.get("phase") != "succeeded":
            return
        result = job.get("result")
        export_id = None if not isinstance(result, dict) else result.get("export_id")
        page = self._page_row()
        project_id = self._controller.state.project_id
        if not isinstance(export_id, str) or not isinstance(project_id, str) or page is None:
            return
        structural_page_id = page.get("structural_page_id")
        if not isinstance(structural_page_id, str):
            return
        target = self._export_target
        epoch = self._controller.state.epoch
        page_id = self._controller.state.selected_page_id

        def loaded(payload, error):
            if not self._selection_current(epoch, project_id, page_id):
                return
            if error is not None or payload is None:
                self._show_error(getattr(error, "code", "export_failed"))
                return
            data, _headers = payload
            try:
                from pathlib import Path

                destination = Path(target)
                if destination.exists():
                    self._show_error("export_exists")
                    self._export_command_id = None
                    self._export_target = None
                    return
                destination.write_bytes(data)
            except OSError:
                self._show_error("export_write_failed")
                return
            self._export_command_id = None
            self._export_target = None
            self._status.setText("immutable export downloaded")

        self._client.download(
            f"/v1/projects/{project_id}/exports/{export_id}/pages/{structural_page_id}/members/ora",
            loaded,
        )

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
        elif state.status == "connected":
            self._controller.load_projects()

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
            "expected_head": str(
                self._working_map.creative_revision_id
                if self._working_map is not None
                else row.get("current_head_revision_id")
            ),
            "chapter_id": str(row.get("chapter_id")),
            "page_id": str(row.get("page_id")),
            "panel_id": str(state.selected_panel_id),
            "preset_id": None,
            "seed": None,
            "parent_draft_id": None,
        }
        try:
            self._controller.submit(command)
        except Exception as error:
            self._show_error(getattr(error, "code", "regenerate_failed"))

    def _sync_page(self) -> None:
        if self._controller is None or self._document is None or self._working_map is None:
            self._show_error("working_map_unavailable")
            return
        if self._pending_sync_unresolved():
            self._show_error("pending_sync")
            return
        if self._workspace_binding is None:
            self._show_error("workspace_required")
            return
        row = self._page_row()
        if row is None:
            self._show_error("select_page_and_panel")
            return
        try:
            document_path = krita_relative_path(
                self._workspace_binding,
                str(getattr(self._document, "fileName", lambda: "")()),
            )
        except WorkspaceBindingError as error:
            self._show_error(error.code)
            return
        from uuid import uuid4

        pending = getattr(self._working_map, "pending_command_id", None)
        pending_job = (
            None if not isinstance(pending, str) else self._controller.state.jobs.get(pending)
        )
        pending_phase = pending_job.get("phase") if isinstance(pending_job, dict) else None
        recover = isinstance(pending, str) and pending_phase in {"missing", "reserved"}
        artist_save_id = pending if recover else str(uuid4())
        try:
            plan = PageWorkflow(self._adapter(), self._controller).sync_page(
                self._document,
                self._working_map,
                expected_head=str(self._working_map.creative_revision_id),
                current_head=str(row.get("current_head_revision_id")),
                artist_save_id=artist_save_id,
                previous_artist_save_id=getattr(self._working_map, "artist_save_id", None),
                document_path=document_path,
                modified=bool(getattr(self._document, "modified", lambda: False)()),
            )
        except Exception as error:
            self._show_error(getattr(error, "code", "sync_failed"))
            return
        if not plan.can_sync:
            first = plan.issues[0].code if plan.issues else "sync_blocked"
            self._show_error(first)
            return
        from .working_map import with_pending

        self._working_map = with_pending(
            self._working_map,
            artist_save_id=artist_save_id,
            pending_command_id=artist_save_id,
        )
        self._status.setText("sync requested")

    def _refresh_draft(self) -> None:
        if self._controller is None or self._document is None or self._working_map is None:
            self._show_error("working_map_unavailable")
            return
        if self._pending_draft is not None:
            self._append_pending()
            return
        state = self._controller.state
        epoch = state.epoch
        project_id = state.project_id
        revision_id = state.revision_id
        page_id = state.selected_page_id
        panel_id = state.selected_panel_id
        if self._client is None or not all(
            isinstance(value, str) for value in (project_id, revision_id, page_id, panel_id)
        ):
            self._show_error("select_page_and_panel")
            return
        panel = next(
            (item for item in state.panels if str(item.get("panel_id")) == panel_id),
            None,
        )
        if panel is None:
            self._show_error("select_page_and_panel")
            return
        geometry = panel.get("geometry")
        if not isinstance(geometry, dict):
            self._show_error("panel_geometry_unavailable")
            return

        def variants_loaded(payload, error):
            if not self._selection_current(epoch, project_id, page_id):
                return
            if error is not None or payload is None:
                self._show_error(getattr(error, "code", "variants_unavailable"))
                return
            variants = payload.get("variants")
            if not isinstance(variants, list):
                self._show_error("variants_unavailable")
                return
            variant = next(
                (
                    item
                    for item in variants
                    if isinstance(item, dict) and item.get("compatible") is True
                ),
                None,
            )
            if variant is None:
                self._show_error("no_compatible_variant")
                return
            draft_id = variant.get("draft_id")
            media_id = variant.get("media_id")
            if not isinstance(draft_id, str) or not isinstance(media_id, str):
                self._show_error("variants_unavailable")
                return

            def media_loaded(media_payload, media_error):
                if not self._selection_current(epoch, project_id, page_id):
                    return
                if media_error is not None or media_payload is None:
                    self._show_error(getattr(media_error, "code", "variant_unavailable"))
                    return
                data, _headers = media_payload
                width, height, rgba = self._adapter().decode_png(data)
                x = int(geometry.get("x_px", 0))
                y = int(geometry.get("y_px", 0))
                if width <= 0 or height <= 0 or len(rgba) != width * height * 4:
                    self._show_error("invalid_variant_pixels")
                    return
                workflow = PageWorkflow(self._adapter(), self._controller)
                updated_map, group_uuid = workflow.ensure_generated_group(
                    self._document, self._working_map, ()
                )
                self._working_map = updated_map
                self._pending_draft = {
                    "group_uuid": group_uuid,
                    "draft_id": draft_id,
                    "panel_id": panel_id,
                    "export_layer_id": draft_id,
                    "png": data,
                    "x": x,
                    "y": y,
                    "rgba": rgba,
                }
                self._append_pending()

            self._client.download(
                f"/v1/projects/{project_id}/render-drafts/{draft_id}/members/{media_id}",
                media_loaded,
            )

        self._client.variants(
            project_id,
            revision_id,
            page_id,
            panel_id,
            variants_loaded,
        )

    def _append_pending(self) -> None:
        if self._pending_draft is None:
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

    def _selection_current(
        self,
        epoch: int,
        project_id: str,
        page_id: object = None,
        export_id: object = None,
    ) -> bool:
        if self._controller is None or self._client is None:
            return False
        state = self._controller.state
        if state.epoch != epoch or state.project_id != project_id:
            return False
        if isinstance(page_id, str) and state.selected_page_id != page_id:
            return False
        if isinstance(export_id, str):
            row = self._page_row()
            if row is None or row.get("initial_export_id") != export_id:
                return False
        return True

    def _concept_current(self, epoch: int, project_id: str, run_id: str, round_number: int) -> bool:
        if self._controller is None:
            return False
        state = self._controller.state
        if state.epoch != epoch or state.project_id != project_id:
            return False
        if state.selected_concept_run_id != run_id:
            return False
        round_payload = state.concept_round
        return isinstance(round_payload, dict) and round_payload.get("round") == round_number

    def _open_page(self) -> None:
        if self._controller is None or self._client is None:
            self._show_error("not_connected")
            return
        row = self._page_row()
        if row is None:
            self._show_error("select_page_and_panel")
            return
        export_id = row.get("initial_export_id")
        if not isinstance(export_id, str):
            self._show_error("no_initial_export")
            return
        project_id = self._controller.state.project_id
        creative_page_id = row.get("page_id")
        structural_page_id = row.get("structural_page_id")
        if (
            not isinstance(project_id, str)
            or not isinstance(creative_page_id, str)
            or not isinstance(structural_page_id, str)
        ):
            self._show_error("page_not_bound")
            return
        panel_bindings: dict[str, str] = {}
        for panel in self._controller.state.panels:
            structural = panel.get("structural_panel_id")
            creative = panel.get("panel_id")
            if not isinstance(structural, str) or not isinstance(creative, str):
                continue
            existing = panel_bindings.get(structural)
            if existing is not None and existing != creative:
                self._show_error("panel_mapping_ambiguous")
                return
            panel_bindings[structural] = creative
        epoch = self._controller.state.epoch

        def manifest_loaded(payload, error):
            if not self._selection_current(epoch, project_id, creative_page_id, export_id):
                return
            if error is not None or payload is None:
                self._show_error(getattr(error, "code", "export_unavailable"))
                return
            page = next(
                (
                    item
                    for item in payload.get("pages", [])
                    if item.get("page_id") == structural_page_id
                ),
                None,
            )
            if page is None:
                self._show_error("export_page_missing")
                return
            members = {
                member.get("kind"): member
                for member in page.get("members", [])
                if isinstance(member, dict)
            }
            ora = members.get("ora")
            layers = members.get("layers")
            if ora is None or layers is None:
                self._show_error("export_member_missing")
                return

            def layers_loaded(result, layers_error):
                if not self._selection_current(epoch, project_id, creative_page_id, export_id):
                    return
                if layers_error is not None or result is None:
                    self._show_error(getattr(layers_error, "code", "layer_map_unavailable"))
                    return
                layers_bytes, _headers = result

                def ora_loaded(ora_result, ora_error):
                    if not self._selection_current(epoch, project_id, creative_page_id, export_id):
                        return
                    if ora_error is not None or ora_result is None:
                        self._show_error(getattr(ora_error, "code", "ora_unavailable"))
                        return
                    ora_bytes, _ora_headers = ora_result
                    self._import_downloaded(
                        project_id,
                        structural_page_id,
                        export_id,
                        ora,
                        ora_bytes,
                        layers_bytes,
                        row,
                        panel_bindings,
                        epoch,
                        creative_page_id,
                    )

                self._client.download(
                    f"/v1/projects/{project_id}/exports/{export_id}/pages/"
                    f"{structural_page_id}/members/ora",
                    ora_loaded,
                    expected_sha256=ora.get("sha256"),
                )

            self._client.download(
                f"/v1/projects/{project_id}/exports/{export_id}/pages/"
                f"{structural_page_id}/members/layers",
                layers_loaded,
                expected_sha256=layers.get("sha256"),
            )

        self._client.export_manifest(project_id, export_id, manifest_loaded)

    def _import_downloaded(
        self,
        project_id: str,
        structural_page_id: str,
        export_id: str,
        ora_member: object,
        ora_bytes: bytes,
        layers_bytes: bytes,
        row: object,
        panel_bindings: dict[str, str],
        epoch: int,
        creative_page_id: str,
    ) -> None:
        import hashlib
        import json
        import tempfile
        from pathlib import Path
        from uuid import uuid4

        from .ora import ImportExpectation, prepare_marked_ora, verify_ora

        if not self._selection_current(epoch, project_id, creative_page_id, export_id):
            return
        try:
            layer_map = json.loads(layers_bytes.decode("utf-8"))
            if not isinstance(layer_map, dict):
                raise ValueError("layer map is not an object")
            verified = verify_ora(
                ora_bytes,
                ImportExpectation(
                    sha256=hashlib.sha256(ora_bytes).hexdigest(),
                    size_bytes=len(ora_bytes),
                    page_id=structural_page_id,  # type: ignore[arg-type]
                ),
                layer_map,
            )
            for layer in verified.layers:
                if layer.panel_id is None:
                    continue
                if panel_bindings.get(str(layer.panel_id)) is None:
                    raise ValueError("panel_mapping_missing")
            marked = prepare_marked_ora(ora_bytes, verified)
            handle = tempfile.NamedTemporaryFile(
                suffix=".ora", prefix="nemugraph-import-", delete=False
            )
            try:
                handle.write(marked)
                handle.close()
                workflow = PageWorkflow(self._adapter(), self._controller)
                document, working_map = workflow.import_page(
                    verified,
                    marked_path=handle.name,
                    document_id=str(uuid4()),
                    project_id=project_id,
                    page_id=str(row.get("page_id")),
                    creative_revision_id=str(row.get("current_head_revision_id")),
                    structural_manifest_id=str(row.get("structural_manifest_id")),
                    structural_page_id=structural_page_id,
                    export_id=export_id,
                    panel_bindings=panel_bindings,
                )
            finally:
                try:
                    Path(handle.name).unlink()
                except OSError:
                    pass
        except Exception as error:
            self._show_error(getattr(error, "code", "import_failed"))
            return
        self._document = document
        self._working_map = working_map
        self._board = None
        self._working_path = None
        self.bind_document(document, working_map)
        self._status.setText("verified page imported; save a new .kra to begin")

    def _pick_open_path(self, title: str) -> object:
        if self._workspace_binding is None:
            self._show_error("workspace_required")
            return None
        default_directory = self._workspace_binding.root / "krita"
        if QFileDialog is object:
            return None
        path, _selected = QFileDialog.getOpenFileName(None, title, str(default_directory), "*.kra")
        return path or None

    def _open_working(self) -> None:
        if self._controller is None or self._controller.state.project_id is None:
            self._show_error("not_connected")
            return
        path: object = None
        if self._document is not None and self._working_map is not None:
            path = self._working_path or str(getattr(self._document, "fileName", lambda: "")())
        else:
            if self._workspace_binding is None:
                self._show_error("workspace_required")
                return
            adapter = self._adapter()
            active_getter = getattr(adapter, "active_document", None)
            active = active_getter() if callable(active_getter) else None
            if active is not None:
                path = str(getattr(active, "fileName", lambda: "")())
            if not path:
                path = self._pick_open_path("Open working .kra")
        from pathlib import Path

        if not isinstance(path, str) or not path or not Path(path).is_file():
            self._show_error("save_working_file_first")
            return
        if self._workspace_binding is not None:
            try:
                krita_relative_path(self._workspace_binding, path)
            except WorkspaceBindingError as error:
                self._show_error(error.code)
                return
        try:
            document = self._adapter().open(path)
            from .working_map import decode_working_map

            working_map = decode_working_map(self._adapter().read_annotation(document))
        except Exception as error:
            self._show_error(getattr(error, "code", "open_failed"))
            return
        state = self._controller.state
        page_ids = {str(page.get("page_id")) for page in state.pages}
        if working_map.project_id != state.project_id or (
            page_ids and working_map.page_id not in page_ids
        ):
            self._show_error("foreign_working_file")
            return
        self.bind_document(document, working_map)
        self._working_path = path
        self._status.setText("working file reopened")

    def _export_page(self) -> None:
        if self._controller is None:
            self._show_error("not_connected")
            return
        row = self._page_row()
        if row is None:
            self._show_error("select_page_and_panel")
            return
        project_id = self._controller.state.project_id
        chapter_id = row.get("chapter_id")
        page_id = row.get("page_id")
        if not all(isinstance(value, str) for value in (project_id, chapter_id, page_id)):
            self._show_error("page_not_bound")
            return
        target = self._pick_path("Export page .ora", ".ora")
        if not isinstance(target, str) or not target:
            return
        from uuid import uuid4

        expected_head = row.get("current_head_revision_id")
        if self._working_map is not None:
            expected_head = self._working_map.creative_revision_id
        command = {
            "kind": "page_export",
            "command_id": str(uuid4()),
            "expected_head": str(expected_head),
            "chapter_id": chapter_id,
            "page_id": page_id,
            "drafts": [],
        }
        try:
            self._export_command_id = command["command_id"]
            self._export_target = target
            self._controller.submit(command)
        except Exception as error:
            self._show_error(getattr(error, "code", "export_failed"))

    def _compare_candidates(self) -> None:
        if QPlainTextEdit is object or self._concept_round is None:
            self._show_error("no_concept_candidate")
            return
        candidates = self._concept_round.get("candidates", [])
        if not isinstance(candidates, list) or not candidates:
            self._show_error("no_concept_candidate")
            return
        self._log.clear()
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            sheets = candidate.get("sheets", [])
            references = ", ".join(
                f"{sheet.get('kind')} v{sheet.get('asset_version')}"
                for sheet in sheets
                if isinstance(sheet, dict)
            )
            self._log.appendPlainText(
                f"{candidate.get('label')} | {references} | {candidate.get('candidate_version')}"
            )
        self._status.setText("compare exact candidates before deciding")

    def _concept_sheet(self) -> object:
        if self._concept_round is None:
            return None
        candidates = self._concept_round.get("candidates", [])
        if not isinstance(candidates, list) or not candidates:
            return None
        selected_id = self._current_data(self._candidate)
        candidate = next(
            (
                item
                for item in candidates
                if isinstance(item, dict) and str(item.get("candidate_id")) == selected_id
            ),
            None,
        )
        if candidate is None:
            candidate = candidates[0]
        sheets = candidate.get("sheets", []) if isinstance(candidate, dict) else []
        if not isinstance(sheets, list) or not sheets:
            return None
        return sheets[0] if isinstance(sheets[0], dict) else None

    def _open_concept_sheet(self) -> None:
        if self._controller is None or self._client is None:
            self._show_error("not_connected")
            return
        sheet = self._concept_sheet()
        project_id = self._controller.state.project_id
        round_payload = self._concept_round
        if sheet is None or not isinstance(project_id, str) or not isinstance(round_payload, dict):
            self._show_error("no_concept_candidate")
            return
        run_id = round_payload.get("run_id")
        round_number = round_payload.get("round")
        asset_id = sheet.get("asset_id")
        asset_version = sheet.get("asset_version")
        epoch = self._controller.state.epoch
        if not all(isinstance(value, str) for value in (run_id, asset_id)):
            self._show_error("no_concept_candidate")
            return
        if not isinstance(round_number, int) or not isinstance(asset_version, int):
            self._show_error("no_concept_candidate")
            return

        def loaded(payload, error):
            if not self._concept_current(epoch, project_id, run_id, round_number):
                return
            if error is not None or payload is None:
                self._show_error(getattr(error, "code", "concept_media_unavailable"))
                return
            data, _headers = payload
            import tempfile
            from pathlib import Path
            from uuid import uuid4

            from .concept_actions import ConceptBoardAnnotation, encode_board_annotation
            from .concept_workflow import ConceptWorkflow

            handle = tempfile.NamedTemporaryFile(
                suffix=".png", prefix="nemugraph-concept-", delete=False
            )
            try:
                handle.write(data)
                handle.close()
                board = ConceptBoardAnnotation(
                    board_id=str(uuid4()),
                    project_id=project_id,
                    entry_id=None,
                )
                workflow = ConceptWorkflow(self._adapter())
                document = workflow.open_sheet(handle.name, board)
                root_uuid = document.rootNode().uniqueId().toString()
                from .concept_actions import BoardSheet

                board = ConceptBoardAnnotation(
                    board_id=board.board_id,
                    project_id=board.project_id,
                    entry_id=board.entry_id,
                    sheets=(
                        BoardSheet(
                            kind=str(sheet.get("kind") or "concept"),
                            asset_id=asset_id,
                            asset_version=asset_version,
                            node_uuid=root_uuid,
                            tag_id=str(uuid4()),
                        ),
                    ),
                    root_uuid=root_uuid,
                )
                self._adapter().write_annotation(document, encode_board_annotation(board))
            except Exception as error:
                self._show_error(getattr(error, "code", "concept_open_failed"))
                return
            finally:
                try:
                    Path(handle.name).unlink()
                except OSError:
                    pass
            self._document = document
            self._board = board
            self._status.setText("editable concept board opened")
            self._update_actions()

        self._client.download(
            f"/v1/projects/{project_id}/concept-runs/{run_id}/rounds/{round_number}"
            f"/media/{asset_id}/{asset_version}",
            loaded,
            expected_sha256=sheet.get("sha256"),
        )

    def _reimport_reference(self) -> None:
        if self._controller is None or self._client is None or self._board is None:
            self._show_error("concept_board_unavailable")
            return
        project_id = self._controller.state.project_id
        revision_id = self._controller.state.revision_id
        document = self._document
        board = self._board
        if not isinstance(project_id, str) or not isinstance(revision_id, str) or document is None:
            self._show_error("concept_board_unavailable")
            return
        epoch = self._controller.state.epoch

        def bible_loaded(payload, error):
            if (
                self._controller is None
                or self._controller.state.epoch != epoch
                or self._controller.state.project_id != project_id
            ):
                return
            if error is not None or payload is None:
                self._show_error(getattr(error, "code", "visual_bible_unavailable"))
                return
            entries = payload.get("entries", [])
            sheet = None
            for entry in entries if isinstance(entries, list) else []:
                sheets = entry.get("sheets", []) if isinstance(entry, dict) else []
                if isinstance(sheets, list) and sheets and isinstance(sheets[0], dict):
                    sheet = sheets[0]
                    break
            if sheet is None:
                self._show_error("approved_reference_unavailable")
                return
            blob_id = sheet.get("blob_id")
            asset_id = sheet.get("asset_id")
            asset_version = sheet.get("asset_version")
            if not isinstance(blob_id, str) or not isinstance(asset_id, str):
                self._show_error("approved_reference_unavailable")
                return
            if not isinstance(asset_version, int):
                self._show_error("approved_reference_unavailable")
                return

            def media_loaded(media_payload, media_error):
                if (
                    self._controller is None
                    or self._controller.state.epoch != epoch
                    or self._controller.state.project_id != project_id
                ):
                    return
                if media_error is not None or media_payload is None:
                    self._show_error(getattr(media_error, "code", "approved_reference_unavailable"))
                    return
                data, _headers = media_payload
                import tempfile
                from pathlib import Path

                from .concept_workflow import ConceptWorkflow

                handle = tempfile.NamedTemporaryFile(
                    suffix=".png", prefix="nemugraph-ref-", delete=False
                )
                try:
                    handle.write(data)
                    handle.close()
                    width, height, rgba = self._adapter().decode_png(data)
                    workflow = ConceptWorkflow(self._adapter())
                    updated, plan = workflow.reimport_reference(
                        document,
                        board,
                        asset_id=asset_id,
                        asset_version=asset_version,
                        width=width,
                        height=height,
                        rgba=rgba,
                    )
                except Exception as error:
                    self._show_error(getattr(error, "code", "reimport_failed"))
                    return
                finally:
                    try:
                        Path(handle.name).unlink()
                    except OSError:
                        pass
                if not plan.can_import:
                    self._show_error("reference_already_imported")
                    return
                self._board = updated
                self._status.setText("approved reference added as a new layer")

            self._client.download(
                f"/v1/projects/{project_id}/revisions/{revision_id}/visual-bible/media/{blob_id}",
                media_loaded,
                expected_sha256=sheet.get("sha256"),
            )

        self._client.visual_bible(project_id, revision_id, bible_loaded)

    def _submit_snapshot(self) -> None:
        if self._controller is None or self._client is None or self._board is None:
            self._show_error("concept_board_unavailable")
            return
        if not self._board.sheets:
            self._show_error("snapshot_requires_board_reference")
            return
        round_payload = self._concept_round
        project_id = self._controller.state.project_id
        if not isinstance(round_payload, dict) or not isinstance(project_id, str):
            self._show_error("concept_round_unavailable")
            return
        chapter_id = round_payload.get("chapter_id")
        expected_head = round_payload.get("expected_head")
        if not isinstance(chapter_id, str) or not isinstance(expected_head, str):
            self._show_error("concept_round_unavailable")
            return
        import tempfile
        from pathlib import Path
        from uuid import uuid4

        handle = tempfile.NamedTemporaryFile(
            suffix=".png", prefix="nemugraph-snapshot-", delete=False
        )
        handle.close()
        try:
            self._adapter().export_png(self._document, handle.name)
            data = Path(handle.name).read_bytes()
        except Exception as error:
            self._show_error(getattr(error, "code", "snapshot_export_failed"))
            return
        finally:
            try:
                Path(handle.name).unlink()
            except OSError:
                pass
        snapshot_id = str(uuid4())
        run_id = str(uuid4())
        alternative_key = str(uuid4())
        sheets = [
            {
                "alternative_key": alternative_key,
                "sheet_kind": sheet.kind,
                "asset_id": sheet.asset_id,
                "asset_version": sheet.asset_version,
                "snapshot_id": snapshot_id,
            }
            for sheet in self._board.sheets
        ]

        def staged(payload, error):
            if error is not None or payload is None:
                self._show_error(getattr(error, "code", "snapshot_upload_failed"))
                return
            command = {
                "kind": "concept_snapshot",
                "command_id": str(uuid4()),
                "expected_head": expected_head,
                "chapter_id": chapter_id,
                "run_id": run_id,
                "round": 0,
                "snapshot_id": snapshot_id,
                "sheets": sheets,
            }
            try:
                self._controller.submit(command)
            except Exception as execute_error:
                self._show_error(getattr(execute_error, "code", "snapshot_register_failed"))
                return
            self._status.setText("snapshot registered as a fresh concept round")

        self._client.stage_snapshot(project_id, snapshot_id, data, staged)

    def _decide(self, action: str) -> None:
        if self._controller is None or self._concept_round is None:
            self._show_error("decision_requires_exact_review")
            return
        from uuid import uuid4

        round_payload = self._concept_round
        candidates = round_payload.get("candidates", [])
        if not candidates:
            self._show_error("no_concept_candidate")
            return
        selected_id = self._current_data(self._candidate)
        candidate = next(
            (
                item
                for item in candidates
                if isinstance(item, dict) and str(item.get("candidate_id")) == selected_id
            ),
            None,
        )
        if candidate is None:
            self._show_error("select_concept_candidate")
            return
        command = {
            "kind": "concept_decision",
            "command_id": str(uuid4()),
            "run_id": str(round_payload.get("run_id")),
            "interrupt_id": str(round_payload.get("interrupt_id")),
            "review_id": str(round_payload.get("review_id")),
            "expected_head": str(round_payload.get("expected_head")),
            "expected_entry": (
                None
                if round_payload.get("expected_entry_id") is None
                else {
                    "id": str(round_payload.get("expected_entry_id")),
                    "version": int(round_payload.get("expected_entry_version")),
                }
            ),
            "candidate_id": str(candidate.get("candidate_id")),
            "candidate_version": int(candidate.get("candidate_version")),
            "action": action,
            "note": None,
        }
        try:
            self._controller.submit(command)
        except Exception as error:
            self._show_error(getattr(error, "code", "decision_failed"))


__all__ = ["NemuGraphDocker"]
