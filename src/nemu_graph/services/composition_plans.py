"""Transport-neutral composition proposal, validation, and authorization."""

from __future__ import annotations

import re
from typing import Literal
from uuid import UUID

from nemu_graph.domain.panel_composition import (
    CompositionApprovalV1,
    CompositionElementV1,
    CompositionFramingV1,
    CompositionGuideV1,
    CompositionRelationV1,
    PanelCompositionV1,
    composition_digest,
)
from nemu_graph.domain.panel_direction import (
    CameraAngle,
    PageDirectionV1,
    PanelDirectionV1,
    ShotScale,
)
from nemu_graph.domain.project_codec import decode_json_object
from nemu_graph.domain.render_drafts import ArtFrameV1
from nemu_graph.domain.structural_nemu import PanelLayoutV1
from nemu_graph.domain.values import FrozenDomainModel, NonBlankText
from nemu_graph.errors import (
    CompositionInvalidError,
    CompositionStaleError,
    CompositionUnapprovedError,
)
from nemu_graph.scene_sketch.guide_png import (
    guide_digest,
    png_dimensions,
    render_guide_png,
)

_VOID_DIGEST = "0" * 64
_MAX_GUIDE_BYTES = 32 * 1024 * 1024


class CompositionAuthoringV1(FrozenDomainModel):
    """Operator- or fixture-authored semantic proposal for one panel."""

    schema_version: Literal[1] = 1
    origin: Literal["fixture", "artist", "llm_proposed"] = "fixture"
    framing: CompositionFramingV1 = CompositionFramingV1()
    elements: tuple[CompositionElementV1, ...]
    relations: tuple[CompositionRelationV1, ...] = ()
    unknown_elements: tuple[NonBlankText, ...] = ()


def parse_composition_authoring(data: bytes) -> CompositionAuthoringV1:
    """Parse one bounded authoring document; raises ``ValueError`` on failure."""

    if not data or len(data) > 256 * 1024:
        raise ValueError("composition input is invalid")
    try:
        payload = decode_json_object(data)
        return CompositionAuthoringV1.model_validate(payload)
    except (ValueError, TypeError):
        raise ValueError("composition input is invalid") from None


def _placeholder_guide(width: int, height: int) -> CompositionGuideV1:
    return CompositionGuideV1(kind="derived_line", width=width, height=height, sha256=_VOID_DIGEST)


def build_composition(
    *,
    authoring: CompositionAuthoringV1,
    project_id: UUID,
    chapter_id: UUID,
    direction_id: str,
    page_number: int,
    page_sha256: str,
    seed_sha256: str,
    structural_manifest_id: str,
    layout_sha256: str,
    panel_id: UUID,
    panel_art_frame: ArtFrameV1,
    action: str,
    shot_scale: ShotScale,
    camera_angle: CameraAngle,
    width: int,
    height: int,
    guide_bytes: bytes | None = None,
) -> tuple[PanelCompositionV1, bytes]:
    """Build and bind one immutable plan to a derived or artist-supplied guide.

    A derived guide is rendered from the semantic geometry. An artist guide is
    accepted as opaque, verified PNG bytes and is never regenerated. Both paths
    use the same content-addressed guide identity, so an edited sketch always
    yields a new plan digest and requires a new approval.
    """

    guide_kind: Literal["derived_line", "artist_sketch"]
    if guide_bytes is None:
        guide_kind = "derived_line"
    else:
        guide_kind = "artist_sketch"
        if not guide_bytes or len(guide_bytes) > _MAX_GUIDE_BYTES:
            raise ValueError("composition guide is invalid")
        if png_dimensions(guide_bytes) != (width, height):
            raise ValueError("composition guide dimensions are invalid")
    preview = PanelCompositionV1(
        project_id=project_id,
        chapter_id=chapter_id,
        direction_id=direction_id,
        page_number=page_number,
        page_sha256=page_sha256,
        seed_sha256=seed_sha256,
        structural_manifest_id=structural_manifest_id,
        layout_sha256=layout_sha256,
        panel_id=panel_id,
        panel_art_frame=panel_art_frame,
        origin=authoring.origin,
        action=action,
        shot_scale=shot_scale,
        camera_angle=camera_angle,
        framing=authoring.framing,
        elements=authoring.elements,
        relations=authoring.relations,
        unknown_elements=authoring.unknown_elements,
        guide=_placeholder_guide(width, height),
    )
    if guide_bytes is None:
        guide_bytes = render_guide_png(preview, width=width, height=height)
    guide = CompositionGuideV1(
        kind=guide_kind,
        width=width,
        height=height,
        sha256=guide_digest(guide_bytes),
    )
    payload = preview.model_dump(mode="python")
    payload["guide"] = guide
    composition = PanelCompositionV1.model_validate(payload)
    return composition, guide_bytes


def _grounded(label: str, texts: tuple[str, ...]) -> bool:
    needle = label.casefold().strip()
    return any(needle in text.casefold() for text in texts if text)


def validate_composition_against_direction(
    composition: PanelCompositionV1,
    *,
    page: PageDirectionV1,
    panel: PanelDirectionV1,
    layout_panel: PanelLayoutV1,
    direction_id: str,
    page_sha256: str,
    seed_sha256: str,
    layout_sha256: str,
    grounding_texts: tuple[str, ...],
) -> None:
    """Fail closed when a plan is stale, redirected, or ungrounded."""

    if (
        composition.project_id != page.project_id
        or composition.chapter_id != page.chapter_id
        or composition.page_number != page.page_number
        or composition.panel_id != panel.id
        or composition.direction_id != direction_id
    ):
        raise CompositionInvalidError("stale_source")
    if (
        composition.page_sha256 != page_sha256
        or composition.seed_sha256 != seed_sha256
        or composition.layout_sha256 != layout_sha256
    ):
        raise CompositionInvalidError("stale_source")
    if (
        composition.shot_scale != panel.shot_scale
        or composition.camera_angle != panel.camera_angle
        or composition.action != panel.action_focus
    ):
        raise CompositionInvalidError("direction_mismatch")
    if (
        composition.panel_art_frame.x != layout_panel.art.x
        or composition.panel_art_frame.y != layout_panel.art.y
        or composition.panel_art_frame.width != layout_panel.art.width
        or composition.panel_art_frame.height != layout_panel.art.height
    ):
        raise CompositionInvalidError("panel_frame_mismatch")
    for element in composition.elements:
        if element.confidence != "confirmed":
            continue
        if element.grounding == "artist":
            continue
        if not _grounded(element.label, grounding_texts):
            raise CompositionInvalidError("ungrounded_element")


def authorize_composition(
    composition: PanelCompositionV1,
    approvals: tuple[CompositionApprovalV1, ...],
) -> CompositionApprovalV1:
    """Require an explicit approval for this exact plan and guide."""

    digest = composition_digest(composition)
    matching = [approval for approval in approvals if approval.composition_id == digest]
    if not matching:
        raise CompositionUnapprovedError()
    approved = [
        approval
        for approval in matching
        if approval.action == "approve" and approval.guide_sha256 == composition.guide.sha256
    ]
    if not approved:
        raise CompositionStaleError()
    return approved[0]


def approval_status(
    composition: PanelCompositionV1,
    approvals: tuple[CompositionApprovalV1, ...],
) -> str:
    try:
        authorize_composition(composition, approvals)
    except CompositionStaleError:
        return "stale"
    except CompositionUnapprovedError:
        return "unapproved"
    return "approved"


def _type_suffix(label: str, element_type: str) -> str:
    label_words = {item for item in re.split(r"[^a-z]+", label.casefold()) if item}
    type_words = {item for item in element_type.split("_") if item}
    if type_words and type_words.issubset(label_words):
        return label
    return f"{label} ({element_type.replace('_', ' ')})"


def composition_prompt_fragments(composition: PanelCompositionV1) -> tuple[str, ...]:
    """Compact, deterministic confirmed-object clauses for the render prompt."""

    labels = {element.key: element.label for element in composition.elements}
    fragments: list[str] = []
    for element in composition.elements:
        if element.confidence != "confirmed":
            continue
        fragments.append(_type_suffix(element.label, element.type))
    for relation in composition.relations:
        subject = labels.get(relation.subject)
        target = labels.get(relation.object)
        if subject is None or target is None:
            continue
        fragments.append(f"{subject} {relation.predicate.replace('_', ' ')} {target}")
    return tuple(fragment for fragment in fragments if fragment.strip())


__all__ = [
    "CompositionAuthoringV1",
    "approval_status",
    "authorize_composition",
    "build_composition",
    "composition_prompt_fragments",
    "parse_composition_authoring",
    "validate_composition_against_direction",
]
