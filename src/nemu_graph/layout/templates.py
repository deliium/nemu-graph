"""Deterministic RTL template catalog and integer split arithmetic.

The catalog is intentionally finite. Selection is a bounded ranking over two
normal candidates followed by one distinct safe candidate; there is no general
optimizer and no arbitrary page size.
"""

from __future__ import annotations

from nemu_graph.domain.structural_nemu import (
    STRUCTURAL_MAX_PANELS,
    ProjectedPanelV1,
    RectPx,
    StructuralPageInputV1,
    StructuralPreset,
    TemplateCandidateV1,
    preset_geometry,
)

Row = tuple[int, tuple[int, ...]]
Template = tuple[Row, ...]

# Each row is ``(height_weight, (width_weight, ...))`` with widths listed in
# explicit right-to-left order.
_TEMPLATES: dict[int, dict[str, Template]] = {
    1: {
        "a": ((1, (1,)),),
        "safe": ((1, (1,)),),
    },
    2: {
        "a": ((1, (1, 1)),),
        "b": ((3, (1,)), (2, (1,))),
        "safe": ((1, (1,)), (1, (1,))),
    },
    3: {
        "a": ((3, (1,)), (2, (1, 1))),
        "b": ((2, (1, 1)), (3, (1,))),
        "safe": ((1, (1,)), (1, (1,)), (1, (1,))),
    },
    4: {
        "a": ((1, (1, 1)), (1, (1, 1))),
        "b": ((2, (1,)), (1, (1, 1)), (2, (1,))),
        "safe": ((1, (1,)), (1, (1, 1)), (1, (1,))),
    },
    5: {
        "a": ((2, (1,)), (1, (1, 1)), (1, (1, 1))),
        "b": ((1, (1, 2)), (2, (1,)), (1, (2, 1))),
        "safe": ((1, (1, 1)), (1, (1, 1)), (1, (1,))),
    },
    6: {
        "a": ((1, (1, 1)), (1, (1, 1)), (1, (1, 1))),
        "b": ((2, (1,)), (2, (2, 1)), (1, (1, 1, 1))),
        "safe": ((1, (1, 1)), (1, (1, 1)), (1, (1, 1))),
    },
    7: {
        "a": ((1, (1, 1)), (1, (1, 1, 1)), (1, (1, 1))),
        "b": ((2, (1,)), (1, (1, 1, 1)), (1, (1, 1, 1))),
        "safe": ((1, (1, 1)), (1, (1, 1)), (1, (1, 1, 1))),
    },
    8: {
        "a": ((1, (1, 1, 1)), (1, (1, 1)), (1, (1, 1, 1))),
        "b": ((2, (2, 1)), (1, (1, 1, 1)), (1, (1, 1, 1))),
        "safe": ((1, (1, 1)), (1, (1, 1, 1)), (1, (1, 1, 1))),
    },
}

_EMPHASIS_WEIGHT = {"low": 0, "normal": 1, "high": 3}


def _shares(available: int, weights: tuple[int, ...]) -> tuple[int, ...]:
    """Split ``available`` by exact cumulative floor ratios."""

    total = sum(weights)
    result: list[int] = []
    previous = 0
    cumulative = 0
    for weight in weights:
        cumulative += weight
        current = (available * cumulative) // total
        result.append(current - previous)
        previous = current
    return tuple(result)


def split_template(preset: StructuralPreset, template: Template) -> tuple[RectPx, ...]:
    """Return slots top-down, right-to-left for one catalog template."""

    geometry = preset_geometry(preset)
    safe = geometry.safe
    gutter = geometry.gutter_px
    height_available = safe.height - (len(template) - 1) * gutter
    row_heights = _shares(height_available, tuple(row[0] for row in template))
    slots: list[RectPx] = []
    y = safe.y
    for (_, widths), height in zip(template, row_heights, strict=True):
        width_available = safe.width - (len(widths) - 1) * gutter
        column_widths = _shares(width_available, widths)
        x = safe.right
        for width in column_widths:
            x -= width
            slots.append(RectPx(x=x, y=y, width=width, height=height))
            x -= gutter
        y += height + gutter
    return tuple(slots)


def _shot_fit(panel: ProjectedPanelV1, rect: RectPx) -> int:
    width = rect.width
    height = rect.height
    if panel.shot_scale in ("establishing", "wide"):
        return 100 if 2 * width >= 3 * height else 0
    if panel.shot_scale in ("close", "extreme_close", "detail"):
        return 100 if 2 * height >= width else 0
    return 100 if width <= 2 * height and height <= 2 * width else 0


def _score(page: StructuralPageInputV1, slots: tuple[RectPx, ...]) -> int:
    geometry = preset_geometry(page.preset)
    safe = geometry.safe
    total = 0
    for panel, rect in zip(page.panels, slots, strict=True):
        area_units = (100 * rect.area) // safe.area
        width_units = (100 * rect.width) // safe.width
        text_demand = min(
            12,
            sum(1 + (len(text.text) + 23) // 24 for text in panel.texts),
        )
        emphasis = _EMPHASIS_WEIGHT[panel.emphasis]
        total += (
            4 * emphasis * area_units + 2 * _shot_fit(panel, rect) + (text_demand * width_units)
        )
    return total


def _candidate(
    page: StructuralPageInputV1,
    template_id: str,
    template: Template,
    *,
    safe: bool,
) -> TemplateCandidateV1:
    slots = split_template(page.preset, template)
    return TemplateCandidateV1(
        template_id=template_id,
        slots=slots,
        score=_score(page, slots),
        safe=safe,
    )


def template_for_id(panel_count: int, template_id: str) -> Template:
    """Look up one catalog template by its public identifier."""

    templates = _TEMPLATES.get(panel_count)
    if templates is None:
        raise ValueError("template: unsupported_count")
    suffix = template_id.removeprefix(f"p{panel_count}-")
    if suffix not in {"a", "b", "safe"} or template_id != f"p{panel_count}-{suffix}":
        raise ValueError("template: unknown")
    template = templates.get(suffix)
    if template is None:
        raise ValueError("template: unknown")
    return template


def candidate_for_id(page: StructuralPageInputV1, template_id: str) -> TemplateCandidateV1:
    """Reconstruct one candidate for cache and layout validation."""

    count = len(page.panels)
    template = template_for_id(count, template_id)
    return _candidate(
        page,
        template_id,
        template,
        safe=template_id == f"p{count}-safe",
    )


def ranked_candidates(
    page: StructuralPageInputV1,
) -> tuple[TemplateCandidateV1, ...]:
    """Return ranked normal candidates followed by one distinct safe candidate."""

    count = len(page.panels)
    if count < 1 or count > STRUCTURAL_MAX_PANELS:
        raise ValueError("invalid panel count")
    templates = _TEMPLATES[count]
    ranked: list[TemplateCandidateV1] = []
    for suffix in ("a", "b"):
        template = templates.get(suffix)
        if template is None:
            continue
        ranked.append(
            _candidate(
                page,
                f"p{count}-{suffix}",
                template,
                safe=False,
            )
        )
    ranked.sort(key=lambda candidate: (-candidate.score, candidate.template_id))

    seen = {candidate.slots for candidate in ranked}
    safe_template = templates["safe"]
    safe_candidate = _candidate(
        page,
        f"p{count}-safe",
        safe_template,
        safe=True,
    )
    if safe_candidate.slots not in seen:
        ranked.append(safe_candidate)
    return tuple(ranked)


__all__ = [
    "candidate_for_id",
    "ranked_candidates",
    "split_template",
    "template_for_id",
]
