"""Pure projection of verified direction evidence into layout inputs."""

from __future__ import annotations

from nemu_graph.domain.panel_direction import (
    DirectionPageSeedV1,
    PageDirectionV1,
    PanelDirectionManifestV1,
    PanelDirectionV1,
    direction_text_kind,
)
from nemu_graph.domain.story_plan import StoryPlan
from nemu_graph.domain.structural_nemu import (
    ProjectedBlockingV1,
    ProjectedEyelineV1,
    ProjectedPanelV1,
    ProjectedTextV1,
    StructuralChapterInputV1,
    StructuralPageInputV1,
    StructuralPreset,
    StructuralSourcePageV1,
    structural_page_id,
    structural_text_id,
)


def _inconsistent() -> ValueError:
    return ValueError("structural input provenance is inconsistent")


def _verify_page_scope(
    manifest: PanelDirectionManifestV1,
    page: PageDirectionV1,
    seed: DirectionPageSeedV1,
) -> None:
    for value in (page, seed):
        if (
            value.project_id != manifest.project_id
            or value.chapter_id != manifest.chapter_id
            or value.base_revision_id != manifest.base_revision_id
            or value.story_plan_id != manifest.story_plan_id
            or value.continuity_id != manifest.continuity_id
        ):
            raise _inconsistent()
    if page.visual_revision_id != manifest.visual_revision_id:
        raise _inconsistent()
    if seed.visual_revision_id != manifest.visual_revision_id:
        raise _inconsistent()
    if page.page_number != seed.page_number or page.page_count != seed.page_count:
        raise _inconsistent()
    if page.reveal_event_ids != seed.reveal_event_ids:
        raise _inconsistent()


def _verify_plan_scope(manifest: PanelDirectionManifestV1, plan: StoryPlan) -> None:
    if (
        plan.project_id != manifest.project_id
        or plan.chapter_id != manifest.chapter_id
        or plan.base_revision_id != manifest.base_revision_id
    ):
        raise _inconsistent()


def _verify_beats(
    page: PageDirectionV1,
    seed: DirectionPageSeedV1,
    plan: StoryPlan,
) -> tuple[int, ...]:
    plan_page = plan.pages[page.page_number - 1]
    if plan_page.page_number != page.page_number:
        raise _inconsistent()
    if page.page_count != len(plan.pages) or seed.page_count != len(plan.pages):
        raise _inconsistent()
    if plan_page.reveal_event_ids != page.reveal_event_ids:
        raise _inconsistent()
    if [beat.beat_id for beat in page.beats] != list(plan_page.beat_ids):
        raise _inconsistent()
    if [beat.beat_id for beat in seed.beats] != list(plan_page.beat_ids):
        raise _inconsistent()

    plan_beats = {beat.beat_id: beat for beat in plan.beats}
    expected_events: list[int] = []
    for beat_id in plan_page.beat_ids:
        record = plan_beats.get(beat_id)
        if record is None:
            raise _inconsistent()
        expected_events.extend(record.event_ids)
        direction_beat = next((beat for beat in page.beats if beat.beat_id == beat_id), None)
        seed_beat = next((beat for beat in seed.beats if beat.beat_id == beat_id), None)
        if direction_beat is None or seed_beat is None:
            raise _inconsistent()
        if direction_beat.event_ids != record.event_ids:
            raise _inconsistent()
        if seed_beat.event_ids != record.event_ids:
            raise _inconsistent()
    return tuple(expected_events)


def _verify_ledger(
    page: PageDirectionV1,
    seed: DirectionPageSeedV1,
    plan: StoryPlan,
    expected_events: tuple[int, ...],
) -> None:
    expected = sorted(
        (line for line in plan.dialogue if line.event_id in set(expected_events)),
        key=lambda line: line.event_id,
    )
    if len(seed.text_ledger) != len(expected):
        raise _inconsistent()
    for entry, line in zip(seed.text_ledger, expected, strict=True):
        if entry.event_id != line.event_id:
            raise _inconsistent()
        if entry.speaker != line.speaker or entry.payload != line.payload:
            raise _inconsistent()
        if entry.sha256 != line.sha256:
            raise _inconsistent()
        if entry.kind != direction_text_kind(line.speaker):
            raise _inconsistent()

    allocations = [allocation for panel in page.panels for allocation in panel.text_allocations]
    if len(allocations) != len(seed.text_ledger):
        raise _inconsistent()
    for allocation, entry in zip(allocations, seed.text_ledger, strict=True):
        if (
            allocation.event_id != entry.event_id
            or allocation.kind != entry.kind
            or allocation.text != entry.payload
            or allocation.sha256 != entry.sha256
        ):
            raise _inconsistent()


def _location_present(
    page: PageDirectionV1,
    panel: PanelDirectionV1,
) -> bool:
    if page.schema_version >= 2:
        if panel.segment is None:
            raise _inconsistent()
        selected = next(
            (segment for segment in page.segments if segment.alias == panel.segment),
            None,
        )
        if selected is None:
            raise _inconsistent()
        return selected.location_id is not None
    first_beat = panel.beat_ids[0]
    snapshot = next((item for item in page.continuity if item.beat_id == first_beat), None)
    return snapshot is not None and snapshot.location_id is not None


def _project_page(
    *,
    manifest: PanelDirectionManifestV1,
    page: PageDirectionV1,
    seed: DirectionPageSeedV1,
    plan: StoryPlan,
    preset: StructuralPreset,
) -> StructuralPageInputV1:
    _verify_page_scope(manifest, page, seed)
    expected_events = _verify_beats(page, seed, plan)
    _verify_ledger(page, seed, plan, expected_events)

    page_id = structural_page_id(manifest.chapter_id, page.page_number)
    ledger = list(seed.text_ledger)
    cursor = 0
    panels: list[ProjectedPanelV1] = []
    regions_by_panel = {
        panel.id: {region.ordinal: region for region in panel.regions} for panel in page.panels
    }
    for panel in page.panels:
        texts: list[ProjectedTextV1] = []
        for allocation in panel.text_allocations:
            cursor += 1
            region = regions_by_panel[panel.id].get(allocation.region_ordinal)
            if region is None or region.kind != allocation.kind:
                raise _inconsistent()
            texts.append(
                ProjectedTextV1(
                    text_id=structural_text_id(page_id, allocation.event_id),
                    event_id=allocation.event_id,
                    kind=allocation.kind,
                    text=allocation.text,
                    sha256=allocation.sha256,
                    region_ordinal=allocation.region_ordinal,
                    preference=region.preference,
                )
            )
        panels.append(
            ProjectedPanelV1(
                panel_id=panel.id,
                beat_ids=panel.beat_ids,
                role=panel.role,
                shot_scale=panel.shot_scale,
                camera_angle=panel.camera_angle,
                emphasis=panel.emphasis,
                location_present=_location_present(page, panel),
                blocking=tuple(
                    ProjectedBlockingV1(
                        subject_key=entry.subject_key,
                        lane=entry.lane,
                        depth=entry.depth,
                    )
                    for entry in panel.blocking
                ),
                eyelines=tuple(
                    ProjectedEyelineV1(
                        subject_key=entry.subject_key,
                        look=entry.look,
                        target_subject_key=entry.target_subject_key,
                    )
                    for entry in panel.eyelines
                ),
                texts=tuple(texts),
            )
        )
    if cursor != len(ledger):
        raise _inconsistent()
    return StructuralPageInputV1(
        project_id=manifest.project_id,
        chapter_id=manifest.chapter_id,
        page_id=page_id,
        page_number=page.page_number,
        page_count=len(plan.pages),
        preset=preset,
        panels=tuple(panels),
    )


def project_structural_page(
    *,
    manifest: PanelDirectionManifestV1,
    page: PageDirectionV1,
    seed: DirectionPageSeedV1,
    plan: StoryPlan,
    preset: StructuralPreset,
) -> StructuralPageInputV1:
    """Verify and project one selected page without touching sibling pages."""

    _verify_plan_scope(manifest, plan)
    if page.page_number < 1 or page.page_number > len(plan.pages):
        raise _inconsistent()
    return _project_page(
        manifest=manifest,
        page=page,
        seed=seed,
        plan=plan,
        preset=preset,
    )


def project_structural_inputs(
    *,
    manifest: PanelDirectionManifestV1,
    pages: tuple[PageDirectionV1, ...],
    seeds: tuple[DirectionPageSeedV1, ...],
    plan: StoryPlan,
    preset: StructuralPreset,
) -> StructuralChapterInputV1:
    """Verify and project one completed direction into ordered layout inputs."""

    if len(manifest.pages) != len(pages) or len(manifest.pages) != len(seeds):
        raise _inconsistent()
    _verify_plan_scope(manifest, plan)
    projected: list[StructuralPageInputV1] = []
    source_pages: list[StructuralSourcePageV1] = []
    for ref, page, seed in zip(manifest.pages, pages, seeds, strict=True):
        if ref.page_number != page.page_number or ref.page_number != seed.page_number:
            raise _inconsistent()
        projected.append(
            _project_page(
                manifest=manifest,
                page=page,
                seed=seed,
                plan=plan,
                preset=preset,
            )
        )
        source_pages.append(
            StructuralSourcePageV1(
                page_number=ref.page_number,
                page_id=projected[-1].page_id,
                source_page_sha256=ref.page_sha256,
                source_seed_sha256=ref.seed_sha256,
            )
        )
    return StructuralChapterInputV1(
        project_id=manifest.project_id,
        chapter_id=manifest.chapter_id,
        base_revision_id=manifest.base_revision_id,
        direction_id=_manifest_digest(manifest),
        story_plan_id=manifest.story_plan_id,
        preset=preset,
        source_pages=tuple(source_pages),
        pages=tuple(projected),
    )


def _manifest_digest(manifest: PanelDirectionManifestV1) -> str:
    from nemu_graph.domain.panel_direction import (
        encode_panel_direction_manifest,
        manifest_digest,
    )

    return manifest_digest(encode_panel_direction_manifest(manifest))


__all__ = ["project_structural_inputs", "project_structural_page"]
