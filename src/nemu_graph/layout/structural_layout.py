"""Deterministic lettering measurement, validation, and candidate selection."""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil, floor
from uuid import UUID

from nemu_graph.domain.incremental_review import (
    DialoguePlacementEditV1,
    LayoutEditV1,
)
from nemu_graph.domain.structural_nemu import (
    STRUCTURAL_CELL_BUDGET,
    STRUCTURAL_FONT_SIZE,
    STRUCTURAL_GUTTER_GAP,
    STRUCTURAL_INSET,
    STRUCTURAL_LINE_PITCH,
    STRUCTURAL_MAX_FINDINGS,
    STRUCTURAL_MIN_ART,
    STRUCTURAL_MIN_PANEL_HEIGHT,
    STRUCTURAL_MIN_PANEL_WIDTH,
    STRUCTURAL_NOTE_HEIGHT,
    STRUCTURAL_TEXT_PADDING,
    LayoutDiagnosticV1,
    LetteringLineV1,
    NormalizedEdgesV1,
    PanelLayoutV1,
    ProjectedPanelV1,
    ProjectedTextV1,
    RectPx,
    StructuralPageInputV1,
    StructuralPageLayoutV1,
    StructuralPageResultV1,
    TemplateCandidateV1,
    TextReservationV1,
    normalized_edges,
    preset_geometry,
    structural_page_id,
    structural_text_id,
    xml_text_is_allowed,
)
from nemu_graph.errors import StructuralLayoutInvalidError
from nemu_graph.layout.templates import (
    candidate_for_id,
    ranked_candidates,
    template_for_id,
)

_MESSAGES: dict[str, tuple[str, str]] = {
    "invalid_panel_count": (
        "panel count is not supported",
        "choose a supported page size in panels and rerun",
    ),
    "invalid_text_character": (
        "text contains an unsupported XML character",
        "restore supported source text and rerun",
    ),
    "reading_order": (
        "reading order is not the explicit RTL panel sequence",
        "rebuild the page from verified direction order",
    ),
    "panel_overlap": (
        "panel boxes overlap",
        "choose a supported template and rerun",
    ),
    "gutter_too_small": (
        "panel gutter is below the preset minimum",
        "choose a supported template and rerun",
    ),
    "panel_clipped": (
        "panel box is outside the safe page area",
        "choose a supported template and rerun",
    ),
    "panel_too_small": (
        "panel box is below the legibility minimum",
        "choose the manga preset or revise page size in panels",
    ),
    "text_coverage": (
        "lettering does not match the projected source text",
        "rebuild the page from the verified text ledger",
    ),
    "text_unfit": (
        "lettering does not fit its reserved box",
        "choose the manga preset or shorten the page's lettering upstream",
    ),
    "region_clipped": (
        "lettering region is outside its panel",
        "choose a supported template and rerun",
    ),
    "region_overlap": (
        "lettering regions overlap",
        "choose a supported template and rerun",
    ),
    "art_too_small": (
        "art area is below the minimum",
        "choose the manga preset or revise page size in panels",
    ),
    "page_overfull": (
        "page cannot fit all panels and lettering",
        "choose the manga preset or revise page size in panels and lettering and rerun",
    ),
    "fallback_template_used": (
        "safe fallback template was used",
        "review the page composition",
    ),
}

_NO_BREAK_BEFORE = (
    (0x0300, 0x036F),
    (0x3099, 0x309A),
    (0xFE00, 0xFE0F),
    (0xE0100, 0xE01EF),
    (0x1F3FB, 0x1F3FF),
)
_ZWJ = "\u200d"


class _TextUnfit(Exception):
    def __init__(self, required: int, available: int) -> None:
        super().__init__("text does not fit")
        self.required = required
        self.available = available


@dataclass(frozen=True, slots=True)
class _Cluster:
    start: int
    end: int
    cells: int


def _is_no_break_before(character: str) -> bool:
    value = ord(character)
    return any(low <= value <= high for low, high in _NO_BREAK_BEFORE)


def _clusters(text: str, start: int, end: int) -> tuple[_Cluster, ...]:
    clusters: list[_Cluster] = []
    for index in range(start, end):
        character = text[index]
        cells = 4 if character == "\t" else 1
        attach = False
        if clusters:
            previous = text[index - 1]
            attach = _is_no_break_before(character) or character == _ZWJ or previous == _ZWJ
        if attach:
            cluster = clusters[-1]
            clusters[-1] = _Cluster(cluster.start, index + 1, cluster.cells + cells)
        else:
            clusters.append(_Cluster(index, index + 1, cells))
    return tuple(clusters)


def _display(text: str, start: int, end: int) -> tuple[str, int]:
    cells = 0
    parts: list[str] = []
    for index in range(start, end):
        character = text[index]
        if character == "\t":
            parts.append("    ")
            cells += 4
        else:
            parts.append(character)
            cells += 1
    return "".join(parts), cells


def _segments(text: str) -> tuple[tuple[int, int, int], ...]:
    segments: list[tuple[int, int, int]] = []
    start = 0
    index = 0
    length = len(text)
    while index < length:
        character = text[index]
        if character == "\r":
            if index + 1 < length and text[index + 1] == "\n":
                break_end = index + 2
            else:
                break_end = index + 1
        elif character == "\n":
            break_end = index + 1
        else:
            index += 1
            continue
        segments.append((start, index, break_end))
        index = break_end
        start = index
    segments.append((start, length, length))
    return tuple(segments)


def measure_text(text: str, box_width: int) -> tuple[LetteringLineV1, ...]:
    """Measure deterministic display lines without platform fonts."""

    capacity = (box_width - 2 * STRUCTURAL_TEXT_PADDING) // STRUCTURAL_CELL_BUDGET
    lines: list[LetteringLineV1] = []
    for start, end, break_end in _segments(text):
        items = _clusters(text, start, end)
        if not items:
            lines.append(
                LetteringLineV1(
                    source_start=start,
                    source_end=start,
                    break_end=break_end,
                    display_text="",
                    cell_count=0,
                )
            )
            continue
        line_start = start
        cells = 0
        has_content = False
        for cluster in items:
            if cluster.cells > capacity:
                raise _TextUnfit(cluster.cells, max(0, capacity))
            if has_content and cells + cluster.cells > capacity:
                display, cell_count = _display(text, line_start, cluster.start)
                lines.append(
                    LetteringLineV1(
                        source_start=line_start,
                        source_end=cluster.start,
                        break_end=cluster.start,
                        display_text=display,
                        cell_count=cell_count,
                    )
                )
                line_start = cluster.start
                cells = 0
                has_content = False
            cells += cluster.cells
            has_content = True
        display, cell_count = _display(text, line_start, end)
        lines.append(
            LetteringLineV1(
                source_start=line_start,
                source_end=end,
                break_end=break_end,
                display_text=display,
                cell_count=cell_count,
            )
        )
    return tuple(lines)


def _text_height(lines: tuple[LetteringLineV1, ...]) -> int:
    return STRUCTURAL_FONT_SIZE + STRUCTURAL_LINE_PITCH * len(lines)


def _diagnostic(
    code: str,
    page: StructuralPageInputV1,
    *,
    severity: str = "blocking",
    panel_id: UUID | None = None,
    event_id: int | None = None,
    template_id: str | None = None,
    capacity_unit: str | None = None,
    required: int | None = None,
    available: int | None = None,
) -> LayoutDiagnosticV1:
    message, remedy = _MESSAGES[code]
    return LayoutDiagnosticV1(
        code=code,
        severity=severity,  # type: ignore[arg-type]
        page_number=page.page_number,
        panel_id=panel_id,
        event_id=event_id,
        template_id=template_id,
        capacity_unit=capacity_unit,  # type: ignore[arg-type]
        required=required,
        available=available,
        message=message,
        remedy=remedy,
    )


def _minimum_axis(
    rect: RectPx,
    minimum_width: int,
    minimum_height: int,
    page: StructuralPageInputV1,
    *,
    panel_id: UUID | None,
    template_id: str | None,
    code: str,
) -> list[LayoutDiagnosticV1]:
    issues: list[LayoutDiagnosticV1] = []
    if rect.width < minimum_width:
        issues.append(
            _diagnostic(
                code,
                page,
                panel_id=panel_id,
                template_id=template_id,
                capacity_unit="width_px",
                required=minimum_width,
                available=rect.width,
            )
        )
    if rect.height < minimum_height:
        issues.append(
            _diagnostic(
                code,
                page,
                panel_id=panel_id,
                template_id=template_id,
                capacity_unit="height_px",
                required=minimum_height,
                available=rect.height,
            )
        )
    return issues


def _preflight(page: StructuralPageInputV1) -> list[LayoutDiagnosticV1]:
    issues: list[LayoutDiagnosticV1] = []
    count = len(page.panels)
    if count == 0:
        issues.append(
            _diagnostic(
                "invalid_panel_count",
                page,
                capacity_unit="panels",
                required=1,
                available=0,
            )
        )
        return issues
    if count > 8:
        issues.append(
            _diagnostic(
                "page_overfull",
                page,
                capacity_unit="panels",
                required=count,
                available=8,
            )
        )
        return issues
    geometry = preset_geometry(page.preset)
    if page.page_id != structural_page_id(page.chapter_id, page.page_number):
        issues.append(_diagnostic("reading_order", page))
    panel_ids = [panel.panel_id for panel in page.panels]
    if len(set(panel_ids)) != len(panel_ids):
        issues.append(_diagnostic("reading_order", page))
    text_ids: set[UUID] = set()
    event_ids: set[int] = set()
    previous_by_panel: dict[UUID, int] = {}
    for panel in page.panels:
        for text in panel.texts:
            if text.text_id in text_ids:
                issues.append(_diagnostic("text_coverage", page, panel_id=panel.panel_id))
            text_ids.add(text.text_id)
            if text.event_id in event_ids:
                issues.append(
                    _diagnostic(
                        "text_coverage",
                        page,
                        panel_id=panel.panel_id,
                        event_id=text.event_id,
                    )
                )
            event_ids.add(text.event_id)
            if text.text_id != structural_text_id(page.page_id, text.event_id):
                issues.append(
                    _diagnostic(
                        "text_coverage",
                        page,
                        panel_id=panel.panel_id,
                        event_id=text.event_id,
                    )
                )
            previous = previous_by_panel.get(panel.panel_id)
            if previous is not None and text.event_id < previous:
                issues.append(
                    _diagnostic(
                        "text_coverage",
                        page,
                        panel_id=panel.panel_id,
                        event_id=text.event_id,
                    )
                )
            previous_by_panel[panel.panel_id] = text.event_id
            if not xml_text_is_allowed(text.text):
                issues.append(
                    _diagnostic(
                        "invalid_text_character",
                        page,
                        panel_id=panel.panel_id,
                        event_id=text.event_id,
                    )
                )
    del geometry
    return issues


def _build_text(
    page: StructuralPageInputV1,
    panel: ProjectedPanelV1,
    text: ProjectedTextV1,
    box_width: int,
) -> tuple[tuple[LetteringLineV1, ...] | None, list[LayoutDiagnosticV1]]:
    try:
        lines = measure_text(text.text, box_width)
    except _TextUnfit as error:
        return None, [
            _diagnostic(
                "text_unfit",
                page,
                panel_id=panel.panel_id,
                event_id=text.event_id,
                capacity_unit="cells",
                required=error.required,
                available=error.available,
            )
        ]
    return lines, []


def _build_candidate(
    page: StructuralPageInputV1,
    candidate: TemplateCandidateV1,
) -> tuple[StructuralPageLayoutV1 | None, list[LayoutDiagnosticV1]]:
    geometry = preset_geometry(page.preset)
    issues: list[LayoutDiagnosticV1] = []
    panels: list[PanelLayoutV1] = []
    if len(candidate.slots) != len(page.panels):
        return None, [_diagnostic("reading_order", page, template_id=candidate.template_id)]
    for z_index, (panel, slot) in enumerate(zip(page.panels, candidate.slots, strict=True)):
        if not geometry.safe.contains(slot):
            issues.append(
                _diagnostic(
                    "panel_clipped",
                    page,
                    panel_id=panel.panel_id,
                    template_id=candidate.template_id,
                )
            )
            continue
        if slot.width < STRUCTURAL_MIN_PANEL_WIDTH or slot.height < STRUCTURAL_MIN_PANEL_HEIGHT:
            issues.extend(
                _minimum_axis(
                    slot,
                    STRUCTURAL_MIN_PANEL_WIDTH,
                    STRUCTURAL_MIN_PANEL_HEIGHT,
                    page,
                    panel_id=panel.panel_id,
                    template_id=candidate.template_id,
                    code="panel_too_small",
                )
            )
            continue
        inset = slot.inset(STRUCTURAL_INSET)
        if inset.width <= 0 or inset.height <= 0:
            issues.append(
                _diagnostic(
                    "panel_too_small",
                    page,
                    panel_id=panel.panel_id,
                    template_id=candidate.template_id,
                )
            )
            continue
        note = RectPx(
            x=inset.x,
            y=inset.y,
            width=inset.width,
            height=STRUCTURAL_NOTE_HEIGHT,
        )
        after_note = inset.y + STRUCTURAL_NOTE_HEIGHT + STRUCTURAL_GUTTER_GAP
        available_after_note = inset.bottom - after_note
        measured: list[tuple[ProjectedTextV1, tuple[LetteringLineV1, ...], int]] = []
        panel_issues: list[LayoutDiagnosticV1] = []
        for text in panel.texts:
            lines, text_issues = _build_text(page, panel, text, inset.width)
            panel_issues.extend(text_issues)
            if lines is not None:
                measured.append((text, lines, _text_height(lines)))
        if panel_issues:
            issues.extend(panel_issues)
            continue
        text_total = sum(item[2] for item in measured)
        if measured:
            text_total += STRUCTURAL_GUTTER_GAP * (len(measured) - 1)
        bottom_stack = bool(measured) and all(text.preference == "lower" for text, _, _ in measured)
        art_height = available_after_note - (text_total + STRUCTURAL_GUTTER_GAP if measured else 0)
        if measured and art_height < STRUCTURAL_MIN_ART:
            available_stack = max(
                0,
                available_after_note - STRUCTURAL_MIN_ART - STRUCTURAL_GUTTER_GAP,
            )
            issues.append(
                _diagnostic(
                    "text_unfit",
                    page,
                    panel_id=panel.panel_id,
                    template_id=candidate.template_id,
                    capacity_unit="height_px",
                    required=text_total,
                    available=available_stack,
                )
            )
            continue
        art = RectPx(
            x=inset.x,
            y=(
                after_note
                if bottom_stack or not measured
                else after_note + text_total + STRUCTURAL_GUTTER_GAP
            ),
            width=inset.width,
            height=art_height if measured else available_after_note,
        )
        if art.height < STRUCTURAL_MIN_ART or art.width < STRUCTURAL_MIN_ART:
            issues.extend(
                _minimum_axis(
                    art,
                    STRUCTURAL_MIN_ART,
                    STRUCTURAL_MIN_ART,
                    page,
                    panel_id=panel.panel_id,
                    template_id=candidate.template_id,
                    code="art_too_small",
                )
            )
            continue
        text_y = art.bottom + STRUCTURAL_GUTTER_GAP if bottom_stack else after_note
        texts: list[TextReservationV1] = []
        for text, lines, height in measured:
            box = RectPx(
                x=inset.x,
                y=text_y,
                width=inset.width,
                height=height,
            )
            text_y += height + STRUCTURAL_GUTTER_GAP
            texts.append(
                TextReservationV1(
                    text_id=text.text_id,
                    event_id=text.event_id,
                    kind=text.kind,
                    text=text.text,
                    sha256=text.sha256,
                    box=box,
                    normalized=normalized_edges(box, slot),
                    anchor="left" if text.preference == "trailing" else "right",
                    lines=lines,
                )
            )
        panels.append(
            PanelLayoutV1(
                panel_id=panel.panel_id,
                beat_ids=panel.beat_ids,
                z_index=z_index,
                rect=slot,
                normalized=normalized_edges(slot, geometry.trim),
                role=panel.role,
                shot_scale=panel.shot_scale,
                camera_angle=panel.camera_angle,
                location_present=panel.location_present,
                blocking=panel.blocking,
                eyelines=panel.eyelines,
                note=note,
                note_normalized=normalized_edges(note, slot),
                art=art,
                art_normalized=normalized_edges(art, slot),
                texts=tuple(texts),
            )
        )
    if issues:
        return None, issues
    return (
        StructuralPageLayoutV1(
            project_id=page.project_id,
            chapter_id=page.chapter_id,
            page_id=page.page_id,
            page_number=page.page_number,
            page_count=page.page_count,
            preset=page.preset,
            geometry=geometry,
            template_id=candidate.template_id,
            reading_order=tuple(panel.panel_id for panel in panels),
            panels=tuple(panels),
        ),
        [],
    )


def _matches_normalized(rect: RectPx, frame: RectPx, normalized: NormalizedEdgesV1) -> bool:
    if not frame.contains(rect):
        return False
    try:
        return normalized_edges(rect, frame) == normalized
    except ValueError:
        return False


def _validate_invariants(
    page: StructuralPageInputV1, layout: StructuralPageLayoutV1
) -> list[LayoutDiagnosticV1]:
    issues: list[LayoutDiagnosticV1] = []
    geometry = preset_geometry(page.preset)
    if layout.project_id != page.project_id or layout.chapter_id != page.chapter_id:
        issues.append(_diagnostic("reading_order", page))
    if layout.page_id != page.page_id or layout.page_number != page.page_number:
        issues.append(_diagnostic("reading_order", page))
    if layout.geometry != geometry:
        issues.append(_diagnostic("panel_clipped", page))
    if len(layout.panels) != len(page.panels):
        issues.append(_diagnostic("reading_order", page))
    ids = [panel.panel_id for panel in layout.panels]
    if ids != [panel.panel_id for panel in page.panels]:
        issues.append(_diagnostic("reading_order", page))
    if layout.reading_order != tuple(ids):
        issues.append(_diagnostic("reading_order", page))
    if [panel.z_index for panel in layout.panels] != list(range(len(layout.panels))):
        issues.append(_diagnostic("reading_order", page))
    for index, panel in enumerate(layout.panels):
        if not geometry.safe.contains(panel.rect):
            issues.append(_diagnostic("panel_clipped", page, panel_id=panel.panel_id))
        if not _matches_normalized(panel.rect, geometry.trim, panel.normalized):
            issues.append(_diagnostic("panel_clipped", page, panel_id=panel.panel_id))
        for other in layout.panels[index + 1 :]:
            if panel.rect.intersects(other.rect):
                issues.append(_diagnostic("panel_overlap", page, panel_id=panel.panel_id))
                continue
            vertical = panel.rect.y < other.rect.bottom and other.rect.y < panel.rect.bottom
            horizontal = panel.rect.x < other.rect.right and other.rect.x < panel.rect.right
            gap = geometry.gutter_px
            if vertical and not horizontal:
                distance = max(panel.rect.x, other.rect.x) - min(panel.rect.right, other.rect.right)
                if distance < gap:
                    issues.append(_diagnostic("gutter_too_small", page, panel_id=panel.panel_id))
            if horizontal and not vertical:
                distance = max(panel.rect.y, other.rect.y) - min(
                    panel.rect.bottom, other.rect.bottom
                )
                if distance < gap:
                    issues.append(_diagnostic("gutter_too_small", page, panel_id=panel.panel_id))
        inset = panel.rect.inset(STRUCTURAL_INSET)
        for region_box, normalized in (
            (panel.note, panel.note_normalized),
            (panel.art, panel.art_normalized),
        ):
            if not inset.contains(region_box):
                issues.append(_diagnostic("region_clipped", page, panel_id=panel.panel_id))
            if not _matches_normalized(region_box, panel.rect, normalized):
                issues.append(_diagnostic("region_clipped", page, panel_id=panel.panel_id))
        boxes = [(panel.note, "note"), (panel.art, "art")]
        boxes.extend((text.box, "text") for text in panel.texts)
        for left_index, (left_box, _) in enumerate(boxes):
            for right_box, _ in boxes[left_index + 1 :]:
                if left_box.intersects(right_box):
                    issues.append(_diagnostic("region_overlap", page, panel_id=panel.panel_id))
    source_panels = {panel.panel_id: panel for panel in page.panels}
    for panel in layout.panels:
        source = source_panels.get(panel.panel_id)
        if source is None:
            issues.append(_diagnostic("reading_order", page))
            continue
        if [text.event_id for text in panel.texts] != [text.event_id for text in source.texts]:
            issues.append(_diagnostic("text_coverage", page, panel_id=panel.panel_id))
        for reservation, text in zip(panel.texts, source.texts, strict=False):
            if reservation.text != text.text or reservation.sha256 != text.sha256:
                issues.append(
                    _diagnostic(
                        "text_coverage",
                        page,
                        panel_id=panel.panel_id,
                        event_id=text.event_id,
                    )
                )
            cursor = 0
            for line in reservation.lines:
                if line.source_start != cursor or line.break_end < line.source_end:
                    issues.append(
                        _diagnostic(
                            "text_coverage",
                            page,
                            panel_id=panel.panel_id,
                            event_id=text.event_id,
                        )
                    )
                cursor = line.break_end
            if cursor != len(text.text):
                issues.append(
                    _diagnostic(
                        "text_coverage",
                        page,
                        panel_id=panel.panel_id,
                        event_id=text.event_id,
                    )
                )
            if reservation.box.height != _text_height(reservation.lines):
                issues.append(
                    _diagnostic(
                        "text_coverage",
                        page,
                        panel_id=panel.panel_id,
                        event_id=text.event_id,
                    )
                )
    return issues


def _order_issues(
    issues: list[LayoutDiagnosticV1],
    page: StructuralPageInputV1,
) -> tuple[tuple[LayoutDiagnosticV1, ...], int]:
    order = {panel.panel_id: index for index, panel in enumerate(page.panels)}

    def key(item: LayoutDiagnosticV1) -> tuple[object, ...]:
        return (
            item.page_number,
            -1 if item.panel_id is None else order.get(item.panel_id, -1),
            -1 if item.event_id is None else item.event_id,
            item.code,
            "" if item.template_id is None else item.template_id,
            "" if item.capacity_unit is None else item.capacity_unit,
        )

    unique: dict[str, LayoutDiagnosticV1] = {}
    for item in issues:
        unique.setdefault(item.model_dump_json(), item)
    ordered = sorted(unique.values(), key=key)
    return tuple(ordered[:STRUCTURAL_MAX_FINDINGS]), max(0, len(ordered) - STRUCTURAL_MAX_FINDINGS)


def layout_page(page: StructuralPageInputV1) -> StructuralPageResultV1:
    """Select the first valid ranked candidate, then the safe fallback."""

    preflight = _preflight(page)
    if preflight:
        findings, omitted = _order_issues(preflight, page)
        return StructuralPageResultV1(findings=findings, omitted_count=omitted)

    try:
        candidates = ranked_candidates(page)
    except ValueError:
        findings, omitted = _order_issues([_diagnostic("invalid_panel_count", page)], page)
        return StructuralPageResultV1(findings=findings, omitted_count=omitted)

    first_issues: list[LayoutDiagnosticV1] = []
    for candidate in candidates:
        layout, issues = _build_candidate(page, candidate)
        if layout is None:
            if not first_issues:
                first_issues = issues
            continue
        invariants = _validate_invariants(page, layout)
        if invariants:
            if not first_issues:
                first_issues = invariants
            continue
        advisories: list[LayoutDiagnosticV1] = []
        if candidate.safe:
            advisories.append(
                _diagnostic(
                    "fallback_template_used",
                    page,
                    severity="advisory",
                    template_id=candidate.template_id,
                )
            )
        findings, omitted = _order_issues(advisories, page)
        return StructuralPageResultV1(
            layout=layout,
            findings=findings,
            omitted_count=omitted,
        )

    fallback_issues = first_issues or [
        _diagnostic("page_overfull", page, template_id=candidates[0].template_id)
    ]
    overfull = _diagnostic(
        "page_overfull",
        page,
        template_id=candidates[0].template_id,
        capacity_unit="panels",
        required=len(page.panels),
        available=8,
    )
    findings, omitted = _order_issues([overfull, *fallback_issues], page)
    return StructuralPageResultV1(findings=findings, omitted_count=omitted)


def validate_layout(
    page: StructuralPageInputV1,
    layout: StructuralPageLayoutV1,
) -> tuple[LayoutDiagnosticV1, ...]:
    """Validate a stored layout against current input and the fixed catalog."""

    issues = _preflight(page)
    if issues:
        return tuple(_order_issues(issues, page)[0])
    try:
        template_id = layout.template_id
        template_for_id(len(page.panels), template_id)
        candidate = candidate_for_id(page, template_id)
    except ValueError:
        return tuple(_order_issues([_diagnostic("panel_clipped", page)], page)[0])
    rebuilt, rebuild_issues = _build_candidate(page, candidate)
    if rebuilt is None:
        return tuple(_order_issues(rebuild_issues, page)[0])
    if rebuilt != layout:
        return tuple(
            _order_issues(
                [_diagnostic("panel_clipped", page, template_id=template_id)],
                page,
            )[0]
        )
    return tuple(_order_issues(_validate_invariants(page, layout), page)[0])


def _fail(message: str) -> StructuralLayoutInvalidError:
    return StructuralLayoutInvalidError(
        ({"code": "incremental_edit_invalid", "message": message},)
    )


def _normalized_rect(edges: NormalizedEdgesV1, frame: RectPx) -> RectPx:
    x0 = frame.x + floor(edges.x0_num * frame.width / edges.x_den)
    x1 = frame.x + ceil(edges.x1_num * frame.width / edges.x_den)
    y0 = frame.y + floor(edges.y0_num * frame.height / edges.y_den)
    y1 = frame.y + ceil(edges.y1_num * frame.height / edges.y_den)
    rect = RectPx(x=x0, y=y0, width=x1 - x0, height=y1 - y0)
    if not frame.contains(rect):
        raise _fail("dialogue placement leaves its panel")
    return rect


def apply_dialogue_placement(
    page: StructuralPageInputV1,
    layout: StructuralPageLayoutV1,
    edit: DialoguePlacementEditV1,
) -> StructuralPageLayoutV1:
    """Move one existing reservation and reflow only its derived line geometry."""

    issues = validate_layout(page, layout)
    if issues:
        raise _fail("baseline layout is not valid")
    panels: list[PanelLayoutV1] = []
    changed = False
    for panel in layout.panels:
        if panel.panel_id != edit.panel_id:
            panels.append(panel)
            continue
        texts: list[TextReservationV1] = []
        for reservation in panel.texts:
            if reservation.text_id != edit.text_id:
                texts.append(reservation)
                continue
            rect = _normalized_rect(edit.box, panel.rect)
            try:
                lines = measure_text(reservation.text, rect.width)
            except _TextUnfit:
                raise _fail("dialogue text does not fit the requested box") from None
            height = _text_height(lines)
            if height > rect.height:
                raise _fail("dialogue text exceeds the requested box height")
            box = RectPx(x=rect.x, y=rect.y, width=rect.width, height=height)
            if not panel.rect.contains(box):
                raise _fail("dialogue box leaves its panel")
            texts.append(
                reservation.model_copy(
                    update={
                        "box": box,
                        "normalized": normalized_edges(box, panel.rect),
                        "anchor": edit.anchor,
                        "lines": lines,
                    }
                )
            )
            changed = True
        panels.append(panel.model_copy(update={"texts": tuple(texts)}))
    if not changed:
        raise _fail("dialogue reservation is not in the selected panel")
    candidate = layout.model_copy(update={"panels": tuple(panels)})
    validate_incremental_edit(
        page,
        layout,
        candidate,
        allowed_panels={edit.panel_id},
        allowed_text_ids={edit.text_id},
    )
    return candidate


def apply_layout_template(
    page: StructuralPageInputV1,
    layout: StructuralPageLayoutV1,
    edit: LayoutEditV1,
) -> StructuralPageLayoutV1:
    """Build an explicit catalog template without ranking or unsafe fallback."""

    issues = validate_layout(page, layout)
    if issues:
        raise _fail("baseline layout is not valid")
    try:
        candidate = candidate_for_id(page, edit.template_id)
    except ValueError:
        raise _fail("requested template is not in the catalog") from None
    rebuilt, rebuild_issues = _build_candidate(page, candidate)
    if rebuilt is None:
        raise StructuralLayoutInvalidError(
            tuple(
                {"code": issue.code, "message": issue.message}
                for issue in rebuild_issues
            )
        )
    validate_incremental_edit(
        page,
        layout,
        rebuilt,
        allowed_panels={panel.panel_id for panel in page.panels},
        allowed_text_ids={
            text.text_id for panel in layout.panels for text in panel.texts
        },
    )
    return rebuilt


def crop_source_rect(
    edges: NormalizedEdgesV1, source_width: int, source_height: int
) -> RectPx:
    """Map normalized edges to a nonempty integer source rectangle."""

    if source_width <= 0 or source_height <= 0:
        raise _fail("source raster is empty")
    x0 = floor(edges.x0_num * source_width / edges.x_den)
    x1 = ceil(edges.x1_num * source_width / edges.x_den)
    y0 = floor(edges.y0_num * source_height / edges.y_den)
    y1 = ceil(edges.y1_num * source_height / edges.y_den)
    x1 = min(source_width, max(x1, x0 + 1))
    y1 = min(source_height, max(y1, y0 + 1))
    if x0 < 0 or y0 < 0 or x1 > source_width or y1 > source_height:
        raise _fail("crop is outside the source raster")
    return RectPx(x=x0, y=y0, width=x1 - x0, height=y1 - y0)


def crop_has_aspect(rect: RectPx, frame_width: int, frame_height: int) -> bool:
    """Require the rounded crop to preserve the destination frame aspect."""

    if frame_width <= 0 or frame_height <= 0:
        return False
    return rect.width * frame_height == frame_width * rect.height


def validate_incremental_edit(
    page: StructuralPageInputV1,
    baseline: StructuralPageLayoutV1,
    candidate: StructuralPageLayoutV1,
    *,
    allowed_panels: set[UUID],
    allowed_text_ids: set[UUID],
) -> None:
    """Reject any difference outside the requested scoped fields."""

    if (
        candidate.project_id != baseline.project_id
        or candidate.chapter_id != baseline.chapter_id
        or candidate.page_id != baseline.page_id
        or candidate.page_number != baseline.page_number
        or candidate.preset != baseline.preset
        or candidate.geometry != baseline.geometry
        or candidate.reading_order != baseline.reading_order
        or len(candidate.panels) != len(baseline.panels)
    ):
        raise _fail("incremental edit changed page identity")
    by_id = {panel.panel_id: panel for panel in baseline.panels}
    for panel in candidate.panels:
        previous = by_id.get(panel.panel_id)
        if previous is None:
            raise _fail("incremental edit introduced a panel")
        if panel.panel_id not in allowed_panels:
            if panel != previous:
                raise _fail("incremental edit changed an out-of-scope panel")
            continue
        if panel.z_index != previous.z_index or panel.beat_ids != previous.beat_ids:
            raise _fail("incremental edit changed panel identity")
        if panel.role != previous.role or panel.shot_scale != previous.shot_scale:
            raise _fail("incremental edit changed direction fields")
        if panel.camera_angle != previous.camera_angle:
            raise _fail("incremental edit changed direction fields")
        if panel.blocking != previous.blocking or panel.eyelines != previous.eyelines:
            raise _fail("incremental edit changed direction fields")
        previous_texts = {text.text_id: text for text in previous.texts}
        for text in panel.texts:
            before = previous_texts.get(text.text_id)
            if before is None:
                raise _fail("incremental edit introduced lettering")
            if text.text_id not in allowed_text_ids and text != before:
                raise _fail("incremental edit changed out-of-scope lettering")
            if (
                text.text != before.text
                or text.sha256 != before.sha256
                or text.event_id != before.event_id
                or text.kind != before.kind
            ):
                raise _fail("incremental edit changed source lettering")
        if len(panel.texts) != len(previous.texts):
            raise _fail("incremental edit changed lettering count")
        for text in panel.texts:
            if not panel.rect.contains(text.box):
                raise _fail("lettering leaves its panel")
        for text in panel.texts:
            if text.box.height < _text_height(text.lines):
                raise _fail("lettering box is too short")


__all__ = [
    "apply_dialogue_placement",
    "apply_layout_template",
    "crop_has_aspect",
    "crop_source_rect",
    "layout_page",
    "measure_text",
    "validate_incremental_edit",
    "validate_layout",
]
