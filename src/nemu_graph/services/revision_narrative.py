"""Authored narrative edits over a verified StoryPlan.

The edit is a pure, deterministic transformation: it preserves untouched
events, scenes and pages, rebuilds only the affected beat/page membership, and
re-runs the existing StoryPlan validation before returning a new immutable plan.
"""

from __future__ import annotations

from nemu_graph.domain.incremental_review import (
    PageAssignmentV1,
    StoryBeatEditV1,
)
from nemu_graph.domain.story_plan import (
    StoryBeatRecord,
    StoryPageRecord,
    StoryPlan,
)
from nemu_graph.errors import InvalidDataError


def apply_story_beat_plan(plan: StoryPlan, edit: StoryBeatEditV1) -> StoryPlan:
    """Apply one authored beat change and return a revalidated StoryPlan."""

    scene = next(
        (item for item in plan.scenes if item.scene_id == edit.scene_id), None
    )
    if scene is None:
        raise InvalidDataError("story beat scene is not in scope")
    if edit.emphasis is not None:
        return _apply_emphasis(plan, scene.event_start, scene.event_end, edit)
    return _apply_partition(plan, scene.event_start, scene.event_end, edit)


def _apply_emphasis(
    plan: StoryPlan,
    event_start: int,
    event_end: int,
    edit: StoryBeatEditV1,
) -> StoryPlan:
    beats: list[StoryBeatRecord] = []
    changed = False
    for beat in plan.beats:
        if beat.beat_id != edit.beat_id:
            beats.append(beat)
            continue
        if not all(event_start <= event <= event_end for event in beat.event_ids):
            raise InvalidDataError("story beat is not in the selected scene")
        beats.append(beat.model_copy(update={"emphasis": edit.emphasis}))
        changed = True
    if not changed:
        raise InvalidDataError("story beat is not in scope")
    return _revalidate(plan.model_copy(update={"beats": tuple(beats)}))


def _apply_partition(
    plan: StoryPlan,
    event_start: int,
    event_end: int,
    edit: StoryBeatEditV1,
) -> StoryPlan:
    scene_events = tuple(range(event_start, event_end + 1))
    flattened = tuple(
        event for entry in edit.partition for event in entry.event_ids
    )
    if sorted(flattened) != list(scene_events):
        raise InvalidDataError("story beat partition does not cover the scene")
    for entry in edit.partition:
        if entry.event_ids != tuple(sorted(set(entry.event_ids))):
            raise InvalidDataError("story beat partition is not ordered")
        if entry.event_ids[-1] - entry.event_ids[0] != len(entry.event_ids) - 1:
            raise InvalidDataError("story beat partition must be contiguous")

    old_scene_beats = {
        beat.beat_id
        for beat in plan.beats
        if all(event_start <= event <= event_end for event in beat.event_ids)
    }
    if not old_scene_beats:
        raise InvalidDataError("story beat scene has no beats")
    if any(
        page.reveal_beat_id is not None
        for page in plan.pages
        if old_scene_beats.intersection(page.beat_ids)
    ):
        raise InvalidDataError("story beat partition requires an explicit reveal edit")

    anchors = {anchor.event_id: anchor for anchor in plan.events}
    new_beats = tuple(
        StoryBeatRecord(
            beat_id=entry.beat_id,
            event_ids=entry.event_ids,
            spans=tuple(anchors[event].span for event in entry.event_ids),
            emphasis=entry.emphasis or "normal",
        )
        for entry in edit.partition
    )
    if not _sorted_by_first_event(new_beats):
        raise InvalidDataError("story beat partition is not in source order")

    first_index = next(
        index
        for index, beat in enumerate(plan.beats)
        if beat.beat_id in old_scene_beats
    )
    last_index = max(
        index
        for index, beat in enumerate(plan.beats)
        if beat.beat_id in old_scene_beats
    )
    beats = (
        plan.beats[:first_index] + new_beats + plan.beats[last_index + 1 :]
    )
    if not _sorted_by_first_event(beats):
        raise InvalidDataError("story beat partition crosses another scene")

    page_of_beat = _page_assignment(plan, old_scene_beats, edit.page_assignments)
    pages = _rebuild_pages(beats, page_of_beat)
    return _revalidate(
        plan.model_copy(update={"beats": tuple(beats), "pages": pages})
    )


def _sorted_by_first_event(beats: tuple[StoryBeatRecord, ...]) -> bool:
    return all(
        previous.event_ids[0] < current.event_ids[0]
        for previous, current in zip(beats, beats[1:], strict=False)
    )


def _page_assignment(
    plan: StoryPlan,
    old_scene_beats: set[str],
    assignments: tuple[PageAssignmentV1, ...],
) -> dict[str, int]:
    page_by_beat: dict[str, int] = {}
    for page in plan.pages:
        for beat_id in page.beat_ids:
            if beat_id not in old_scene_beats:
                page_by_beat[beat_id] = page.page_number
    known_pages = {page.page_number for page in plan.pages}
    for assignment in assignments:
        if assignment.page_number not in known_pages:
            raise InvalidDataError("story beat page assignment is unknown")
        for beat_id in assignment.beat_ids:
            if beat_id in page_by_beat:
                raise InvalidDataError("story beat page assignment is duplicated")
            page_by_beat[beat_id] = assignment.page_number
    return page_by_beat


def _rebuild_pages(
    beats: tuple[StoryBeatRecord, ...], page_of_beat: dict[str, int]
) -> tuple[StoryPageRecord, ...]:
    grouped: list[list[str]] = []
    numbers: list[int] = []
    for beat in beats:
        number = page_of_beat.get(beat.beat_id)
        if number is None:
            raise InvalidDataError("story beat is not assigned to a page")
        if not numbers or numbers[-1] != number:
            if numbers and number < numbers[-1]:
                raise InvalidDataError("story beat pages are out of order")
            numbers.append(number)
            grouped.append([])
        grouped[-1].append(beat.beat_id)
    if numbers != list(range(1, len(numbers) + 1)):
        raise InvalidDataError("story beat pages are not contiguous")
    return tuple(
        StoryPageRecord(page_number=index, beat_ids=tuple(beat_ids))
        for index, beat_ids in enumerate(grouped, start=1)
    )


def _revalidate(plan: StoryPlan) -> StoryPlan:
    try:
        return StoryPlan.model_validate(plan.model_dump(mode="json"))
    except ValueError:
        raise InvalidDataError("story beat edit changes plan invariants") from None


__all__ = ["apply_story_beat_plan"]
