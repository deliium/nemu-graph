"""Verified round-zero review baselines from published project artifacts.

The builder is a composition-root concern: it reads the published direction,
structural layout, story plan and optional layered page export through their
verified stores, projects them into the review snapshot, and never accepts a
hand-authored replacement.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from nemu_graph.domain.incremental_review import PublishedBaselineV1
from nemu_graph.domain.page_composition import PageExportManifestV1, PageExportPageV1
from nemu_graph.domain.panel_direction import (
    PageDirectionV1,
    PanelDirectionManifestV1,
    PanelDirectionV1,
)
from nemu_graph.domain.project_codec import encode_json
from nemu_graph.domain.story_plan import StoryBeatRecord, StoryPlan, StorySceneRecord
from nemu_graph.domain.structural_nemu import StructuralPageLayoutV1
from nemu_graph.errors import InvalidDataError, StorageError, WorkflowConflictError
from nemu_graph.repositories.page_exports import PageExportRepository
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.services.revision_dependencies import (
    ConceptSlotState,
    PageState,
    PanelState,
    RevisionSnapshot,
    SceneState,
    snapshot_payload,
)

StructuralPreset = Literal["manga", "compact"]


def _digest(*parts: object) -> str:
    payload = json.dumps(
        parts,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _model_digest(model: object) -> str:
    return hashlib.sha256(encode_json(model)).hexdigest()  # type: ignore[arg-type]


def _scene_beats(plan: StoryPlan, scene: StorySceneRecord) -> tuple[StoryBeatRecord, ...]:
    return tuple(
        beat
        for beat in plan.beats
        if any(scene.event_start <= event <= scene.event_end for event in beat.event_ids)
    )


def _direction_page(
    project_root: Path,
    direction_id: str,
    page_number: int,
) -> PageDirectionV1:
    from nemu_graph.transport.workflow_runtime import read_direction

    result = read_direction(project_root, direction_id=direction_id, page=page_number)
    if result.page is None:
        raise StorageError("review baseline direction page is missing")
    return result.page


def _scene_continuity_states(
    pages: Iterable[PageDirectionV1],
) -> dict[str, str]:
    states: dict[str, str] = {}
    for page in sorted(pages, key=lambda item: item.page_number):
        for snapshot in page.continuity:
            states[snapshot.scene_id] = _digest(
                snapshot.scene_id,
                snapshot.beat_id,
                snapshot.event_id,
                snapshot.state.model_dump(mode="json"),
            )
    return states


def _concept_slots(
    pages: Iterable[PageDirectionV1],
    page_ids_by_number: dict[int, str],
) -> tuple[ConceptSlotState, ...]:
    versions: dict[str, str] = {}
    digests: dict[str, str] = {}
    consumers: dict[str, set[str]] = {}
    for page in pages:
        page_id = page_ids_by_number[page.page_number]
        for pin in page.design_pins:
            slot = f"{pin.kind}:{pin.subject_id}" if pin.subject_id else pin.kind
            versions.setdefault(slot, str(pin.entry.version))
            digests.setdefault(slot, pin.sha256)
            consumers.setdefault(slot, set()).add(page_id)
        for text in page.design_text:
            slot = f"{text.kind}:{text.subject_id}" if text.subject_id else text.kind
            if slot in digests:
                continue
            versions.setdefault(slot, "0" if text.entry is None else str(text.entry.version))
            digests.setdefault(
                slot,
                hashlib.sha256(
                    json.dumps(
                        {
                            "slot": slot,
                            "text": text.text,
                            "origin": text.origin,
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest(),
            )
            consumers.setdefault(slot, set()).add(page_id)
    return tuple(
        ConceptSlotState(
            slot=slot,
            version=versions[slot],
            digest=digests[slot],
            consumers=tuple(sorted(consumers.get(slot, ()))),
        )
        for slot in sorted(digests)
    )


def _prompt_projection(panel: PanelDirectionV1) -> str:
    return _digest(
        panel.action_focus,
        panel.emotional_intent,
        panel.role,
        panel.shot_scale,
        panel.camera_angle,
        panel.emphasis,
        panel.pacing,
        panel.turn_out,
        panel.reveal,
        panel.incoming_transition,
        panel.axis,
    )


def _page_state(
    layout: StructuralPageLayoutV1,
    direction: PageDirectionV1,
    export_page: PageExportPageV1 | None,
) -> PageState:
    panel_direction = {panel.id: panel for panel in direction.panels}
    drafts = {} if export_page is None else {item.panel_id: item for item in export_page.drafts}
    panel_overlays = (
        {}
        if export_page is None
        else {item.panel_id: item.sha256 for item in export_page.overlays if item.panel_id}
    )
    page_overlay = (
        None
        if export_page is None
        else next(
            (item.sha256 for item in export_page.overlays if item.panel_id is None),
            None,
        )
    )
    panels: list[PanelState] = []
    for panel in layout.panels:
        directed = panel_direction.get(panel.panel_id)
        if directed is None:
            raise StorageError("review baseline panel direction is missing")
        draft = drafts.get(panel.panel_id)
        panels.append(
            PanelState(
                panel_id=str(panel.panel_id),
                page_id=str(layout.page_id),
                page_number=layout.page_number,
                beat_ids=panel.beat_ids,
                direction_digest=_model_digest(directed),
                prompt_digest=_prompt_projection(directed),
                generation_digest=None if draft is None else draft.sha256,
                crop_digest=None,
                overlay_digest=panel_overlays.get(panel.panel_id),
            )
        )
    page_scene = direction.beats[0].scene_id
    return PageState(
        page_id=str(layout.page_id),
        page_number=layout.page_number,
        scene_id=page_scene,
        template_id=layout.template_id,
        layout_digest=geometry_digest(layout),
        lettering_digest=lettering_digest(layout),
        panels=tuple(panels),
        overlay_digest=page_overlay,
    )


def geometry_digest(layout: StructuralPageLayoutV1) -> str:
    """Geometry-only identity: text placement never invalidates layout."""

    return _digest(
        "geometry",
        str(layout.page_id),
        layout.page_number,
        layout.template_id,
        layout.geometry.model_dump(mode="json"),
        [str(page_id) for page_id in layout.reading_order],
        [
            {
                "panel_id": str(panel.panel_id),
                "beat_ids": panel.beat_ids,
                "rect": panel.rect.model_dump(mode="json"),
                "normalized": panel.normalized.model_dump(mode="json"),
                "z_index": panel.z_index,
            }
            for panel in layout.panels
        ],
    )


def lettering_digest(layout: StructuralPageLayoutV1) -> str:
    """Source text and derived line placement for one page."""

    return _digest(
        "lettering",
        [
            {
                "text_id": str(item.text_id),
                "event_id": item.event_id,
                "kind": item.kind,
                "text": item.text,
                "sha256": item.sha256,
                "box": item.box.model_dump(mode="json"),
                "anchor": item.anchor,
                "lines": [line.model_dump(mode="json") for line in item.lines],
            }
            for panel in layout.panels
            for item in panel.texts
        ],
    )


def _snapshot_digest(
    plan: StoryPlan,
    scenes: tuple[SceneState, ...],
    pages: tuple[PageState, ...],
    slots: tuple[ConceptSlotState, ...],
    pins: tuple[str, ...],
) -> str:
    return _digest(
        "review-baseline",
        str(plan.project_id),
        str(plan.chapter_id),
        plan.source_sha256,
        pins,
        [
            {
                "scene_id": scene.scene_id,
                "event_ids": scene.event_ids,
                "beat_ids": scene.beat_ids,
                "narrative_digest": scene.narrative_digest,
                "incoming": scene.incoming_continuity_digest,
                "outgoing": scene.outgoing_continuity_digest,
            }
            for scene in scenes
        ],
        [asdict(page) for page in pages],
        [
            {
                "slot": slot.slot,
                "version": slot.version,
                "digest": slot.digest,
                "consumers": list(slot.consumers),
            }
            for slot in slots
        ],
    )


def build_published_review_baseline(
    project_root: Path,
    baseline: PublishedBaselineV1,
) -> bytes:
    """Derive and verify the round-zero snapshot from published artifacts."""

    from nemu_graph.transport.workflow_runtime import read_story_plan

    workspace = Workspace(project_root)
    structural_repository = StructuralExportRepository(workspace)
    try:
        structural = structural_repository.read_manifest(baseline.layout_id)
    except (InvalidDataError, StorageError):
        raise WorkflowConflictError("review structural baseline is not published") from None
    if (
        structural.direction_id != baseline.direction_id
        or structural.preset != baseline.preset
    ):
        raise WorkflowConflictError("review baseline lineage changed")
    try:
        direction_result = _direction_manifest(project_root, baseline.direction_id)
    except (InvalidDataError, StorageError):
        raise WorkflowConflictError("review direction baseline is not published") from None
    if (
        direction_result.project_id != structural.project_id
        or direction_result.chapter_id != structural.chapter_id
        or direction_result.base_revision_id != structural.base_revision_id
        or direction_result.story_plan_id != structural.story_plan_id
    ):
        raise WorkflowConflictError("review baseline lineage is inconsistent")
    try:
        plan = read_story_plan(project_root, plan_id=structural.story_plan_id).plan
    except (InvalidDataError, StorageError):
        raise WorkflowConflictError("review story plan baseline is not published") from None
    if (
        plan.project_id != structural.project_id
        or plan.chapter_id != structural.chapter_id
        or plan.base_revision_id != structural.base_revision_id
    ):
        raise WorkflowConflictError("review story plan baseline is inconsistent")

    export_manifest: PageExportManifestV1 | None = None
    if baseline.export_id is not None:
        try:
            export_manifest, _ = PageExportRepository(workspace).read_verified(
                baseline.export_id
            )
        except (InvalidDataError, StorageError):
            raise WorkflowConflictError("review export baseline is not published") from None
        if (
            export_manifest.project_id != structural.project_id
            or export_manifest.chapter_id != structural.chapter_id
            or export_manifest.base_revision_id != structural.base_revision_id
            or export_manifest.direction_id != baseline.direction_id
            or export_manifest.structural_manifest_id != baseline.layout_id
            or export_manifest.preset != baseline.preset
            or export_manifest.page_count != len(structural.pages)
        ):
            raise WorkflowConflictError("review export baseline is inconsistent")
    exports = (
        {}
        if export_manifest is None
        else {page.page_number: page for page in export_manifest.pages}
    )

    direction_pages: list[PageDirectionV1] = []
    pages: list[PageState] = []
    for reference in structural.pages:
        layout = structural_repository.read_page_layout(
            baseline.layout_id, reference.page_number
        )
        directed = _direction_page(project_root, baseline.direction_id, reference.page_number)
        if {panel.id for panel in directed.panels} != {
            panel.panel_id for panel in layout.panels
        }:
            raise WorkflowConflictError("review direction panel identity changed")
        direction_pages.append(directed)
        pages.append(_page_state(layout, directed, exports.get(reference.page_number)))
    if len(direction_pages) != len(structural.pages):
        raise StorageError("review baseline page count is inconsistent")

    continuity_states = _scene_continuity_states(direction_pages)
    incoming = _digest("start")
    scenes: list[SceneState] = []
    for scene in plan.scenes:
        beats = _scene_beats(plan, scene)
        outgoing = continuity_states.get(
            scene.scene_id,
            _digest(
                "scene",
                scene.scene_id,
                [beat.beat_id for beat in beats],
                [beat.event_ids for beat in beats],
            ),
        )
        scenes.append(
            SceneState(
                scene_id=scene.scene_id,
                event_ids=tuple(range(scene.event_start, scene.event_end + 1)),
                beat_ids=tuple(beat.beat_id for beat in beats),
                narrative_digest=_digest(
                    scene.scene_id,
                    scene.event_start,
                    scene.event_end,
                    [
                        {
                            "beat_id": beat.beat_id,
                            "event_ids": beat.event_ids,
                            "emphasis": beat.emphasis,
                        }
                        for beat in beats
                    ],
                ),
                incoming_continuity_digest=incoming,
                outgoing_continuity_digest=outgoing,
            )
        )
        incoming = outgoing
    if not scenes:
        raise StorageError("review baseline has no scenes")

    slots = _concept_slots(
        direction_pages,
        {reference.page_number: str(reference.page_id) for reference in structural.pages},
    )
    pins = (
        f"direction:{baseline.direction_id}",
        f"structural:{baseline.layout_id}",
        f"story-plan:{structural.story_plan_id}",
        f"continuity:{direction_result.continuity_id}",
        f"preset:{baseline.preset}",
        *((f"export:{baseline.export_id}",) if baseline.export_id else ()),
    )
    snapshot = RevisionSnapshot(
        project_id=structural.project_id,
        chapter_id=structural.chapter_id,
        creative_head=structural.base_revision_id,
        incremental_revision_id=None,
        source_digest=plan.source_sha256,
        revision_digest=_snapshot_digest(plan, tuple(scenes), tuple(pages), slots, pins),
        scenes=tuple(scenes),
        pages=tuple(pages),
        concept_slots=slots,
        pins=pins,
    )
    return json.dumps(
        snapshot_payload(snapshot),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _direction_manifest(
    project_root: Path, direction_id: str
) -> PanelDirectionManifestV1:
    from nemu_graph.transport.workflow_runtime import read_direction

    return read_direction(project_root, direction_id=direction_id).manifest


__all__ = [
    "build_published_review_baseline",
    "geometry_digest",
    "lettering_digest",
]
