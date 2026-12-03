"""v1-14 delivery façades for build, revise, and export."""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import UUID

from nemu_graph.domain.page_composition import (
    PageExportDraftSelectionRequestV1,
    PageExportPageRequestV1,
    PageExportRequestV1,
    PageExportResultV1,
)
from nemu_graph.domain.render_drafts import RenderJobV1
from nemu_graph.errors import InvalidDataError, PageExportError
from nemu_graph.repositories.page_export_inputs import PageExportInputRepository
from nemu_graph.repositories.page_exports import PageExportRepository
from nemu_graph.repositories.project_state_gate import project_state_write_gate
from nemu_graph.repositories.render_artifacts import FilesystemRenderArtifactStore
from nemu_graph.repositories.render_jobs import SQLiteRenderJobStore
from nemu_graph.repositories.revision_reviews import RevisionReviewRepository
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.services.revision_review_runs import ReviewStatus

_LOGGER = logging.getLogger("nemu_graph.transport.mvp_delivery")

BuildMode = Literal["structural", "visual"]
StructuralPreset = Literal["manga", "compact"]


@dataclass(frozen=True, slots=True)
class BuildOptions:
    mode: BuildMode
    direction_id: str | None = None
    preset: StructuralPreset = "manga"
    structural_manifest_id: str | None = None
    page: int | None = None
    panel_id: UUID | None = None
    draft_id: UUID | None = None
    recipe_id: str = "baseline-v1"
    model: str | None = None
    model_version: str | None = None
    seed: int | None = None
    width: int | None = None
    height: int | None = None
    regenerate_from: UUID | None = None


def _render_payload(job: RenderJobV1) -> dict[str, object]:
    return {
        "draft_id": str(job.draft_id),
        "prompt_id": str(job.prompt_id),
        "target_kind": job.target_kind,
        "state": job.state,
        "parent_draft_id": (None if job.parent_draft_id is None else str(job.parent_draft_id)),
        "manifest_id": job.manifest_id,
        "media_id": job.media_sha256,
        "last_code": job.last_code,
        "cancel_requested": job.cancel_requested,
        "cancel_acknowledged": job.cancel_acknowledged,
    }


def build_project(
    project_root: Path,
    options: BuildOptions,
    *,
    env_file: Path | None = None,
) -> dict[str, object]:
    """Run one explicit structural or visual build mode."""

    from nemu_graph.transport.render_runtime import RenderStartOptions, render_start
    from nemu_graph.transport.workflow_runtime import export_structural_nemu

    if options.mode == "structural":
        if options.direction_id is None:
            raise InvalidDataError("--direction-id is required for structural builds")
        if any(
            value is not None
            for value in (
                options.structural_manifest_id,
                options.page,
                options.panel_id,
                options.draft_id,
                options.model,
                options.model_version,
                options.seed,
                options.width,
                options.height,
                options.regenerate_from,
            )
        ):
            raise InvalidDataError("visual build flags are not valid for structural mode")
        structural_result = export_structural_nemu(
            project_root,
            direction_id=options.direction_id,
            preset=options.preset,
        )
        _LOGGER.info(
            "mvp structural build published",
            extra={
                "event": "mvp_build_published",
                "command": "build",
                "mode": "structural",
                "manifest_id": structural_result.manifest_id,
            },
        )
        return {
            "manifest_id": structural_result.manifest_id,
            "manifest_path": structural_result.manifest_path,
            "page_count": len(structural_result.manifest.pages),
        }

    if options.mode != "visual":
        raise InvalidDataError("build mode is invalid")
    if options.direction_id is not None:
        raise InvalidDataError("visual builds derive direction from the verified manifest")
    required = {
        "structural-manifest-id": options.structural_manifest_id,
        "page": options.page,
        "panel-id": options.panel_id,
        "draft-id": options.draft_id,
        "model": options.model,
        "model-version": options.model_version,
        "seed": options.seed,
        "width": options.width,
        "height": options.height,
    }
    missing = [name for name, value in required.items() if value is None]
    if missing:
        raise InvalidDataError("visual build selectors are incomplete")
    assert options.structural_manifest_id is not None
    assert options.page is not None
    assert options.panel_id is not None
    assert options.draft_id is not None
    assert options.model is not None
    assert options.model_version is not None
    assert options.seed is not None
    assert options.width is not None
    assert options.height is not None
    if options.page < 1:
        raise InvalidDataError("render page is invalid")

    repository = StructuralExportRepository(Workspace(project_root))
    manifest = repository.read_manifest(options.structural_manifest_id)
    if not any(page.page_number == options.page for page in manifest.pages):
        raise InvalidDataError("render page is not part of the structural manifest")
    layout = repository.read_page_layout(options.structural_manifest_id, options.page)
    if not any(panel.panel_id == options.panel_id for panel in layout.panels):
        raise InvalidDataError("render panel is not part of the selected page")

    from nemu_graph.domain.render_drafts import PanelRenderTargetV1

    target = PanelRenderTargetV1(
        direction_id=manifest.direction_id,
        structural_manifest_id=options.structural_manifest_id,
        page_number=options.page,
        panel_id=options.panel_id,
    )
    render_result = render_start(
        project_root,
        RenderStartOptions(
            draft_id=options.draft_id,
            target=target,
            recipe_id=options.recipe_id,
            model=options.model,
            model_version=options.model_version,
            seed=options.seed,
            width=options.width,
            height=options.height,
            parent_draft_id=options.regenerate_from,
        ),
        env_file=env_file,
    )
    _LOGGER.info(
        "mvp visual build observed",
        extra={
            "event": "mvp_build_selected",
            "command": "build",
            "mode": "visual",
            "page_number": options.page,
            "draft_id": str(options.draft_id),
        },
    )
    return _render_payload(render_result.job)


def revise_project(
    project_root: Path, request_file: str, *, env_file: Path | None = None
) -> ReviewStatus:
    """Start one scoped review; the persisted policy follows the request pins."""

    from nemu_graph.repositories.revision_review_inputs import read_review_start
    from nemu_graph.transport.workflow_runtime import start_review

    start, _baseline = read_review_start(project_root, request_file)
    policy = "deferred" if start.render is not None else "disabled"
    status = start_review(project_root, request_file, render_policy=policy)
    del env_file
    return status


def _accepted_fail(code: str, message: str) -> PageExportError:
    return PageExportError(code, message)


def _delivery_selection(payload: bytes) -> dict[str, object]:
    try:
        document = json.loads(payload)
    except (TypeError, ValueError):
        raise _accepted_fail("invalid_data", "accepted delivery selection is invalid") from None
    if not isinstance(document, dict) or document.get("schema_version") != 1:
        raise _accepted_fail("invalid_data", "accepted delivery selection is invalid")
    if not isinstance(document.get("changed"), list):
        raise _accepted_fail("invalid_data", "accepted delivery selection is invalid")
    return document


def _verify_changed_drafts(root: Path, changed: list[object]) -> dict[tuple[str, str], str]:
    selection: dict[tuple[str, str], str] = {}
    job_store = SQLiteRenderJobStore(Workspace(root))
    artifact_store = FilesystemRenderArtifactStore(Workspace(root))
    for raw in changed:
        if not isinstance(raw, dict):
            raise _accepted_fail("invalid_data", "accepted delivery selection is invalid")
        try:
            page_id = str(raw["page_id"])
            panel_id = str(raw["panel_id"])
            draft_id = UUID(str(raw["draft_id"]))
            media_sha = str(raw["media_sha256"])
        except (KeyError, TypeError, ValueError):
            raise _accepted_fail("invalid_data", "accepted delivery selection is invalid") from None
        job = job_store.get(draft_id)
        if job is None or job.state != "published" or job.media_sha256 != media_sha:
            raise _accepted_fail(
                "invalid_data", "accepted panel draft is not published or has changed"
            )
        if job.manifest_id is None:
            raise _accepted_fail("invalid_data", "accepted panel draft has no manifest")
        media = artifact_store.read_published_media(job, media_sha)
        if hashlib.sha256(media).hexdigest() != media_sha:
            raise _accepted_fail("invalid_data", "accepted panel media digest does not match")
        selection[(page_id, panel_id)] = str(draft_id)
    return selection


def _request_from_baseline(
    *,
    caller: PageExportRequestV1,
    baseline: object,
    changed: dict[tuple[str, str], str],
    page_number: int | None,
) -> PageExportRequestV1:
    caller_pages = {str(page.page_id): page for page in caller.pages}
    selected = [
        page
        for page in baseline.pages  # type: ignore[attr-defined]
        if page_number is None or page.page_number == page_number
    ]
    if not selected:
        raise _accepted_fail("not_found", "accepted export page not found")
    rows: list[PageExportPageRequestV1] = []
    for page in selected:
        page_id = str(page.page_id)
        caller_page = caller_pages.get(page_id)
        caller_overlays = () if caller_page is None else caller_page.overlays
        expected_overlays = {
            (
                str(item.overlay_id),
                None if item.panel_id is None else str(item.panel_id),
                item.sha256,
            )
            for item in page.overlays
        }
        actual_overlays = {
            (
                str(item.overlay_id),
                None if item.panel_id is None else str(item.panel_id),
                item.sha256,
            )
            for item in caller_overlays
        }
        if actual_overlays != expected_overlays:
            raise _accepted_fail(
                "invalid_data", "accepted export must preserve the original artist overlays"
            )
        baseline_drafts = {str(item.panel_id): str(item.draft_id) for item in page.drafts}
        caller_drafts = (
            {}
            if caller_page is None
            else {str(item.panel_id): str(item.draft_id) for item in caller_page.drafts}
        )
        for panel_id, draft_id in caller_drafts.items():
            if (page_id, panel_id) in changed:
                continue
            if baseline_drafts.get(panel_id) != draft_id:
                raise _accepted_fail(
                    "invalid_data", "accepted export caller changed an untouched draft"
                )
        selected_drafts: list[PageExportDraftSelectionRequestV1] = []
        for panel_id in page.reading_order:
            draft = changed.get((page_id, str(panel_id)), baseline_drafts.get(str(panel_id)))
            if draft is not None:
                selected_drafts.append(
                    PageExportDraftSelectionRequestV1(
                        panel_id=panel_id,
                        draft_id=UUID(draft),
                    )
                )
        rows.append(
            PageExportPageRequestV1(
                page_id=page.page_id,
                drafts=tuple(selected_drafts),
                overlays=caller_overlays,
            )
        )
    return PageExportRequestV1(font=caller.font, pages=tuple(rows))


def _require_accepted_pointer(
    reviews: RevisionReviewRepository,
    chapter_id: UUID,
    accepted_review_id: UUID,
    accepted_manifest_sha256: str,
) -> None:
    current = reviews.accepted(chapter_id)
    if (
        current is None
        or current.revision_id != accepted_review_id
        or current.manifest_digest != accepted_manifest_sha256
    ):
        raise _accepted_fail("workflow_conflict", "accepted review pointer changed")


def export_accepted_pages(
    project_root: Path,
    *,
    structural_manifest_id: str,
    inputs_path: str,
    accepted_review_id: UUID,
    accepted_manifest_sha256: str,
    page_number: int | None = None,
) -> PageExportResultV1:
    """Export the accepted panel selection over the verified baseline delivery."""

    from nemu_graph.transport.page_export_runtime import export_pages

    workspace = Workspace(project_root)
    structural = StructuralExportRepository(workspace).read_manifest(structural_manifest_id)
    reviews = RevisionReviewRepository(workspace)
    accepted = reviews.accepted(structural.chapter_id)
    if (
        accepted is None
        or accepted.revision_id != accepted_review_id
        or accepted.manifest_digest != accepted_manifest_sha256
    ):
        raise _accepted_fail("invalid_data", "accepted review pointer does not match")
    candidate = reviews.get_candidate(accepted.revision_id)
    if candidate is None:
        raise _accepted_fail("not_found", "accepted review candidate is missing")
    manifest, _ = candidate
    if manifest.chapter_id != structural.chapter_id:
        raise _accepted_fail("invalid_data", "accepted review belongs to another chapter")
    member = next(
        (item for item in manifest.members if item.member_id == "delivery-selection"),
        None,
    )
    if member is None:
        raise _accepted_fail(
            "invalid_data", "accepted review has no delivery selection; export is unsupported"
        )
    selection = _delivery_selection(reviews.read_member(accepted.revision_id, "delivery-selection"))
    try:
        baseline_export_id = str(selection["baseline_export_id"])
        baseline_structural = str(selection["baseline_structural_manifest_id"])
        raw_changed = selection["changed"]
    except KeyError:
        raise _accepted_fail("invalid_data", "accepted delivery selection is incomplete") from None
    if not isinstance(raw_changed, list):
        raise _accepted_fail("invalid_data", "accepted delivery selection is invalid")
    if not raw_changed:
        raise _accepted_fail("invalid_data", "accepted review has no exported panel regeneration")
    if baseline_structural != structural_manifest_id:
        raise _accepted_fail(
            "invalid_data", "accepted delivery does not inherit the requested structural layout"
        )
    exports = PageExportRepository(workspace)
    baseline, _baseline_bytes = exports.read_verified(baseline_export_id)
    if page_number is None and len(baseline.pages) != len(structural.pages):
        raise _accepted_fail(
            "invalid_data", "full accepted export requires the complete original export"
        )
    caller = PageExportInputRepository(workspace).read_request(inputs_path)
    changed = _verify_changed_drafts(project_root, raw_changed)
    request = _request_from_baseline(
        caller=caller,
        baseline=baseline,
        changed=changed,
        page_number=page_number,
    )
    return export_pages(
        project_root,
        structural_manifest_id=structural_manifest_id,
        request=request,
        page_number=page_number,
        before_publish=lambda: _require_accepted_pointer(
            reviews,
            structural.chapter_id,
            accepted_review_id,
            accepted_manifest_sha256,
        ),
        publish_gate=lambda: project_state_write_gate(workspace),
    )


def emit(payload: dict[str, object]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


__all__ = ["BuildOptions", "build_project", "export_accepted_pages", "revise_project"]
