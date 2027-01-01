"""Versioned, source-anchored StoryPlan contract and canonical codec (IO-free).

A StoryPlan owns no pixels and no page geometry. It is an immutable record of how
one chapter's Markdown source maps onto scenes, beats, pages, spoken dialogue,
advisory findings, and the visual requirements a later visual-development stage
may consume.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, Field, model_validator

from nemu_graph.domain.project_codec import (
    decode_json_object,
    encode_json,
    validated_for_write,
)
from nemu_graph.domain.values import (
    DomainModel,
    NonBlankText,
    NonNegativeInt,
    PositiveInt,
    Sha256,
)
from nemu_graph.errors import InvalidDataError

StoryPlanSchemaVersion = Literal[1]
BoundaryMode = Literal["hybrid", "explicit"]
EventKind = Literal["opaque", "dialogue"]
SceneOrigin = Literal["heading", "override", "unheaded"]
Emphasis = Literal["low", "normal", "high"]
Severity = Literal["advisory", "blocking"]
RequirementKind = Literal["character", "location", "prop", "style"]
RequirementOrigin = Literal["literal", "catalog"]

STORY_PLAN_SCHEMA_VERSION = 1
MAX_BOUNDARY_LINES = 64
MAX_STORY_PLAN_EVENTS = 256
MAX_STORY_PLAN_SCENES = 64
MAX_STORY_PLAN_PAGES = 100
MAX_STORY_PLAN_FINDINGS = 32

FINDING_CODES = frozenset(
    {
        "ambiguous_segmentation",
        "unsupported_assumption",
        "ambiguous_dialogue",
        "dropped_dialogue",
        "dialogue_rewrite",
        "invalid_dialogue_reference",
        "unknown_dialogue_reference",
        "duplicate_dialogue_reference",
        "reordered_dialogue",
        "missing_event",
        "duplicate_event",
        "reordered_event",
        "reveal_not_placed",
        "invalid_markdown",
        "invalid_scene_boundary",
        "source_limit",
        "empty_script",
    }
)
BLOCKING_FINDING_CODES = frozenset(
    {
        "ambiguous_segmentation",
        "dropped_dialogue",
        "dialogue_rewrite",
        "invalid_dialogue_reference",
        "unknown_dialogue_reference",
        "duplicate_dialogue_reference",
        "reordered_dialogue",
        "missing_event",
        "duplicate_event",
        "reordered_event",
        "invalid_markdown",
        "invalid_scene_boundary",
        "source_limit",
        "empty_script",
    }
)
ANCHORED_FINDING_CODES = frozenset(
    {
        "ambiguous_segmentation",
        "unsupported_assumption",
        "ambiguous_dialogue",
        "dropped_dialogue",
        "missing_event",
        "duplicate_event",
        "reordered_event",
        "reveal_not_placed",
    }
)

_REMEDIATION = {
    "ambiguous_segmentation": "add_scene_heading_or_boundary",
    "dropped_dialogue": "restore_missing_dialogue_event",
    "dialogue_rewrite": "restore_verbatim_dialogue",
    "invalid_dialogue_reference": "restore_dialogue_reference",
    "unknown_dialogue_reference": "reference_existing_dialogue",
    "duplicate_dialogue_reference": "remove_duplicate_dialogue_reference",
    "reordered_dialogue": "restore_dialogue_order",
    "unsupported_assumption": "supply_catalog_fact_or_source_literal",
    "ambiguous_dialogue": "add_explicit_dialogue_syntax",
    "reveal_not_placed": "add_pages_or_remove_reveal",
    "invalid_markdown": "fix_markdown_syntax",
    "invalid_scene_boundary": "fix_scene_boundary_override",
    "source_limit": "add_scene_heading_or_split_chapter",
    "empty_script": "add_chapter_content",
    "missing_event": "restore_source_event",
    "duplicate_event": "remove_duplicate_event",
    "reordered_event": "restore_source_order",
}

_PLAN_FROZEN = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)


def dialogue_id_for_event(event_id: int) -> str:
    """Return the stable source dialogue identifier for one event ordinal."""

    return f"d{event_id:04d}"


class StoryPlanOptions(DomainModel):
    """Immutable per-run planning selectors pinned at registration."""

    model_config = _PLAN_FROZEN

    schema_version: Literal[1] = 1
    boundary_mode: BoundaryMode = "hybrid"
    boundary_lines: tuple[PositiveInt, ...] = Field(default=(), max_length=MAX_BOUNDARY_LINES)
    max_pages: int = Field(default=12, strict=True, ge=1, le=MAX_STORY_PLAN_PAGES)

    @model_validator(mode="after")
    def _boundaries_are_increasing(self) -> StoryPlanOptions:
        if len(set(self.boundary_lines)) != len(self.boundary_lines):
            raise ValueError("boundary_lines: duplicate")
        if tuple(sorted(self.boundary_lines)) != self.boundary_lines:
            raise ValueError("boundary_lines: unordered")
        if self.boundary_mode == "explicit" and self.boundary_lines:
            # Explicit mode keeps overrides legal; they are hard cuts like headings.
            return self
        return self


class SourceSpan(DomainModel):
    """Half-open UTF-8 byte range plus inclusive one-based line range."""

    model_config = _PLAN_FROZEN

    byte_start: NonNegativeInt
    byte_end: NonNegativeInt
    line_start: PositiveInt
    line_end: PositiveInt

    @model_validator(mode="after")
    def _span_is_ordered(self) -> SourceSpan:
        if self.byte_end <= self.byte_start:
            raise ValueError("span: empty_or_reversed")
        if self.line_end < self.line_start:
            raise ValueError("span: line_order")
        return self


class SourceEventAnchor(DomainModel):
    """One source event without its text; identity is span plus digest."""

    model_config = _PLAN_FROZEN

    event_id: PositiveInt
    kind: EventKind
    span: SourceSpan
    sha256: Sha256


class StoryDialogue(DomainModel):
    """One verbatim explicit dialogue payload anchored inside its event."""

    model_config = _PLAN_FROZEN

    event_id: PositiveInt
    speaker: NonBlankText
    payload: NonBlankText
    payload_span: SourceSpan
    sha256: Sha256

    @property
    def dialogue_id(self) -> str:
        """Stable identifier for this canonical dialogue record."""

        return dialogue_id_for_event(self.event_id)


class StorySceneRecord(DomainModel):
    """One contiguous scene over an inclusive source-event interval."""

    model_config = _PLAN_FROZEN

    scene_id: NonBlankText
    event_start: PositiveInt
    event_end: PositiveInt
    label: NonBlankText | None = None
    origin: SceneOrigin

    @model_validator(mode="after")
    def _event_range_is_ordered(self) -> StorySceneRecord:
        if self.event_end < self.event_start:
            raise ValueError("scene: reversed_range")
        return self


class StoryBeatRecord(DomainModel):
    """One ordered beat over one or more consecutive source events."""

    model_config = _PLAN_FROZEN

    beat_id: NonBlankText
    event_ids: tuple[PositiveInt, ...] = Field(min_length=1)
    spans: tuple[SourceSpan, ...] = Field(min_length=1)
    emphasis: Emphasis = "normal"

    @model_validator(mode="after")
    def _beat_is_consistent(self) -> StoryBeatRecord:
        if len(self.event_ids) != len(self.spans):
            raise ValueError("beat: span_count")
        if len(set(self.event_ids)) != len(self.event_ids):
            raise ValueError("beat: duplicate_event")
        if tuple(sorted(self.event_ids)) != self.event_ids:
            raise ValueError("beat: unordered_event")
        for previous, current in zip(self.event_ids, self.event_ids[1:], strict=False):
            if current != previous + 1:
                raise ValueError("beat: noncontiguous_event")
        return self


class StoryPageRecord(DomainModel):
    """One page as ordered beat references and an optional page-turn reveal."""

    model_config = _PLAN_FROZEN

    page_number: PositiveInt
    beat_ids: tuple[NonBlankText, ...] = Field(min_length=1)
    reveal_beat_id: NonBlankText | None = None
    reveal_event_ids: tuple[PositiveInt, ...] = ()

    @model_validator(mode="after")
    def _reveal_is_paired(self) -> StoryPageRecord:
        if (self.reveal_beat_id is None) != (not self.reveal_event_ids):
            raise ValueError("page: reveal_pairing")
        if self.reveal_beat_id is not None:
            if self.reveal_beat_id not in self.beat_ids:
                raise ValueError("page: reveal_beat_not_on_page")
            if self.beat_ids[0] != self.reveal_beat_id:
                raise ValueError("page: reveal_not_at_start")
            if tuple(sorted(set(self.reveal_event_ids))) != self.reveal_event_ids:
                raise ValueError("page: reveal_evidence")
        return self


class VisualRequirement(DomainModel):
    """A source-anchored character, location, prop, or style requirement."""

    model_config = _PLAN_FROZEN

    kind: RequirementKind
    label: NonBlankText
    source_event_ids: tuple[PositiveInt, ...] = Field(min_length=1)
    origin: RequirementOrigin
    catalog_ref: NonBlankText | None = None

    @model_validator(mode="after")
    def _requirement_is_consistent(self) -> VisualRequirement:
        if tuple(sorted(set(self.source_event_ids))) != self.source_event_ids:
            raise ValueError("visual_requirement: evidence_order")
        if self.origin == "catalog" and self.catalog_ref is None:
            raise ValueError("visual_requirement: catalog_ref_required")
        if self.catalog_ref is not None and self.kind not in (
            "character",
            "location",
            "style",
        ):
            raise ValueError("visual_requirement: catalog_ref_kind")
        return self


class CoverageFinding(DomainModel):
    """A safe, source-anchored planning finding."""

    model_config = _PLAN_FROZEN

    code: NonBlankText
    event_ids: tuple[PositiveInt, ...] = ()
    spans: tuple[SourceSpan, ...] = ()
    severity: Severity
    remediation: NonBlankText | None = None

    @model_validator(mode="after")
    def _finding_is_consistent(self) -> CoverageFinding:
        if self.code not in FINDING_CODES:
            raise ValueError("finding: unknown_code")
        if tuple(sorted(set(self.event_ids))) != self.event_ids:
            raise ValueError("finding: event_order")
        if len(self.spans) != len(self.event_ids):
            raise ValueError("finding: span_count")
        if self.code in BLOCKING_FINDING_CODES and self.severity != "blocking":
            raise ValueError("finding: blocking_required")
        if self.severity == "blocking" and self.code not in BLOCKING_FINDING_CODES:
            raise ValueError("finding: advisory_required")
        return self


class StoryPlan(DomainModel):
    """Canonical StoryPlan v1 with complete source traceability."""

    model_config = _PLAN_FROZEN

    schema_version: StoryPlanSchemaVersion = 1
    project_id: UUID
    chapter_id: UUID
    base_revision_id: UUID
    source_sha256: Sha256
    source_length: PositiveInt
    options: StoryPlanOptions
    structural_spans: tuple[SourceSpan, ...] = ()
    events: tuple[SourceEventAnchor, ...] = Field(min_length=1, max_length=MAX_STORY_PLAN_EVENTS)
    scenes: tuple[StorySceneRecord, ...] = Field(min_length=1, max_length=MAX_STORY_PLAN_SCENES)
    beats: tuple[StoryBeatRecord, ...] = Field(min_length=1, max_length=MAX_STORY_PLAN_EVENTS)
    pages: tuple[StoryPageRecord, ...] = Field(min_length=1, max_length=MAX_STORY_PLAN_PAGES)
    dialogue: tuple[StoryDialogue, ...] = ()
    findings: tuple[CoverageFinding, ...] = Field(max_length=MAX_STORY_PLAN_FINDINGS)
    visual_requirements: tuple[VisualRequirement, ...] = ()

    @model_validator(mode="after")
    def _plan_is_consistent(self) -> StoryPlan:
        _validate_plan(self)
        return self


def _validate_plan(plan: StoryPlan) -> None:
    anchors = plan.events
    if [anchor.event_id for anchor in anchors] != list(range(1, len(anchors) + 1)):
        raise ValueError("plan: event_ids")
    _require_ordered_spans([anchor.span for anchor in anchors], "plan: event_spans")
    _require_ordered_spans(plan.structural_spans, "plan: structural_spans")
    _require_partition(
        [*plan.structural_spans, *(anchor.span for anchor in anchors)],
        plan.source_length,
    )

    _validate_scenes(plan, anchors)
    _validate_beats(plan, anchors)
    _validate_pages(plan)
    _validate_dialogue(plan, anchors)
    _validate_findings(plan, anchors)
    _validate_visual_requirements(plan)


def _require_ordered_spans(spans: Sequence[SourceSpan], reason: str) -> None:
    for previous, current in zip(spans, spans[1:], strict=False):
        if current.byte_start < previous.byte_end:
            raise ValueError(reason)
        if current.line_start < previous.line_start:
            raise ValueError(reason)


def _require_partition(spans: list[SourceSpan], length: int) -> None:
    ordered = sorted(spans, key=lambda span: span.byte_start)
    cursor = 0
    for span in ordered:
        if span.byte_start != cursor:
            raise ValueError("plan: coverage_gap")
        cursor = span.byte_end
    if cursor != length:
        raise ValueError("plan: coverage_end")


def _validate_scenes(plan: StoryPlan, anchors: tuple[SourceEventAnchor, ...]) -> None:
    expected = 1
    for scene in plan.scenes:
        if scene.event_start != expected:
            raise ValueError("plan: scene_coverage")
        if scene.event_end < scene.event_start:
            raise ValueError("plan: scene_range")
        expected = scene.event_end + 1
    if expected != len(anchors) + 1:
        raise ValueError("plan: scene_coverage")


def _validate_beats(plan: StoryPlan, anchors: tuple[SourceEventAnchor, ...]) -> None:
    by_id = {anchor.event_id: anchor for anchor in anchors}
    flattened: list[int] = []
    for beat in plan.beats:
        for event_id, span in zip(beat.event_ids, beat.spans, strict=True):
            anchor = by_id.get(event_id)
            if anchor is None:
                raise ValueError("plan: beat_unknown_event")
            if anchor.span != span:
                raise ValueError("plan: beat_span_mismatch")
            flattened.append(event_id)
    if flattened != list(range(1, len(anchors) + 1)):
        raise ValueError("plan: beat_coverage")


def _validate_pages(plan: StoryPlan) -> None:
    beat_ids = [beat.beat_id for beat in plan.beats]
    flattened: list[str] = []
    reveal_pages: dict[str, int] = {}
    for index, page in enumerate(plan.pages, start=1):
        if page.page_number != index:
            raise ValueError("plan: page_numbering")
        flattened.extend(page.beat_ids)
        if page.reveal_beat_id is not None:
            if page.page_number == 1:
                raise ValueError("plan: reveal_on_first_page")
            reveal_pages[page.reveal_beat_id] = page.page_number
    if flattened != beat_ids:
        raise ValueError("plan: page_coverage")
    if len(plan.pages) > plan.options.max_pages:
        raise ValueError("plan: page_budget")
    starts: dict[str, int] = {}
    for page in plan.pages:
        starts[page.beat_ids[0]] = page.page_number
    by_beat = {beat.beat_id: beat for beat in plan.beats}
    for page in plan.pages:
        if page.reveal_beat_id is None:
            continue
        beat = by_beat.get(page.reveal_beat_id)
        if beat is None:
            raise ValueError("plan: reveal_unknown_beat")
        if page.reveal_event_ids and not set(page.reveal_event_ids).issubset(beat.event_ids):
            raise ValueError("plan: reveal_evidence_outside_beat")
        if starts.get(page.reveal_beat_id) != reveal_pages[page.reveal_beat_id]:
            raise ValueError("plan: reveal_page")


def _validate_dialogue(plan: StoryPlan, anchors: tuple[SourceEventAnchor, ...]) -> None:
    explicit = {anchor.event_id for anchor in anchors if anchor.kind == "dialogue"}
    seen: set[int] = set()
    for line in plan.dialogue:
        if line.event_id in seen:
            raise ValueError("plan: duplicate_dialogue")
        seen.add(line.event_id)
        if line.event_id not in explicit:
            raise ValueError("plan: dialogue_without_event")
        anchor = anchors[line.event_id - 1]
        payload = line.payload.encode("utf-8")
        if hashlib.sha256(payload).hexdigest() != line.sha256:
            raise ValueError("plan: dialogue_digest")
        if line.payload_span.byte_end - line.payload_span.byte_start != len(payload):
            raise ValueError("plan: dialogue_span_length")
        if not (
            anchor.span.byte_start <= line.payload_span.byte_start
            and line.payload_span.byte_end <= anchor.span.byte_end
        ):
            raise ValueError("plan: dialogue_span_outside_event")
        if not (
            anchor.span.line_start <= line.payload_span.line_start
            and line.payload_span.line_end <= anchor.span.line_end
        ):
            raise ValueError("plan: dialogue_line_outside_event")
    if seen != explicit:
        raise ValueError("plan: dialogue_coverage")


def _validate_findings(plan: StoryPlan, anchors: tuple[SourceEventAnchor, ...]) -> None:
    by_id = {anchor.event_id: anchor for anchor in anchors}
    for finding in plan.findings:
        if finding.severity == "blocking":
            raise ValueError("plan: blocking_finding")
        if finding.code in ANCHORED_FINDING_CODES and not finding.event_ids:
            raise ValueError("plan: finding_anchor_required")
        for event_id, span in zip(finding.event_ids, finding.spans, strict=True):
            anchor = by_id.get(event_id)
            if anchor is None:
                raise ValueError("plan: finding_event")
            if anchor.span != span:
                raise ValueError("plan: finding_span")


def _validate_visual_requirements(plan: StoryPlan) -> None:
    count = len(plan.events)
    seen: set[tuple[str, str, str | None]] = set()
    for requirement in plan.visual_requirements:
        if requirement.source_event_ids[-1] > count:
            raise ValueError("plan: visual_event")
        identity = (requirement.kind, requirement.label, requirement.catalog_ref)
        if identity in seen:
            raise ValueError("plan: visual_duplicate")
        seen.add(identity)


def encode_story_plan(plan: StoryPlan) -> bytes:
    """Serialize a validated plan as canonical UTF-8 JSON."""

    validated = validated_for_write(plan)
    if not isinstance(validated, StoryPlan):
        raise ValueError("story plan validation produced another type")
    return encode_json(validated)


def decode_story_plan(data: bytes) -> StoryPlan:
    """Read canonical StoryPlan bytes and re-validate every invariant."""

    payload = decode_json_object(data)
    version = payload.get("schema_version")
    if type(version) is not int or version != STORY_PLAN_SCHEMA_VERSION:
        raise ValueError("schema_version: unsupported")
    try:
        return StoryPlan.model_validate(payload)
    except Exception:
        raise ValueError("story plan is invalid") from None


def story_plan_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def remediation_for(code: str) -> str:
    return _REMEDIATION.get(code, "inspect_source_and_retry")


def blocking_finding(code: str) -> str:
    return "blocking" if code in BLOCKING_FINDING_CODES else "advisory"


class ScriptMarkdownError(InvalidDataError):
    """A bounded Markdown source or option selection is unusable."""

    def __init__(self, finding_code: str) -> None:
        if finding_code not in FINDING_CODES:
            finding_code = "invalid_markdown"
        super().__init__("script markdown is invalid")
        self.finding_code = finding_code


__all__ = [
    "ANCHORED_FINDING_CODES",
    "BLOCKING_FINDING_CODES",
    "BoundaryMode",
    "CoverageFinding",
    "Emphasis",
    "EventKind",
    "FINDING_CODES",
    "MAX_STORY_PLAN_EVENTS",
    "MAX_STORY_PLAN_FINDINGS",
    "MAX_STORY_PLAN_PAGES",
    "MAX_STORY_PLAN_SCENES",
    "RequirementKind",
    "RequirementOrigin",
    "STORY_PLAN_SCHEMA_VERSION",
    "ScriptMarkdownError",
    "Severity",
    "SourceEventAnchor",
    "SourceSpan",
    "StoryBeatRecord",
    "StoryDialogue",
    "StoryPageRecord",
    "StoryPlan",
    "StoryPlanOptions",
    "StorySceneRecord",
    "VisualRequirement",
    "blocking_finding",
    "decode_story_plan",
    "dialogue_id_for_event",
    "encode_story_plan",
    "remediation_for",
    "story_plan_digest",
]
