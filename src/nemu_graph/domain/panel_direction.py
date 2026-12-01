"""Versioned, renderer-neutral panel-direction contract (IO-free).

Panel direction owns creative screen choices only: shot scale, camera angle,
blocking, eyelines, pacing, transitions, emphasis, and semantic space
reservations. It never owns pixels, geometry, prompts, or story text. Source
text is carried verbatim from a published StoryPlan and a page is addressed by
the SHA-256 of its canonical bytes so a page can be read and redirected on its
own.

The creative :class:`nemu_graph.domain.project.Panel` schema and the
``VisualProjectionV1(kind="panel_direction")`` contract remain different
artifacts. This module deliberately introduces a separate codec.
"""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Literal
from uuid import UUID, uuid5

from pydantic import AfterValidator, ConfigDict, Field, field_validator, model_validator

from nemu_graph.domain.continuity import ContinuityStateV1, ScopeSubjectV1, TraitDeclaration
from nemu_graph.domain.project_codec import (
    decode_json_object,
    encode_json,
    validated_for_write,
)
from nemu_graph.domain.values import (
    FrozenDomainModel,
    NonBlankText,
    PositiveInt,
    Sha256,
    VersionRef,
)

PANEL_DIRECTION_SCHEMA_VERSION = 1
PANEL_DIRECTION_PAGE_SCHEMA_VERSION = 2
PANEL_DIRECTION_SEED_SCHEMA_VERSION = 2
PANEL_DIRECTION_RECIPE_VERSION = 1
MAX_PANELS_PER_PAGE = 32
MAX_REGIONS_PER_PANEL = 32
MAX_PAGE_DIRECTION_BYTES = 256 * 1024
MAX_SEED_BYTES = 256 * 1024
MAX_CREATIVE_CODEPOINTS = 240
MAX_DESIGN_TEXT_CODEPOINTS = 512
MAX_EXCERPT_CODEPOINTS = 2048

Role = Literal["story", "silent", "reaction"]
ShotScale = Literal["establishing", "wide", "medium", "close", "extreme_close", "detail"]
CameraAngle = Literal["eye_level", "high", "low", "overhead", "over_shoulder", "oblique"]
BlockingLane = Literal["left", "center", "right", "offscreen"]
BlockingDepth = Literal["foreground", "middle", "background"]
EyelineLook = Literal["left", "center", "right", "offscreen", "averted"]
PanelEmphasis = Literal["low", "normal", "high"]
PanelPacing = Literal["quick", "steady", "hold"]
IncomingTransition = Literal["start", "moment", "action", "subject", "scene", "aspect", "page_turn"]
AxisMode = Literal["establish", "maintain", "reset", "neutral"]
TurnOut = Literal["none", "hold", "tease"]
RevealMode = Literal["none", "reveal"]
TextKind = Literal["dialogue", "caption", "sfx"]
RegionKind = Literal["visual_focus", "dialogue", "caption", "sfx"]
RegionPreference = Literal["any", "upper", "lower", "leading", "trailing"]
DesignSlotKind = Literal["project_style", "character", "appearance", "location"]
DesignTextOrigin = Literal["approved", "catalog", "declaration", "source"]
SubjectKind = Literal["character", "location"]
SubjectOrigin = Literal["continuity", "catalog", "literal"]


def direction_text_kind(speaker: str) -> TextKind:
    """Classify one published speaker alias into the platform text kind."""

    if speaker == "SFX":
        return "sfx"
    if speaker == "Narrator":
        return "caption"
    return "dialogue"


def _creative_text(value: str) -> str:
    if len(value) > MAX_CREATIVE_CODEPOINTS:
        raise ValueError("text: too_long")
    return value


def _design_text(value: str) -> str:
    if len(value) > MAX_DESIGN_TEXT_CODEPOINTS:
        raise ValueError("text: too_long")
    return value


def _excerpt(value: str) -> str:
    if len(value) > MAX_EXCERPT_CODEPOINTS:
        raise ValueError("excerpt: too_long")
    return value


CreativeText = Annotated[NonBlankText, AfterValidator(_creative_text)]
DesignText = Annotated[NonBlankText, AfterValidator(_design_text)]
ExcerptText = Annotated[NonBlankText, AfterValidator(_excerpt)]

_FROZEN = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)
_SUPPORTED_PAGE_VERSIONS = (1, PANEL_DIRECTION_PAGE_SCHEMA_VERSION)
_SUPPORTED_SEED_VERSIONS = (1, PANEL_DIRECTION_SEED_SCHEMA_VERSION)


def _check_page_version(value: object) -> object:
    if type(value) is not int or value not in _SUPPORTED_PAGE_VERSIONS:
        raise ValueError("schema_version: unsupported")
    return value


def _check_seed_version(value: object) -> object:
    if type(value) is not int or value not in _SUPPORTED_SEED_VERSIONS:
        raise ValueError("schema_version: unsupported")
    return value


class BlockingEntryV1(FrozenDomainModel):
    """One subject's semantic screen lane and depth; never page coordinates."""

    model_config = _FROZEN

    subject_key: NonBlankText
    subject_label: NonBlankText | None = None
    lane: BlockingLane
    depth: BlockingDepth


class EyelineEntryV1(FrozenDomainModel):
    """One visible looker's semantic gaze direction."""

    model_config = _FROZEN

    subject_key: NonBlankText
    subject_label: NonBlankText | None = None
    look: EyelineLook
    target_subject_key: NonBlankText | None = None
    target_subject_label: NonBlankText | None = None

    @model_validator(mode="after")
    def _target_matches_look(self) -> EyelineEntryV1:
        if self.look == "averted" and self.target_subject_key is not None:
            raise ValueError("eyeline: averted_target")
        return self


class RegionV1(FrozenDomainModel):
    """One ordered semantic space reservation inside a panel."""

    model_config = _FROZEN

    ordinal: PositiveInt
    kind: RegionKind
    preference: RegionPreference = "any"


class TextAllocationV1(FrozenDomainModel):
    """One verbatim source line assigned to a matching text region."""

    model_config = _FROZEN

    event_id: PositiveInt
    kind: TextKind
    text: NonBlankText
    sha256: Sha256
    region_ordinal: PositiveInt

    @model_validator(mode="after")
    def _digest_matches_text(self) -> TextAllocationV1:
        if hashlib.sha256(self.text.encode("utf-8")).hexdigest() != self.sha256:
            raise ValueError("text_allocation: digest")
        return self


class PanelDirectionV1(FrozenDomainModel):
    """Creative direction for exactly one RTL narrative slot."""

    model_config = _FROZEN

    id: UUID
    beat_ids: tuple[NonBlankText, ...] = Field(min_length=1)
    role: Role
    shot_scale: ShotScale
    camera_angle: CameraAngle
    blocking: tuple[BlockingEntryV1, ...] = Field(default=(), max_length=MAX_REGIONS_PER_PANEL)
    eyelines: tuple[EyelineEntryV1, ...] = Field(default=(), max_length=MAX_REGIONS_PER_PANEL)
    action_focus: CreativeText
    emotional_intent: CreativeText
    emphasis: PanelEmphasis
    pacing: PanelPacing
    incoming_transition: IncomingTransition
    axis: AxisMode
    turn_out: TurnOut = "none"
    reveal: RevealMode = "none"
    text_allocations: tuple[TextAllocationV1, ...] = Field(
        default=(), max_length=MAX_REGIONS_PER_PANEL
    )
    regions: tuple[RegionV1, ...] = Field(min_length=1, max_length=MAX_REGIONS_PER_PANEL)
    segment: PositiveInt | None = None

    @model_validator(mode="after")
    def _panel_is_consistent(self) -> PanelDirectionV1:
        if len(set(self.beat_ids)) != len(self.beat_ids):
            raise ValueError("panel: duplicate_beat")
        keys = [entry.subject_key for entry in self.blocking]
        if len(set(keys)) != len(keys):
            raise ValueError("panel: duplicate_blocking_subject")
        looks = [entry.subject_key for entry in self.eyelines]
        if len(set(looks)) != len(looks):
            raise ValueError("panel: duplicate_eyeline_subject")
        for entry in self.eyelines:
            if entry.target_subject_key == entry.subject_key:
                raise ValueError("panel: self_eyeline")

        ordinals = [region.ordinal for region in self.regions]
        if ordinals != list(range(1, len(self.regions) + 1)):
            raise ValueError("panel: region_order")
        focus = [region for region in self.regions if region.kind == "visual_focus"]
        if len(focus) != 1:
            raise ValueError("panel: visual_focus")
        if self.role in ("silent", "reaction") and len(self.regions) != 1:
            raise ValueError("panel: silent_text_region")
        if self.role in ("silent", "reaction") and self.text_allocations:
            raise ValueError("panel: silent_text_allocation")

        regions = {region.ordinal: region for region in self.regions}
        used: set[int] = set()
        events: set[int] = set()
        for allocation in self.text_allocations:
            region = regions.get(allocation.region_ordinal)
            if region is None:
                raise ValueError("panel: missing_text_region")
            if region.kind != allocation.kind:
                raise ValueError("panel: text_region_kind")
            if allocation.region_ordinal in used:
                raise ValueError("panel: duplicate_text_region")
            if allocation.event_id in events:
                raise ValueError("panel: duplicate_text_event")
            used.add(allocation.region_ordinal)
            events.add(allocation.event_id)
        text_regions = {region.ordinal for region in self.regions if region.kind != "visual_focus"}
        if used != text_regions:
            raise ValueError("panel: unused_text_region")
        return self


class DirectionAssetPinV1(FrozenDomainModel):
    """One exact approved concept asset resolved from the pinned catalog."""

    model_config = _FROZEN

    asset: VersionRef
    blob_id: UUID
    blob_sha256: Sha256


class DirectionDesignRecordV1(FrozenDomainModel):
    """One bounded approved-design guidance record."""

    model_config = _FROZEN

    field: NonBlankText
    text: NonBlankText


class DirectionDesignPinV1(FrozenDomainModel):
    """One approved design record with its exact dependency digest."""

    model_config = _FROZEN

    kind: DesignSlotKind
    subject_id: UUID | None = None
    entry: VersionRef
    approval: VersionRef
    variant: VersionRef
    assets: tuple[DirectionAssetPinV1, ...] = Field(default=(), max_length=64)
    records: tuple[DirectionDesignRecordV1, ...] = Field(default=(), max_length=64)
    avoid: tuple[NonBlankText, ...] = Field(default=(), max_length=8)
    sha256: Sha256

    @model_validator(mode="after")
    def _identity_is_consistent(self) -> DirectionDesignPinV1:
        if (self.kind == "project_style") != (self.subject_id is None):
            raise ValueError("design_pin: subject")
        if self.kind != "project_style" and self.avoid:
            raise ValueError("design_pin: avoid")
        expected = design_pin_digest(
            kind=self.kind,
            subject_id=self.subject_id,
            entry=self.entry,
            approval=self.approval,
            variant=self.variant,
            assets=self.assets,
            records=self.records,
            avoid=self.avoid,
        )
        if expected != self.sha256:
            raise ValueError("design_pin: digest")
        return self


class DirectionDesignTextV1(FrozenDomainModel):
    """Per-slot textual fallback when no approved design applies."""

    model_config = _FROZEN

    kind: DesignSlotKind
    subject_id: UUID | None = None
    text: DesignText
    origin: DesignTextOrigin
    entry: VersionRef | None = None

    @model_validator(mode="after")
    def _identity_is_consistent(self) -> DirectionDesignTextV1:
        if self.kind == "project_style" and self.subject_id is not None:
            raise ValueError("design_text: subject")
        if self.kind == "project_style" and self.entry is not None and self.origin != "catalog":
            raise ValueError("design_text: entry")
        if self.origin == "approved" and self.entry is None:
            raise ValueError("design_text: entry")
        return self


class DirectionBeatSnapshotV1(FrozenDomainModel):
    """Exact continuity state captured after one beat's final source event."""

    model_config = _FROZEN

    beat_id: NonBlankText
    scene_id: NonBlankText
    event_id: PositiveInt
    state: ContinuityStateV1
    subject_ids: tuple[UUID, ...] = ()
    scope_subjects: tuple[ScopeSubjectV1, ...] = ()
    location_id: UUID | None = None
    location_name: NonBlankText | None = None
    location_catalog_ref: VersionRef | None = None

    @model_validator(mode="after")
    def _subjects_are_ordered(self) -> DirectionBeatSnapshotV1:
        if self.subject_ids != tuple(sorted(set(self.subject_ids), key=str)):
            raise ValueError("beat_snapshot: subject_order")
        if self.subject_ids != tuple(
            sorted({subject.id for subject in self.scope_subjects}, key=str)
        ):
            raise ValueError("beat_snapshot: scope_ids")
        if (self.location_id is None) != (self.location_name is None):
            raise ValueError("beat_snapshot: location")
        if self.location_catalog_ref is not None and self.location_id is None:
            raise ValueError("beat_snapshot: location_ref")
        return self


class DirectionSubjectV1(FrozenDomainModel):
    """One page-local subject alias exposed to the creative model."""

    model_config = _FROZEN

    alias: PositiveInt
    kind: SubjectKind
    subject_id: UUID | None = None
    name: NonBlankText
    catalog_ref: VersionRef | None = None
    traits: tuple[TraitDeclaration, ...] = ()
    costume_id: UUID | None = None
    costume_label: NonBlankText | None = None
    costume_catalog_ref: VersionRef | None = None
    beat_ids: tuple[NonBlankText, ...] = ()
    absent_beat_ids: tuple[NonBlankText, ...] = ()
    origin: SubjectOrigin

    @model_validator(mode="after")
    def _subject_is_consistent(self) -> DirectionSubjectV1:
        if self.kind == "location" and self.subject_id is None and self.origin != "literal":
            raise ValueError("subject: location_id")
        if self.costume_id is not None and self.costume_label is None:
            raise ValueError("subject: costume_label")
        if not set(self.absent_beat_ids).issubset(self.beat_ids):
            raise ValueError("subject: absent_scope")
        return self


class DirectionBeatV1(FrozenDomainModel):
    """One ordered source beat with its exact event ids and excerpt."""

    model_config = _FROZEN

    alias: PositiveInt
    beat_id: NonBlankText
    scene_id: NonBlankText
    scene_ids: tuple[NonBlankText, ...] = ()
    event_ids: tuple[PositiveInt, ...] = Field(min_length=1)
    excerpt: ExcerptText

    @model_validator(mode="after")
    def _events_are_ordered(self) -> DirectionBeatV1:
        if self.event_ids != tuple(sorted(set(self.event_ids))):
            raise ValueError("beat: event_order")
        if self.scene_ids:
            if len(set(self.scene_ids)) != len(self.scene_ids):
                raise ValueError("beat: duplicate_scene")
            if self.scene_id not in self.scene_ids:
                raise ValueError("beat: scene_ids")
        return self


class DirectionExcerptV1(FrozenDomainModel):
    """One exact page-local source event excerpt."""

    model_config = _FROZEN

    event_id: PositiveInt
    text: ExcerptText
    sha256: Sha256

    @model_validator(mode="after")
    def _digest_matches(self) -> DirectionExcerptV1:
        if hashlib.sha256(self.text.encode("utf-8")).hexdigest() != self.sha256:
            raise ValueError("excerpt: digest")
        return self


class DirectionTextSourceV1(FrozenDomainModel):
    """One verbatim text ledger entry addressable by a one-based alias."""

    model_config = _FROZEN

    alias: PositiveInt
    event_id: PositiveInt
    kind: TextKind
    speaker: NonBlankText
    payload: NonBlankText
    sha256: Sha256

    @model_validator(mode="after")
    def _digest_matches(self) -> DirectionTextSourceV1:
        if hashlib.sha256(self.payload.encode("utf-8")).hexdigest() != self.sha256:
            raise ValueError("text_source: digest")
        return self


class DirectionSegmentV1(FrozenDomainModel):
    """One depicted beat/scene capture with its immutable visual bindings.

    A page exposes one segment per verified beat/scene capture. The creative
    model selects exactly one segment for a panel so a single image can never
    combine incompatible cast, costume or location states.
    """

    model_config = _FROZEN

    alias: PositiveInt
    beat_id: NonBlankText
    scene_id: NonBlankText
    capture_event_id: PositiveInt
    subject_ids: tuple[UUID, ...] = ()
    subject_keys: tuple[NonBlankText, ...] = ()
    location_id: UUID | None = None
    location_name: NonBlankText | None = None
    design_pin_sha256: tuple[Sha256, ...] = ()
    design_text_sha256: tuple[Sha256, ...] = ()

    @model_validator(mode="after")
    def _segment_is_consistent(self) -> DirectionSegmentV1:
        if self.subject_ids != tuple(sorted(set(self.subject_ids), key=str)):
            raise ValueError("segment: subject_order")
        if len(set(self.subject_keys)) != len(self.subject_keys):
            raise ValueError("segment: duplicate_subject")
        if (self.location_id is None) != (self.location_name is None):
            raise ValueError("segment: location")
        for digest in (*self.design_pin_sha256, *self.design_text_sha256):
            if len(digest) != 64:
                raise ValueError("segment: digest")
        if len(set(self.design_pin_sha256)) != len(self.design_pin_sha256):
            raise ValueError("segment: duplicate_pin")
        if len(set(self.design_text_sha256)) != len(self.design_text_sha256):
            raise ValueError("segment: duplicate_text")
        return self


class DirectionPageSeedV1(FrozenDomainModel):
    """Verified, page-local immutable facts used to make creative decisions."""

    model_config = _FROZEN

    schema_version: int = 1
    project_id: UUID
    chapter_id: UUID
    base_revision_id: UUID
    visual_revision_id: UUID
    story_plan_id: Sha256
    continuity_id: Sha256
    page_number: PositiveInt
    page_count: PositiveInt
    page_turn: bool
    reveal_event_ids: tuple[PositiveInt, ...] = ()
    beats: tuple[DirectionBeatV1, ...] = Field(min_length=1)
    excerpts: tuple[DirectionExcerptV1, ...] = ()
    text_ledger: tuple[DirectionTextSourceV1, ...] = ()
    subjects: tuple[DirectionSubjectV1, ...] = ()
    continuity: tuple[DirectionBeatSnapshotV1, ...] = ()
    segments: tuple[DirectionSegmentV1, ...] = ()
    design_pins: tuple[DirectionDesignPinV1, ...] = ()
    design_text: tuple[DirectionDesignTextV1, ...] = ()

    @field_validator("schema_version", mode="before")
    @classmethod
    def _version_is_exact_integer(cls, value: object) -> object:
        return _check_seed_version(value)

    @model_validator(mode="after")
    def _seed_is_consistent(self) -> DirectionPageSeedV1:
        if self.page_turn != (self.page_number > 1):
            raise ValueError("seed: page_turn")
        if self.page_number > self.page_count:
            raise ValueError("seed: page_number")
        if [beat.alias for beat in self.beats] != list(range(1, len(self.beats) + 1)):
            raise ValueError("seed: beat_alias")
        if len({beat.beat_id for beat in self.beats}) != len(self.beats):
            raise ValueError("seed: duplicate_beat")
        if [subject.alias for subject in self.subjects] != list(range(1, len(self.subjects) + 1)):
            raise ValueError("seed: subject_alias")
        if [entry.alias for entry in self.text_ledger] != list(range(1, len(self.text_ledger) + 1)):
            raise ValueError("seed: text_alias")
        beat_ids = {beat.beat_id for beat in self.beats}
        for name in ("beat_ids", "absent_beat_ids"):
            for subject in self.subjects:
                if not set(getattr(subject, name)).issubset(beat_ids):
                    raise ValueError("seed: subject_scope")
        for snapshot in self.continuity:
            if snapshot.beat_id not in beat_ids:
                raise ValueError("seed: snapshot_beat")
        if self.continuity and {snapshot.beat_id for snapshot in self.continuity} != beat_ids:
            raise ValueError("seed: snapshot_coverage")
        _validate_segments(self.schema_version, self.segments, self.beats, self.continuity)
        page_events = {event_id for beat in self.beats for event_id in beat.event_ids}
        if not set(self.reveal_event_ids).issubset(page_events):
            raise ValueError("seed: reveal_scope")
        if tuple(sorted(set(self.reveal_event_ids))) != self.reveal_event_ids:
            raise ValueError("seed: reveal_order")
        pin_keys = [
            (
                pin.kind,
                "" if pin.subject_id is None else str(pin.subject_id),
                str(pin.entry.id),
                pin.entry.version,
            )
            for pin in self.design_pins
        ]
        if pin_keys != sorted(set(pin_keys)):
            raise ValueError("seed: design_pin_order")
        text_keys = [
            (
                text.kind,
                "" if text.subject_id is None else str(text.subject_id),
                text.origin,
                text.text,
            )
            for text in self.design_text
        ]
        if len(text_keys) != len(set(text_keys)):
            raise ValueError("seed: duplicate_design_text")
        return self


class PageDirectionV1(FrozenDomainModel):
    """One independently addressable page of typed creative direction."""

    model_config = _FROZEN

    schema_version: int = 1
    project_id: UUID
    chapter_id: UUID
    base_revision_id: UUID
    visual_revision_id: UUID
    story_plan_id: Sha256
    continuity_id: Sha256
    page_number: PositiveInt
    page_count: PositiveInt
    page_turn: bool
    reveal_event_ids: tuple[PositiveInt, ...] = ()
    beats: tuple[DirectionBeatV1, ...] = Field(min_length=1)
    panels: tuple[PanelDirectionV1, ...] = Field(min_length=1, max_length=MAX_PANELS_PER_PAGE)
    continuity: tuple[DirectionBeatSnapshotV1, ...] = ()
    segments: tuple[DirectionSegmentV1, ...] = ()
    design_pins: tuple[DirectionDesignPinV1, ...] = ()
    design_text: tuple[DirectionDesignTextV1, ...] = ()

    @field_validator("schema_version", mode="before")
    @classmethod
    def _version_is_exact_integer(cls, value: object) -> object:
        return _check_page_version(value)

    @model_validator(mode="after")
    def _page_is_consistent(self) -> PageDirectionV1:
        if self.page_turn != (self.page_number > 1):
            raise ValueError("page: page_turn")
        if self.page_number > self.page_count:
            raise ValueError("page: page_number")
        if [beat.alias for beat in self.beats] != list(range(1, len(self.beats) + 1)):
            raise ValueError("page: beat_alias")
        if len({beat.beat_id for beat in self.beats}) != len(self.beats):
            raise ValueError("page: duplicate_beat")
        panel_ids = [panel.id for panel in self.panels]
        if len(set(panel_ids)) != len(panel_ids):
            raise ValueError("page: duplicate_panel")
        by_beat = {beat.beat_id: beat for beat in self.beats}
        primary = [panel for panel in self.panels if panel.role == "story"]
        if not primary:
            raise ValueError("page: no_story_panel")
        flattened: list[str] = []
        for panel in primary:
            if any(beat_id not in by_beat for beat_id in panel.beat_ids):
                raise ValueError("page: unknown_beat")
            flattened.extend(panel.beat_ids)
        if flattened != [beat.beat_id for beat in self.beats]:
            raise ValueError("page: beat_coverage")
        _validate_supplemental_panels(self.panels, primary, by_beat)
        _validate_reveal(self)
        _validate_text_scope(self, by_beat)
        _validate_segments(self.schema_version, self.segments, self.beats, self.continuity)
        if self.schema_version >= 2:
            _validate_page_segments(self.segments, self.panels)
        elif self.segments or any(panel.segment is not None for panel in self.panels):
            raise ValueError("page: v1_segment")
        if self.continuity and {snapshot.beat_id for snapshot in self.continuity} != set(by_beat):
            raise ValueError("page: snapshot_coverage")
        return self

    def panel(self, panel_id: UUID) -> PanelDirectionV1:
        for panel in self.panels:
            if panel.id == panel_id:
                return panel
        raise KeyError("panel")


def _validate_segments(
    version: int,
    segments: tuple[DirectionSegmentV1, ...],
    beats: tuple[DirectionBeatV1, ...],
    continuity: tuple[DirectionBeatSnapshotV1, ...],
) -> None:
    """A v2 seed/page carries one segment per ordered continuity capture."""

    if version < 2:
        if segments:
            raise ValueError("segments: unsupported_for_version")
        return
    if not segments:
        raise ValueError("segments: missing")
    if [segment.alias for segment in segments] != list(range(1, len(segments) + 1)):
        raise ValueError("segments: alias")
    expected = [(capture.beat_id, capture.scene_id, capture.event_id) for capture in continuity]
    found = [(segment.beat_id, segment.scene_id, segment.capture_event_id) for segment in segments]
    if found != expected:
        raise ValueError("segments: capture_order")
    beat_ids = {beat.beat_id for beat in beats}
    for segment in segments:
        if segment.beat_id not in beat_ids:
            raise ValueError("segments: unknown_beat")


def _validate_page_segments(
    segments: tuple[DirectionSegmentV1, ...],
    panels: tuple[PanelDirectionV1, ...],
) -> None:
    by_alias = {segment.alias: segment for segment in segments}
    for panel in panels:
        if panel.segment is None:
            raise ValueError("page: segment")
        selected = by_alias.get(panel.segment)
        if selected is None:
            raise ValueError("page: segment")
        if selected.beat_id not in panel.beat_ids:
            raise ValueError("page: segment_beat")
        keys = set(selected.subject_keys)
        for entry in panel.blocking:
            if entry.subject_key not in keys:
                raise ValueError("page: segment_subject")
        for look in panel.eyelines:
            if look.subject_key not in keys:
                raise ValueError("page: segment_subject")
            if look.target_subject_key is not None and look.target_subject_key not in keys:
                raise ValueError("page: segment_subject")


def _validate_supplemental_panels(
    panels: tuple[PanelDirectionV1, ...],
    primary: list[PanelDirectionV1],
    by_beat: dict[str, DirectionBeatV1],
) -> None:
    """Silent/reaction panels may echo one adjacent primary beat only."""

    primary_ids = {panel.id for panel in primary}
    positions: list[int] = []
    for index, panel in enumerate(panels):
        if panel.id in primary_ids:
            positions.extend(_beat_positions(panel, by_beat))
            continue
        if len(panel.beat_ids) != 1:
            raise ValueError("page: supplemental_beat_count")
        alias_beat = panel.beat_ids[0]
        previous_primary = next(
            (item for item in reversed(panels[:index]) if item.id in primary_ids), None
        )
        next_primary = next((item for item in panels[index + 1 :] if item.id in primary_ids), None)
        allowed = {
            candidate
            for candidate in (
                None if next_primary is None else next_primary.beat_ids[0],
                None if previous_primary is None else previous_primary.beat_ids[-1],
            )
            if candidate is not None
        }
        if alias_beat not in allowed:
            raise ValueError("page: supplemental_echo")
        positions.extend(_beat_positions(panel, by_beat))
    if positions != sorted(positions):
        raise ValueError("page: supplemental_order")


def _beat_positions(panel: PanelDirectionV1, by_beat: dict[str, DirectionBeatV1]) -> list[int]:
    return [by_beat[beat_id].alias for beat_id in panel.beat_ids]


def _validate_reveal(page: PageDirectionV1) -> None:
    revealing = [panel for panel in page.panels if panel.reveal == "reveal"]
    if page.reveal_event_ids:
        if len(revealing) != 1:
            raise ValueError("page: reveal_count")
        first = page.panels[0]
        if first.reveal != "reveal" or first.role != "story":
            raise ValueError("page: reveal_placement")
    elif revealing:
        raise ValueError("page: unexpected_reveal")


def _validate_text_scope(
    page: PageDirectionV1,
    by_beat: dict[str, DirectionBeatV1],
) -> None:
    for panel in page.panels:
        events = {
            event_id
            for beat_id in panel.beat_ids
            if beat_id in by_beat
            for event_id in by_beat[beat_id].event_ids
        }
        for allocation in panel.text_allocations:
            if allocation.event_id not in events:
                raise ValueError("page: text_outside_panel")


class PageRefV1(FrozenDomainModel):
    """One ordered manifest reference to an independently stored page."""

    model_config = _FROZEN

    page_number: PositiveInt
    page_sha256: Sha256
    seed_sha256: Sha256


class PanelDirectionManifestV1(FrozenDomainModel):
    """Immutable chapter manifest; its digest is the direction ID."""

    model_config = _FROZEN

    schema_version: Literal[1] = 1
    project_id: UUID
    chapter_id: UUID
    base_revision_id: UUID
    visual_revision_id: UUID
    story_plan_id: Sha256
    continuity_id: Sha256
    pages: tuple[PageRefV1, ...] = Field(min_length=1, max_length=100)
    parent_direction_id: Sha256 | None = None
    redirected_page_number: PositiveInt | None = None

    @field_validator("schema_version", mode="before")
    @classmethod
    def _version_is_exact_integer(cls, value: object) -> object:
        if type(value) is not int or value != PANEL_DIRECTION_SCHEMA_VERSION:
            raise ValueError("schema_version: unsupported")
        return value

    @model_validator(mode="after")
    def _manifest_is_consistent(self) -> PanelDirectionManifestV1:
        if [page.page_number for page in self.pages] != list(range(1, len(self.pages) + 1)):
            raise ValueError("manifest: page_order")
        if (self.parent_direction_id is None) != (self.redirected_page_number is None):
            raise ValueError("manifest: redirect_pairing")
        if self.redirected_page_number is not None and self.redirected_page_number > len(
            self.pages
        ):
            raise ValueError("manifest: redirected_page")
        return self


def design_pin_digest(
    *,
    kind: DesignSlotKind,
    subject_id: UUID | None,
    entry: VersionRef,
    approval: VersionRef,
    variant: VersionRef,
    assets: tuple[DirectionAssetPinV1, ...],
    records: tuple[DirectionDesignRecordV1, ...] = (),
    avoid: tuple[NonBlankText, ...] = (),
) -> str:
    payload = {
        "kind": kind,
        "subject_id": None if subject_id is None else str(subject_id),
        "entry": entry.model_dump(mode="json"),
        "approval": approval.model_dump(mode="json"),
        "variant": variant.model_dump(mode="json"),
        "assets": [asset.model_dump(mode="json") for asset in assets],
        "records": [record.model_dump(mode="json") for record in records],
        "avoid": list(avoid),
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def panel_slot_id(
    chapter_id: UUID,
    story_plan_id: str,
    page_number: int,
    rtl_ordinal: int,
) -> UUID:
    """Return the stable identity of one normalized RTL narrative slot."""

    if page_number < 1 or rtl_ordinal < 1:
        raise ValueError("panel slot is invalid")
    return uuid5(
        chapter_id,
        f"nemu:panel-direction:v1:{story_plan_id}:{page_number}:{rtl_ordinal}",
    )


def design_text_digest(text: DirectionDesignTextV1) -> str:
    """Stable identity of one textual design fallback record."""

    payload = {
        "kind": text.kind,
        "subject_id": None if text.subject_id is None else str(text.subject_id),
        "origin": text.origin,
        "text": text.text,
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _encode_document(payload: dict[str, object]) -> bytes:
    try:
        text = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError):
        raise ValueError("document could not be encoded") from None
    return (text + "\n").encode("utf-8")


def _page_payload(page: PageDirectionV1) -> dict[str, object]:
    payload = page.model_dump(mode="json")
    if payload.get("schema_version") == 1:
        # Canonical v1 bytes predate explicit segments; keep them byte-identical.
        payload.pop("segments", None)
        for panel in payload["panels"]:
            panel.pop("segment", None)
    return payload


def _seed_payload(seed: DirectionPageSeedV1) -> dict[str, object]:
    payload = seed.model_dump(mode="json")
    if payload.get("schema_version") == 1:
        payload.pop("segments", None)
    return payload


def encode_page_direction(page: PageDirectionV1) -> bytes:
    validated = validated_for_write(page)
    if not isinstance(validated, PageDirectionV1):
        raise ValueError("page direction validation produced another type")
    payload = _encode_document(_page_payload(validated))
    if len(payload) > MAX_PAGE_DIRECTION_BYTES:
        raise ValueError("page direction is too large")
    return payload


def decode_page_direction(data: bytes) -> PageDirectionV1:
    if len(data) > MAX_PAGE_DIRECTION_BYTES:
        raise ValueError("page direction is too large")
    payload = decode_json_object(data)
    version = payload.get("schema_version")
    if type(version) is not int or version not in _SUPPORTED_PAGE_VERSIONS:
        raise ValueError("schema_version: unsupported")
    try:
        return PageDirectionV1.model_validate(payload)
    except Exception:
        raise ValueError("page direction is invalid") from None


def page_direction_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode_direction_seed(seed: DirectionPageSeedV1) -> bytes:
    validated = validated_for_write(seed)
    if not isinstance(validated, DirectionPageSeedV1):
        raise ValueError("direction seed validation produced another type")
    payload = _encode_document(_seed_payload(validated))
    if len(payload) > MAX_SEED_BYTES:
        raise ValueError("direction seed is too large")
    return payload


def decode_direction_seed(data: bytes) -> DirectionPageSeedV1:
    if len(data) > MAX_SEED_BYTES:
        raise ValueError("direction seed is too large")
    payload = decode_json_object(data)
    version = payload.get("schema_version")
    if type(version) is not int or version not in _SUPPORTED_SEED_VERSIONS:
        raise ValueError("schema_version: unsupported")
    try:
        return DirectionPageSeedV1.model_validate(payload)
    except Exception:
        raise ValueError("direction seed is invalid") from None


def direction_seed_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode_panel_direction_manifest(manifest: PanelDirectionManifestV1) -> bytes:
    validated = validated_for_write(manifest)
    if not isinstance(validated, PanelDirectionManifestV1):
        raise ValueError("manifest validation produced another type")
    return encode_json(validated)


def decode_panel_direction_manifest(data: bytes) -> PanelDirectionManifestV1:
    payload = decode_json_object(data)
    version = payload.get("schema_version")
    if type(version) is not int or version != PANEL_DIRECTION_SCHEMA_VERSION:
        raise ValueError("schema_version: unsupported")
    try:
        return PanelDirectionManifestV1.model_validate(payload)
    except Exception:
        raise ValueError("panel direction manifest is invalid") from None


def manifest_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_manifest(
    *,
    project_id: UUID,
    chapter_id: UUID,
    base_revision_id: UUID,
    visual_revision_id: UUID,
    story_plan_id: str,
    continuity_id: str,
    pages: tuple[PageRefV1, ...],
    parent_direction_id: str | None = None,
    redirected_page_number: int | None = None,
) -> tuple[PanelDirectionManifestV1, str, bytes]:
    manifest = PanelDirectionManifestV1(
        project_id=project_id,
        chapter_id=chapter_id,
        base_revision_id=base_revision_id,
        visual_revision_id=visual_revision_id,
        story_plan_id=story_plan_id,
        continuity_id=continuity_id,
        pages=pages,
        parent_direction_id=parent_direction_id,
        redirected_page_number=redirected_page_number,
    )
    payload = encode_panel_direction_manifest(manifest)
    return manifest, manifest_digest(payload), payload


__all__ = [
    "AxisMode",
    "BlockingDepth",
    "BlockingEntryV1",
    "BlockingLane",
    "CameraAngle",
    "CreativeText",
    "DesignSlotKind",
    "DesignText",
    "DesignTextOrigin",
    "DirectionAssetPinV1",
    "DirectionBeatSnapshotV1",
    "DirectionBeatV1",
    "DirectionDesignPinV1",
    "DirectionDesignRecordV1",
    "DirectionDesignTextV1",
    "DirectionExcerptV1",
    "DirectionPageSeedV1",
    "DirectionSegmentV1",
    "DirectionSubjectV1",
    "DirectionTextSourceV1",
    "ExcerptText",
    "EyelineEntryV1",
    "EyelineLook",
    "IncomingTransition",
    "MAX_CREATIVE_CODEPOINTS",
    "MAX_DESIGN_TEXT_CODEPOINTS",
    "MAX_EXCERPT_CODEPOINTS",
    "MAX_PAGE_DIRECTION_BYTES",
    "MAX_PANELS_PER_PAGE",
    "MAX_REGIONS_PER_PANEL",
    "MAX_SEED_BYTES",
    "PANEL_DIRECTION_RECIPE_VERSION",
    "PANEL_DIRECTION_SCHEMA_VERSION",
    "PANEL_DIRECTION_PAGE_SCHEMA_VERSION",
    "PANEL_DIRECTION_SEED_SCHEMA_VERSION",
    "PageDirectionV1",
    "PageRefV1",
    "PanelDirectionManifestV1",
    "PanelDirectionV1",
    "PanelEmphasis",
    "PanelPacing",
    "RegionKind",
    "RegionPreference",
    "RegionV1",
    "RevealMode",
    "Role",
    "ShotScale",
    "SubjectKind",
    "SubjectOrigin",
    "TextAllocationV1",
    "TextKind",
    "TurnOut",
    "build_manifest",
    "decode_direction_seed",
    "decode_page_direction",
    "decode_panel_direction_manifest",
    "design_pin_digest",
    "design_text_digest",
    "direction_seed_digest",
    "direction_text_kind",
    "encode_direction_seed",
    "encode_page_direction",
    "encode_panel_direction_manifest",
    "manifest_digest",
    "page_direction_digest",
    "panel_slot_id",
]
