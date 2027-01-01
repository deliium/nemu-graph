"""Deterministic renderer-specific prompt assembly for a validated panel.

This adapter is pure: it reads only one ``PageDirectionV1`` value and produces a
stable renderer payload. It never touches disk, services, providers, renderers,
geometry, or dispatch settings, and it never includes lettering.
"""

from __future__ import annotations

import re
from typing import Any, Literal
from uuid import UUID

from pydantic import Field, model_validator

from nemu_graph.domain.assets import VisualPrompt
from nemu_graph.domain.panel_direction import (
    DirectionAssetPinV1,
    DirectionBeatSnapshotV1,
    DirectionDesignPinV1,
    DirectionSegmentV1,
    PageDirectionV1,
    PanelDirectionV1,
    design_text_digest,
)
from nemu_graph.domain.render_recipes import (
    BASELINE_RECIPE_ID,
    MANGA_COMPOSITION_RECIPE_ID,
    MANGA_STORYBOARD_RECIPE_ID,
    MANGA_STORYBOARD_V2_RECIPE_ID,
)
from nemu_graph.domain.values import (
    FrozenDomainModel,
    PositiveInt,
    Sha256,
    VersionRef,
)
from nemu_graph.errors import InvalidDataError, NotFoundError

PANEL_PROMPT_TEMPLATE_VERSION = 2

MANGA_STORYBOARD_POSITIVE = (
    "monochrome manga",
    "black and white",
    "manga panel",
    "inked lineart",
    "clean linework",
    "screentones",
    "high contrast",
    "storyboard sketch",
    "japanese comic style",
    "no color",
    "cinematic composition",
    "readable silhouettes",
    "clear focal subject",
)
MANGA_STORYBOARD_NEGATIVE = (
    "photorealistic",
    "realistic photo",
    "live action",
    "3d",
    "cgi",
    "glossy rendering",
    "painterly color illustration",
    "full color",
    "realistic texture",
    "hyperrealism",
    "extra people",
    "duplicate person",
    "extra limbs",
    "malformed anatomy",
    "distorted hands",
    "broken perspective",
    "extra doors",
    "room interior inside vehicle",
    "malformed vehicle",
    "floating objects",
    "unreadable composition",
    "cluttered background",
    "text",
    "watermark",
    "logo",
    "signature",
    "blurry",
)

# v2 keeps a compact style anchor. Animagine XL 3.1 is a tag-oriented SDXL
# checkpoint; a long quality-tag prefix competes with scene tokens rather than
# improving semantic fidelity, so v2 deliberately does not grow this list.
MANGA_STORYBOARD_V2_STYLE = (
    "monochrome manga",
    "black and white",
    "inked lineart",
    "screentones",
    "high contrast",
    "manga panel",
)
# v2 negatives stay scene-agnostic: no vehicle/bus/room terms are injected for
# one particular panel. Approved project avoid-rules are still appended.
MANGA_STORYBOARD_V2_NEGATIVE = (
    "photorealistic",
    "realistic photo",
    "live action",
    "3d",
    "cgi",
    "glossy rendering",
    "painterly color illustration",
    "full color",
    "realistic texture",
    "hyperrealism",
    "extra people",
    "duplicate person",
    "extra limbs",
    "malformed anatomy",
    "distorted hands",
    "broken perspective",
    "floating objects",
    "unreadable composition",
    "cluttered background",
    "text",
    "watermark",
    "logo",
    "signature",
    "blurry",
)

_MAX_ACTION_CLAUSES = 4
_MAX_SCENE_CLAUSES = 6
_MAX_CLAUSE_WORDS = 12
# A clause whose content words are mostly already present adds length without
# adding meaning; duplicate direction prose is dropped before joining.
_NOVELTY_THRESHOLD = 0.34
_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "as",
        "at",
        "by",
        "for",
        "from",
        "her",
        "his",
        "in",
        "into",
        "is",
        "its",
        "of",
        "on",
        "onto",
        "or",
        "over",
        "that",
        "the",
        "their",
        "this",
        "to",
        "under",
        "was",
        "were",
        "while",
        "with",
    }
)
_LEADING_FILLER = re.compile(r"^(?:the|a|an|its|their|his|her|this|that)\s+", re.IGNORECASE)
_SENTENCE_BREAK = re.compile(r"[.!?;]+")
_CLAUSE_BREAK = re.compile(r",")

_SHOT_SCALE = {
    "establishing": "establishing shot",
    "wide": "wide shot",
    "medium": "medium shot",
    "close": "close-up",
    "extreme_close": "extreme close-up",
    "detail": "detail shot",
}
_CAMERA_ANGLE = {
    "eye_level": "eye-level angle",
    "high": "high angle",
    "low": "low angle",
    "overhead": "overhead angle",
    "over_shoulder": "over-the-shoulder angle",
    "oblique": "oblique angle",
}
_DEPTH = {
    "foreground": "foreground",
    "middle": "middle ground",
    "background": "background",
}
_LOOK = {
    "left": "looking left",
    "right": "looking right",
    "center": "looking center",
    "offscreen": "looking offscreen",
    "averted": "looking away",
}
_EMPHASIS = {"low": "restrained emphasis", "normal": "balanced emphasis", "high": "high emphasis"}
_PACING = {"quick": "quick beat", "steady": "steady beat", "hold": "held beat"}


class PanelPromptReferenceV1(FrozenDomainModel):
    """One exact approved-design reference required by the renderer."""

    kind: Literal["project_style", "character", "appearance", "location"]
    subject_id: UUID | None = None
    entry: VersionRef
    approval: VersionRef
    variant: VersionRef
    digest: Sha256
    assets: tuple[DirectionAssetPinV1, ...] = Field(default=(), max_length=64)


class ComfyUIPanelPromptV1(FrozenDomainModel):
    """Stable renderer payload; images, geometry, and dispatch stay downstream."""

    template_version: PositiveInt = PANEL_PROMPT_TEMPLATE_VERSION
    panel_id: UUID
    prompt: VisualPrompt
    references: tuple[PanelPromptReferenceV1, ...] = ()

    @model_validator(mode="after")
    def _template_is_supported(self) -> ComfyUIPanelPromptV1:
        if self.template_version != PANEL_PROMPT_TEMPLATE_VERSION:
            raise ValueError("panel prompt template is unsupported")
        return self


def _label(key: str, label: str | None) -> str:
    del key
    return label or "subject"


def _blocking_text(panel: PanelDirectionV1) -> list[str]:
    return [
        f"{_label(entry.subject_key, entry.subject_label)} in the {entry.lane} lane, "
        f"{_DEPTH[entry.depth]}"
        for entry in panel.blocking
    ]


def _eyeline_text(panel: PanelDirectionV1) -> list[str]:
    phrases: list[str] = []
    for entry in panel.eyelines:
        text = f"{_label(entry.subject_key, entry.subject_label)} {_LOOK[entry.look]}"
        if entry.target_subject_key is not None:
            text += f" toward {_label(entry.target_subject_key, entry.target_subject_label)}"
        phrases.append(text)
    return phrases


def _selected_segment(page: PageDirectionV1, panel: PanelDirectionV1) -> DirectionSegmentV1 | None:
    if panel.segment is None:
        return None
    return next((segment for segment in page.segments if segment.alias == panel.segment), None)


def _environment_text(page: PageDirectionV1, panel: PanelDirectionV1) -> str:
    """Keep the scene setting without inventing cast that is not in blocking."""

    segment = _selected_segment(page, panel)
    if segment is not None:
        if segment.location_name:
            return f"environment consistent with the scene, {segment.location_name}"
        return "environment consistent with the scene"
    snapshot = _fallback_capture(page, panel)
    if snapshot is not None and snapshot.location_name:
        return f"environment consistent with the scene, {snapshot.location_name}"
    return "environment consistent with the scene"


def _manga_parts(page: PageDirectionV1, panel: PanelDirectionV1) -> list[str]:
    """Short, structured manga-storyboard fragments for one directed panel."""

    parts = list(MANGA_STORYBOARD_POSITIVE)
    parts.append(_SHOT_SCALE[panel.shot_scale])
    parts.append(_CAMERA_ANGLE[panel.camera_angle])
    if panel.shot_scale == "establishing":
        parts.append("establishing environment panel")
    blocking = _blocking_text(panel)
    if blocking:
        parts.append("characters as the main visual subject")
        parts.extend(blocking)
    parts.extend((panel.action_focus, panel.emotional_intent))
    parts.extend(_eyeline_text(panel))
    if blocking:
        parts.append("readable blocking")
    parts.append(_environment_text(page, panel))
    parts.extend((_EMPHASIS[panel.emphasis], _PACING[panel.pacing]))
    return parts


def _content_tokens(text: str) -> set[str]:
    tokens: set[str] = set()
    for raw in text.split():
        token = raw.strip(".,;:!?()[]{}\"'").lower()
        if token and token not in _STOP_WORDS:
            tokens.add(token)
    return tokens


def _strip_leading_filler(clause: str) -> str:
    return _LEADING_FILLER.sub("", clause, count=1).strip()


def _visual_clauses(text: str) -> list[str]:
    """Turn directed prose into short, comma-joinable visual clauses.

    Sentence and comma boundaries are the only splits. Unlike a linguistic
    parser, this keeps the author's words intact and never invents a subject,
    action, or environment that the direction did not state.
    """

    clauses: list[str] = []
    for sentence in _SENTENCE_BREAK.split(text):
        for raw in _CLAUSE_BREAK.split(sentence):
            clause = " ".join(raw.split()).strip(" ,.-")
            if not clause:
                continue
            clause = _strip_leading_filler(clause)
            words = clause.split()
            if len(words) > _MAX_CLAUSE_WORDS:
                clause = " ".join(words[:_MAX_CLAUSE_WORDS])
            if clause:
                clauses.append(clause)
    return clauses


def _append_novel(target: list[str], clause: str, seen: set[str]) -> None:
    """Keep a clause only when it carries enough content the prompt lacks."""

    tokens = _content_tokens(clause)
    if not tokens:
        return
    novel = tokens - seen
    if target and len(novel) / len(tokens) < _NOVELTY_THRESHOLD:
        return
    target.append(clause)
    seen.update(tokens)


def _location_name(page: PageDirectionV1, panel: PanelDirectionV1) -> str | None:
    segment = _selected_segment(page, panel)
    if segment is not None:
        return segment.location_name
    snapshot = _fallback_capture(page, panel)
    if snapshot is not None:
        return snapshot.location_name
    return None


def _manga_v2_parts(page: PageDirectionV1, panel: PanelDirectionV1) -> list[str]:
    """Structured, concise composition for SDXL anime checkpoints.

    Order is style anchor, shot/angle, cast placement, primary scene action,
    then a known location. Scene prose is condensed per clause and deduplicated
    against earlier fragments so the subject and action stay early and legible.
    """

    parts = list(MANGA_STORYBOARD_V2_STYLE)
    shot = _SHOT_SCALE[panel.shot_scale]
    angle = _CAMERA_ANGLE[panel.camera_angle]
    parts.extend((shot, angle))
    seen = _content_tokens(shot) | _content_tokens(angle)

    blocking = _blocking_text(panel)
    if blocking:
        parts.append("characters as the main visual subject")
        parts.extend(blocking)
        for entry in blocking:
            seen.update(_content_tokens(entry))

    eyelines = _eyeline_text(panel)
    parts.extend(eyelines)
    for entry in eyelines:
        seen.update(_content_tokens(entry))

    scene: list[str] = []
    for clause in _visual_clauses(panel.action_focus):
        _append_novel(scene, clause, seen)
        if len(scene) >= _MAX_ACTION_CLAUSES:
            break
    if len(scene) < _MAX_SCENE_CLAUSES:
        for clause in _visual_clauses(panel.emotional_intent):
            _append_novel(scene, clause, seen)
            if len(scene) >= _MAX_SCENE_CLAUSES:
                break
    parts.extend(scene)

    location = _location_name(page, panel)
    if location:
        parts.append(location)
    return parts


def _merged_negative(defaults: tuple[str, ...], design: list[str]) -> list[str]:
    seen: set[str] = set()
    merged: list[str] = []
    for value in (*defaults, *design):
        text = value.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        merged.append(text)
    return merged


def _fallback_capture(
    page: PageDirectionV1, panel: PanelDirectionV1
) -> DirectionBeatSnapshotV1 | None:
    """Canonical v1 pages name no segment; use their first covered capture."""

    if not panel.beat_ids:
        return None
    first = panel.beat_ids[0]
    return next((snapshot for snapshot in page.continuity if snapshot.beat_id == first), None)


def _relevant_subjects(page: PageDirectionV1, panel: PanelDirectionV1) -> set[UUID]:
    subjects: set[UUID] = set()
    locations: set[UUID] = set()
    segment = _selected_segment(page, panel)
    if segment is not None:
        subjects.update(segment.subject_ids)
        if segment.location_id is not None:
            locations.add(segment.location_id)
    else:
        snapshot = _fallback_capture(page, panel)
        if snapshot is not None:
            subjects.update(snapshot.subject_ids)
            if snapshot.location_id is not None:
                locations.add(snapshot.location_id)
    for entry in panel.blocking:
        try:
            subjects.add(UUID(entry.subject_key))
        except ValueError:
            continue
    for look in panel.eyelines:
        for key in (look.subject_key, look.target_subject_key):
            if key is None:
                continue
            try:
                subjects.add(UUID(key))
            except ValueError:
                continue
    return subjects | locations


def _lettering(page: PageDirectionV1) -> tuple[str, ...]:
    return tuple(allocation.text for panel in page.panels for allocation in panel.text_allocations)


def _design_lines(
    page: PageDirectionV1, panel: PanelDirectionV1
) -> tuple[list[str], list[str], list[PanelPromptReferenceV1]]:
    relevant = _relevant_subjects(page, panel)
    lettering = _lettering(page)
    segment = _selected_segment(page, panel)
    pin_digests = set(segment.design_pin_sha256) if segment is not None else set()
    text_digests = set(segment.design_text_sha256) if segment is not None else set()
    positive: list[str] = []
    negative: list[str] = []
    seen_avoid: set[str] = set()
    references: list[PanelPromptReferenceV1] = []
    pins = _selected_pins(page, panel, relevant=relevant, pin_digests=pin_digests)
    texts = [
        text
        for text in page.design_text
        if (
            design_text_digest(text) in text_digests
            if segment is not None
            else (text.kind == "project_style" or text.subject_id in relevant)
        )
        and not any(payload in text.text for payload in lettering)
    ]
    if segment is None:
        texts = _drop_ambiguous(texts)
    for pin in pins:
        for record in pin.records:
            positive.append(record.text)
        for rule in pin.avoid:
            if rule in seen_avoid:
                continue
            seen_avoid.add(rule)
            negative.append(rule)
        references.append(_prompt_reference(pin))
    for text in texts:
        positive.append(text.text)
    references = sorted(references, key=_reference_order)
    return positive, negative, references


def _selected_pins(
    page: PageDirectionV1,
    panel: PanelDirectionV1,
    *,
    relevant: set[UUID] | None = None,
    pin_digests: set[str] | None = None,
) -> list[DirectionDesignPinV1]:
    segment = _selected_segment(page, panel)
    subjects = _relevant_subjects(page, panel) if relevant is None else relevant
    digests = (
        set(segment.design_pin_sha256)
        if segment is not None
        else (set() if pin_digests is None else pin_digests)
    )
    pins = [
        pin
        for pin in page.design_pins
        if (
            pin.sha256 in digests
            if segment is not None
            else (pin.kind == "project_style" or pin.subject_id in subjects)
        )
    ]
    return pins if segment is not None else _drop_ambiguous(pins)


def _prompt_reference(pin: DirectionDesignPinV1) -> PanelPromptReferenceV1:
    return PanelPromptReferenceV1(
        kind=pin.kind,
        subject_id=pin.subject_id,
        entry=pin.entry,
        approval=pin.approval,
        variant=pin.variant,
        digest=pin.sha256,
        assets=pin.assets,
    )


def _reference_order(item: PanelPromptReferenceV1) -> tuple[str, str, str, int]:
    return (
        item.kind,
        "" if item.subject_id is None else str(item.subject_id),
        str(item.entry.id),
        item.entry.version,
    )


def selected_design_references(
    page: PageDirectionV1, panel_id: UUID
) -> tuple[PanelPromptReferenceV1, ...]:
    """Return the exact approved-design references one panel would render."""

    panel = next((item for item in page.panels if item.id == panel_id), None)
    if panel is None:
        raise NotFoundError("panel is not part of the direction page")
    pins = _selected_pins(page, panel)
    return tuple(sorted((_prompt_reference(pin) for pin in pins), key=_reference_order))


def _drop_ambiguous(records: list[Any]) -> list[Any]:
    """A canonical v1 page cannot disambiguate duplicate per-subject designs."""

    groups: dict[tuple[str, UUID | None], int] = {}
    for record in records:
        key = (record.kind, record.subject_id)
        groups[key] = groups.get(key, 0) + 1
    return [record for record in records if groups[(record.kind, record.subject_id)] == 1]


def assemble_comfyui_panel_prompt_fragments(
    page: PageDirectionV1,
    panel_id: UUID,
    *,
    recipe_id: str = BASELINE_RECIPE_ID,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[PanelPromptReferenceV1, ...]]:
    """Return ordered positive/negative fragments before final joining."""

    panel = next((item for item in page.panels if item.id == panel_id), None)
    if panel is None:
        raise NotFoundError("panel is not part of the direction page")
    if panel.role == "story" and not panel.beat_ids:
        raise InvalidDataError("panel direction is contradictory")
    if recipe_id == MANGA_STORYBOARD_RECIPE_ID:
        parts = _manga_parts(page, panel)
    elif recipe_id in {MANGA_STORYBOARD_V2_RECIPE_ID, MANGA_COMPOSITION_RECIPE_ID}:
        parts = _manga_v2_parts(page, panel)
    else:
        parts = [
            _SHOT_SCALE[panel.shot_scale],
            _CAMERA_ANGLE[panel.camera_angle],
            *_blocking_text(panel),
            *_eyeline_text(panel),
            panel.action_focus,
            panel.emotional_intent,
            _EMPHASIS[panel.emphasis],
            _PACING[panel.pacing],
        ]
    design_positive, design_negative, references = _design_lines(page, panel)
    parts.extend(design_positive)
    if recipe_id == MANGA_STORYBOARD_RECIPE_ID:
        negative = _merged_negative(MANGA_STORYBOARD_NEGATIVE, design_negative)
    elif recipe_id in {MANGA_STORYBOARD_V2_RECIPE_ID, MANGA_COMPOSITION_RECIPE_ID}:
        negative = _merged_negative(MANGA_STORYBOARD_V2_NEGATIVE, design_negative)
    else:
        negative = design_negative
    positive = tuple(part.strip() for part in parts if part.strip())
    if not positive:
        raise InvalidDataError("panel direction has no visual guidance")
    return positive, tuple(negative), tuple(references)


def assemble_comfyui_panel_prompt(
    page: PageDirectionV1,
    panel_id: UUID,
    *,
    recipe_id: str = BASELINE_RECIPE_ID,
) -> ComfyUIPanelPromptV1:
    """Translate one validated panel into a stable ComfyUI prompt payload."""

    positive_parts, negative_parts, references = assemble_comfyui_panel_prompt_fragments(
        page, panel_id, recipe_id=recipe_id
    )
    negative = ", ".join(negative_parts)
    return ComfyUIPanelPromptV1(
        panel_id=panel_id,
        prompt=VisualPrompt(
            positive=", ".join(positive_parts),
            negative=negative if negative else None,
        ),
        references=references,
    )


__all__ = [
    "ComfyUIPanelPromptV1",
    "MANGA_STORYBOARD_NEGATIVE",
    "MANGA_STORYBOARD_POSITIVE",
    "MANGA_STORYBOARD_V2_NEGATIVE",
    "MANGA_STORYBOARD_V2_STYLE",
    "PANEL_PROMPT_TEMPLATE_VERSION",
    "PanelPromptReferenceV1",
    "assemble_comfyui_panel_prompt",
    "assemble_comfyui_panel_prompt_fragments",
    "selected_design_references",
]
