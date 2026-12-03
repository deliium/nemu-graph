"""Typed command execution for the negotiated local editor API extension."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any
from uuid import UUID, uuid5

from pydantic import TypeAdapter

from nemu_graph.domain.concepts import ConceptReviewCommandV1
from nemu_graph.domain.incremental_review import RevisionDecisionV1, RevisionEditV1
from nemu_graph.domain.page_composition import (
    PageExportDraftSelectionRequestV1,
    PageExportPageRequestV1,
    PageExportRequestV1,
)
from nemu_graph.domain.render_drafts import PanelRenderTargetV1
from nemu_graph.domain.values import VersionRef
from nemu_graph.errors import (
    InvalidDataError,
    NemuError,
    NotFoundError,
    RevisionConflictError,
    WorkflowConflictError,
)
from nemu_graph.repositories.editor_bindings import EditorBindingsRepository
from nemu_graph.repositories.editor_sync import (
    artist_sync_revision_id,
    prepare_artist_sync,
)
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.local_api_requests import (
    CommandReceipt,
    LocalApiRequestRepository,
    SnapshotReceipt,
)
from nemu_graph.repositories.revision_reviews import RevisionReviewRepository
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workspace import Workspace, owned_path
from nemu_graph.transport.local_api_models import (
    CommandV1,
    ConceptDecisionCommandV1,
    ConceptSnapshotCommandV1,
    JobPhaseV1,
    PageExportCommandV1,
    PageSyncCommandV1,
    PanelRenderCommandV1,
    ReviewDecisionCommandV1,
    SnapshotReceiptV1,
)
from nemu_graph.transport.local_api_reads import LocalApiReads
from nemu_graph.transport.page_export_runtime import export_pages
from nemu_graph.transport.render_runtime import RenderStartOptions, render_start

_LOGGER = logging.getLogger("nemu_graph.transport.local_api_commands")

MAX_SNAPSHOT_BYTES = 16 * 1024 * 1024
COMMAND_NAMESPACE = UUID("6c1d0f6e-7b6e-4f6e-9c2a-1a2b3c4d5e6f")


def _digest(command: CommandV1, actor_id: UUID) -> str:
    payload = {
        "actor_id": str(actor_id),
        "operation": command.kind,
        "command": command.model_dump(mode="json"),
    }
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _draft_id(command_id: UUID) -> UUID:
    return uuid5(COMMAND_NAMESPACE, f"panel-render:{command_id}")


class LocalApiCommands:
    """Reserve, execute, and project durable command receipts."""

    def __init__(
        self,
        root: Path,
        reads: LocalApiReads,
        *,
        actor_id: UUID,
        enabled: bool,
        render_backend: object | None = None,
        env_file: Path | None = None,
    ) -> None:
        self._root = root
        self._workspace = Workspace(root)
        self._reads = reads
        self._actor_id = actor_id
        self._enabled = enabled
        self._render_backend = render_backend
        self._env_file = env_file
        self._receipts = LocalApiRequestRepository(self._workspace)

    @property
    def actor_id(self) -> UUID:
        return self._actor_id

    def require_enabled(self) -> None:
        if not self._enabled:
            raise InvalidDataError("editor commands are not enabled")

    def reserve(self, command: CommandV1) -> CommandReceipt:
        self.require_enabled()
        if command.command_id != command.command_id:
            raise InvalidDataError("command identifier is invalid")
        receipt, created = self._receipts.reserve(
            command_id=command.command_id,
            project_id=self._reads.project_id,
            operation=command.kind,
            request_digest=_digest(command, self._actor_id),
            actor_id=self._actor_id,
        )
        _LOGGER.debug(
            "local API command reserve",
            extra={
                "event": "local_api_command_reserve",
                "operation": command.kind,
                "entity_id": str(command.command_id),
                "status": "created" if created else "replayed",
            },
        )
        return receipt

    def status(self, command_id: UUID) -> CommandReceipt:
        self.require_enabled()
        return self._receipts.require(command_id)

    def list_jobs(self, *, limit: int, cursor: str | None) -> tuple[CommandReceipt, ...]:
        self.require_enabled()
        return self._receipts.list(
            project_id=self._reads.project_id,
            actor_id=self._actor_id,
            limit=limit,
            cursor=cursor,
        )

    def execute(self, command: CommandV1) -> CommandReceipt:
        self.require_enabled()
        receipt = self.reserve(command)
        if receipt.phase in {"succeeded", "failed", "conflict"}:
            return receipt
        if receipt.phase == "running":
            receipt = self._receipts.set_phase(command.command_id, "running", stage="recovering")
        else:
            receipt = self._receipts.set_phase(command.command_id, "running", stage="executing")
        try:
            result = self._dispatch(command)
        except RevisionConflictError:
            return self._receipts.set_phase(
                command.command_id,
                "conflict",
                stage="conflict",
                error_code="revision_conflict",
                retryable=False,
            )
        except WorkflowConflictError:
            return self._receipts.set_phase(
                command.command_id,
                "conflict",
                stage="conflict",
                error_code="workflow_conflict",
                retryable=False,
            )
        except NemuError as error:
            _LOGGER.warning(
                "local API command failed",
                extra={
                    "event": "local_api_command_failed",
                    "operation": command.kind,
                    "entity_id": str(command.command_id),
                    "error_code": error.code,
                },
            )
            return self._receipts.set_phase(
                command.command_id,
                "failed",
                stage="failed",
                error_code=error.code,
                retryable=error.code in {"workflow_busy", "storage_error"},
            )
        except Exception:
            _LOGGER.error(
                "local API command failed internally",
                extra={
                    "event": "local_api_command_failed_internal",
                    "operation": command.kind,
                    "entity_id": str(command.command_id),
                },
            )
            return self._receipts.set_phase(
                command.command_id,
                "failed",
                stage="failed",
                error_code="storage_error",
                retryable=True,
            )
        return self._receipts.set_phase(
            command.command_id,
            "succeeded",
            stage="completed",
            result=result,
            progress=1.0,
        )

    def stage_snapshot(self, snapshot_id: UUID, data: bytes, sha256: str) -> SnapshotReceiptV1:
        self.require_enabled()
        if not 0 < len(data) <= MAX_SNAPSHOT_BYTES:
            raise InvalidDataError("concept snapshot size is invalid")
        blob = FilesystemArtifactStore(self._workspace).stage_concept_blob(data, sha256)
        receipt, created = self._receipts.put_snapshot(
            snapshot_id=snapshot_id,
            project_id=self._reads.project_id,
            actor_id=self._actor_id,
            sha256=sha256,
            size_bytes=len(data),
            blob_id=blob.blob_id,
            blob_path=blob.path,
        )
        return SnapshotReceiptV1(
            snapshot_id=receipt.snapshot_id,
            sha256=receipt.sha256,
            size_bytes=receipt.size_bytes,
            media_type="image/png",
            disposition="staged" if created else "reused",
        )

    def _dispatch(self, command: CommandV1) -> dict[str, object]:
        if isinstance(command, PanelRenderCommandV1):
            return self._panel_render(command)
        if isinstance(command, PageExportCommandV1):
            return self._page_export(command)
        if isinstance(command, PageSyncCommandV1):
            return self._page_sync(command)
        if isinstance(command, ConceptDecisionCommandV1):
            return self._concept_decision(command)
        if isinstance(command, ReviewDecisionCommandV1):
            return self._review_decision(command)
        if isinstance(command, ConceptSnapshotCommandV1):
            return self._concept_snapshot(command)
        raise InvalidDataError("command kind is unsupported")

    def _require_compatible(self, expected_head: UUID) -> None:
        scope = self._reads.resolve(expected_head)
        if not scope.compatible:
            raise WorkflowConflictError("creative head is not compatible")
        head = scope.current_head_revision_id
        if head != expected_head:
            raise RevisionConflictError("creative head changed")

    def _bindings(self) -> EditorBindingsRepository:
        bindings = self._reads.bindings
        if bindings is None:
            raise InvalidDataError("editor bindings are not configured")
        return bindings

    def _panel_render(self, command: PanelRenderCommandV1) -> dict[str, object]:
        self._require_compatible(command.expected_head)
        bindings = self._bindings()
        bound = bindings.require_page(command.page_id)
        mapping = next(
            (item for item in bound.page.panels if item.creative_panel_id == command.panel_id),
            None,
        )
        if mapping is None:
            raise NotFoundError("panel is not bound")
        preset = bindings.bindings.render_preset
        if preset is None:
            raise InvalidDataError("render preset is not configured")
        if command.preset_id is not None and command.preset_id != preset.id:
            raise InvalidDataError("render preset is not configured")
        structural = StructuralExportRepository(self._workspace)
        manifest = structural.read_manifest(bound.chapter.structural_manifest_id)
        target = PanelRenderTargetV1(
            direction_id=manifest.direction_id,
            structural_manifest_id=bound.chapter.structural_manifest_id,
            page_number=bound.layout.page_number,
            panel_id=mapping.structural_panel_id,
        )
        options = RenderStartOptions(
            draft_id=_draft_id(command.command_id),
            target=target,
            recipe_id=preset.recipe_id,
            model=preset.model,
            model_version=preset.model_version,
            seed=preset.seed if command.seed is None else command.seed,
            width=preset.width,
            height=preset.height,
            parent_draft_id=command.parent_draft_id,
        )
        result = render_start(
            self._root,
            options,
            backend=self._render_backend,  # type: ignore[arg-type]
            env_file=self._env_file,
        )
        return {
            "draft_id": str(options.draft_id),
            "published": result.published,
            "job": result.job.model_dump(mode="json"),
        }

    def _page_export(self, command: PageExportCommandV1) -> dict[str, object]:
        self._require_compatible(command.expected_head)
        bindings = self._bindings()
        bound = bindings.require_page(command.page_id)
        preset = bindings.bindings.export_preset
        if preset is None:
            raise InvalidDataError("export preset is not configured")
        from nemu_graph.repositories.page_export_inputs import PageExportInputRepository

        request = PageExportInputRepository(self._workspace).read_request(preset.inputs_path)
        updated_pages: list[PageExportPageRequestV1] = []
        found = False
        structural_page_id = bound.page.structural_page_id
        for page_request in request.pages:
            if page_request.page_id == structural_page_id:
                found = True
                updated_pages.append(
                    PageExportPageRequestV1(
                        page_id=page_request.page_id,
                        drafts=tuple(
                            PageExportDraftSelectionRequestV1(
                                panel_id=item.panel_id, draft_id=item.draft_id
                            )
                            for item in command.drafts
                        )
                        or page_request.drafts,
                        overlays=page_request.overlays,
                    )
                )
            else:
                updated_pages.append(page_request)
        if not found:
            updated_pages.append(
                PageExportPageRequestV1(
                    page_id=structural_page_id,
                    drafts=tuple(
                        PageExportDraftSelectionRequestV1(
                            panel_id=item.panel_id, draft_id=item.draft_id
                        )
                        for item in command.drafts
                    ),
                )
            )
        updated = PageExportRequestV1(
            schema_version=1, font=request.font, pages=tuple(updated_pages)
        )
        result = export_pages(
            self._root,
            structural_manifest_id=bound.chapter.structural_manifest_id,
            page_number=bound.layout.page_number,
            request=updated,
        )
        return {
            "export_id": result.export_id,
            "manifest_path": result.manifest_path,
            "page_count": result.page_count,
        }

    def _sync_replay(self, command: PageSyncCommandV1) -> dict[str, object] | None:
        """Return an already-committed artist revision for the same command ID."""

        revision_id = artist_sync_revision_id(command.command_id)
        store = SQLiteProjectStore.open_existing(
            self._workspace, FilesystemArtifactStore(self._workspace)
        )
        try:
            revision = store.load_project_revision(revision_id)
        except NotFoundError:
            return None
        manifest = revision.manifest
        if (
            manifest.parent_revision_id != command.expected_head
            or getattr(manifest, "origin", None) != "artist"
        ):
            raise WorkflowConflictError("artist sync replay identity does not match")
        if revision.project.id != self._reads.project_id:
            raise WorkflowConflictError("artist sync replay project does not match")
        page = next(
            (item for item in revision.editor_map.pages if item.page_id == command.page_id),
            None,
        )
        working = None if page is None else page.working
        if (
            working is None
            or working.path != command.path
            or working.artist_revision_id != command.artist_save_id
            or working.layers != command.layers
        ):
            raise WorkflowConflictError("artist sync replay mapping does not match")
        return {
            "committed_revision_id": str(revision_id),
            "artist_revision_id": str(command.artist_save_id),
            "current_head_revision_id": str(store.head_revision_id()),
        }

    def _page_sync(self, command: PageSyncCommandV1) -> dict[str, object]:
        bindings = self._bindings()
        bindings.require_page(command.page_id)
        replay = self._sync_replay(command)
        if replay is not None:
            return replay
        self._require_compatible(command.expected_head)
        revision = self._reads.resolve(command.expected_head).revision
        prepared = prepare_artist_sync(
            self._workspace,
            revision,
            command_id=command.command_id,
            page_id=command.page_id,
            expected_previous_save_id=command.previous_artist_save_id,
            artist_save_id=command.artist_save_id,
            path=command.path,
            layers=command.layers,
        )
        store = SQLiteProjectStore.open(self._workspace, FilesystemArtifactStore(self._workspace))
        transaction = store.project_revision_transaction(
            command.expected_head, FilesystemArtifactStore(self._workspace)
        )
        committed = transaction.commit(
            prepared.revision_id,
            prepared.project,
            prepared.assets,
            prepared.editor_map,
            origin="artist",
        )
        return {
            "committed_revision_id": str(committed.revision_id),
            "artist_revision_id": str(command.artist_save_id),
            "current_head_revision_id": str(committed.revision_id),
        }

    def _concept_decision(self, command: ConceptDecisionCommandV1) -> dict[str, object]:
        self._require_compatible(command.expected_head)
        expected_entry = None
        if command.expected_entry is not None:
            try:
                expected_entry = VersionRef.model_validate(command.expected_entry)
            except ValueError:
                raise InvalidDataError("expected concept entry is invalid") from None
        native = ConceptReviewCommandV1(
            decision_id=command.command_id,
            review_id=command.review_id,
            expected_head=command.expected_head,
            expected_entry=expected_entry,
            candidate=VersionRef(id=command.candidate_id, version=command.candidate_version),
            action=command.action,
            reviewer_id=self._actor_id,
            note=command.note,
        )
        from nemu_graph.transport.workflow_runtime import open_workflow_service

        result = open_workflow_service(self._root).concept_decide(
            command.run_id, command.interrupt_id, native
        )
        return result.model_dump(mode="json")

    def _review_decision(self, command: ReviewDecisionCommandV1) -> dict[str, object]:
        repository = RevisionReviewRepository(self._workspace)
        round_record = repository.get_round(command.run_id, command.round)
        if round_record is None:
            raise NotFoundError("review round not found")
        prior = repository.get_decision(command.command_id)
        if prior is not None and (
            prior.run_id != command.run_id
            or prior.round != command.round
            or prior.interrupt_id != command.interrupt_id
            or prior.actor_id != self._actor_id
            or prior.candidate_id != command.candidate_id
            or prior.candidate_digest != command.candidate_digest
            or prior.action != command.action
            or prior.expected_head != command.expected_creative_head
            or prior.expected_parent != command.expected_incremental_revision_id
        ):
            raise WorkflowConflictError("review decision conflicts with prior use")
        edit: Any = None
        if command.edit is not None:
            try:
                edit = TypeAdapter(RevisionEditV1).validate_python(command.edit)  # type: ignore[arg-type]
            except ValueError:
                raise InvalidDataError("review edit is invalid") from None
        native = RevisionDecisionV1(
            decision_id=command.command_id,
            review_id=round_record.review_id,
            round=command.round,
            expected_creative_head=command.expected_creative_head,
            expected_incremental_revision_id=command.expected_incremental_revision_id,
            candidate_id=command.candidate_id,
            candidate_digest=command.candidate_digest,
            actor_id=self._actor_id,
            action=command.action,
            edit=edit,
        )
        from nemu_graph.transport.workflow_runtime import open_review_service

        status = open_review_service(self._root).decide(
            command.run_id, command.interrupt_id, native
        )
        return {
            "run_id": str(status.run_id),
            "status": status.status,
            "round": status.round,
            "review_id": None if status.review_id is None else str(status.review_id),
            "candidate_id": (None if status.candidate_id is None else str(status.candidate_id)),
        }

    def _concept_snapshot(self, command: ConceptSnapshotCommandV1) -> dict[str, object]:
        self._require_compatible(command.expected_head)
        bindings = self._reads.bindings
        preset = None if bindings is None else bindings.bindings.concept_preset
        receipts = []
        for sheet in command.sheets:
            snapshot_id = sheet.snapshot_id or command.snapshot_id
            receipt = self._receipts.require_snapshot(snapshot_id)
            if receipt.project_id != self._reads.project_id:
                raise NotFoundError("concept snapshot was not found")
            receipts.append((sheet, receipt))
        if preset is None:
            if not receipts:
                raise InvalidDataError("concept snapshot has no sheets")
            return {
                "snapshot_id": str(receipts[0][1].snapshot_id),
                "blob_id": str(receipts[0][1].blob_id),
                "sha256": receipts[0][1].sha256,
                "size_bytes": receipts[0][1].size_bytes,
                "status": "staged",
                "sheets": len(command.sheets),
            }
        if command.round != 0:
            raise InvalidDataError("fresh concept snapshots start at round 0")

        alternatives: dict[str, dict[str, object]] = {}
        for sheet, receipt in receipts:
            key = str(sheet.alternative_key)
            alternative = alternatives.setdefault(
                key,
                {
                    "key": key,
                    "label": f"Artist {key[:8]}",
                    "description": "Artist supplied reference",
                    "sheets": [],
                },
            )
            sheets = alternative["sheets"]
            assert isinstance(sheets, list)
            sheets.append(
                {
                    "kind": sheet.sheet_kind,
                    "path": receipt.blob_path,
                    "sha256": receipt.sha256,
                }
            )
        manifest = {
            "schema_version": 1,
            "rounds": [
                {
                    "round": 0,
                    "alternatives": sorted(
                        alternatives.values(), key=lambda item: str(item["key"])
                    ),
                }
            ],
        }
        manifest_bytes = json.dumps(
            manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        relative = f"visual_bible/inputs/{command.command_id}-media.json"
        try:
            path = owned_path(self._workspace.root, relative)
        except InvalidDataError:
            raise InvalidDataError("concept snapshot path is invalid") from None
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.write_bytes(manifest_bytes)
            from nemu_graph.transport.workflow_runtime import (
                ConceptStartOptions,
                open_workflow_service,
                start_concept_workflow,
            )

            options = ConceptStartOptions(
                command.run_id,
                self._reads.project_id,
                command.chapter_id,
                command.expected_head,
                preset.story_plan_id,
                preset.planner,
                "artist",
                concept_input=preset.concept_input_path,
                fixture_replies=preset.fixture_replies_path,
                media_input=relative,
                retry_budget=preset.retry_budget,
                expected_media_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
            )
            status = start_concept_workflow(self._root, options, open_workflow_service(self._root))
        finally:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        return {
            "run_id": str(command.run_id),
            "snapshot_id": str(receipts[0][1].snapshot_id),
            "media_input": relative,
            "status": getattr(status, "status", "started"),
            "round": command.round,
        }


def receipt_to_job(receipt: CommandReceipt) -> JobPhaseV1:
    return JobPhaseV1(
        command_id=receipt.command_id,
        kind=receipt.operation,
        phase=receipt.phase,  # type: ignore[arg-type]
        stage=receipt.stage,
        progress=receipt.progress,
        retryable=receipt.retryable,
        result=receipt.result,
        error_code=receipt.error_code,
        poll_after_ms=750,
    )


def snapshot_receipt_view(receipt: SnapshotReceipt) -> SnapshotReceiptV1:
    return SnapshotReceiptV1(
        snapshot_id=receipt.snapshot_id,
        sha256=receipt.sha256,
        size_bytes=receipt.size_bytes,
        media_type="image/png",
        disposition="staged",
    )


__all__ = ["LocalApiCommands", "receipt_to_job", "snapshot_receipt_view"]
