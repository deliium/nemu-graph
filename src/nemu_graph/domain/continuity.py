"""Versioned, source-anchored visual-continuity evidence and artifacts (IO-free).

The continuity engine never interprets prose. Author-supplied evidence names an
exact StoryPlan event, declares the state slot it observes or transitions, and
optionally pins approved catalog versions. Canonical snapshots are derived from
that evidence and never from a model's opinion.
"""

from __future__ import annotations

import hashlib
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, ConfigDict, Field, field_validator, model_validator

from nemu_graph.domain.project_codec import (
    decode_json_object,
    encode_json,
    validated_for_write,
)
from nemu_graph.domain.story_plan import SourceSpan
from nemu_graph.domain.values import (
    DomainModel,
    JsonPointer,
    NonNegativeInt,
    PositiveInt,
    Sha256,
    VersionRef,
)
from nemu_graph.errors import ContinuityOutputLimitError

CONTINUITY_INPUT_SCHEMA_VERSION = 1
CONTINUITY_SCHEMA_VERSION = 1
CONTINUITY_RECIPE_VERSION = 1
MAX_CONTINUITY_INPUT_BYTES = 1024 * 1024
MAX_CONTINUITY_DECLARATIONS = 512
MAX_CONTINUITY_FACTS = 10_000
MAX_CONTINUITY_BINDINGS = 2_000
MAX_CONTINUITY_LABEL_CODEPOINTS = 120
MAX_CONTINUITY_TRAITS = 32
MAX_CONTINUITY_FINDINGS = 256
MAX_CONTINUITY_ARTIFACT_BYTES = 8 * 1024 * 1024
MAX_CONTINUITY_PINS = 8

SlotKind = Literal[
    "costume",
    "presence",
    "scene_location",
    "relative_position",
    "facing",
    "prop_custody",
    "environment",
]
Relation = Literal["left_of", "right_of", "in_front_of", "behind", "near"]
FacingValue = Literal["left", "right", "toward", "away"]
PresenceValue = Literal["present", "absent"]
CustodyAvailability = Literal["held", "at_location", "unavailable"]
EvidenceProvenance = Literal["authored", "source", "decision"]
TransitionProvenance = Literal["source", "decision"]

FINDING_CODES = frozenset(
    {
        "unexplained_costume_change",
        "prop_custody_conflict",
        "unexplained_environment_change",
        "unexplained_location_change",
        "unexplained_presence_change",
        "spatial_conflict",
        "transition_precondition",
        "location_context_required",
        "panel_binding_missing",
        "unknown_subject",
    }
)

REMEDIATIONS: dict[str, str] = {
    "unexplained_costume_change": "add_anchored_costume_change_or_correct_observation",
    "prop_custody_conflict": "add_anchored_prop_transfer_or_correct_observation",
    "unexplained_environment_change": "add_anchored_environment_change_or_correct_observation",
    "unexplained_location_change": "add_anchored_location_change_or_correct_observation",
    "unexplained_presence_change": "add_anchored_presence_change_or_correct_observation",
    "spatial_conflict": "add_anchored_staging_change_or_correct_observation",
    "transition_precondition": "match_the_confirmed_previous_value_or_remove_the_precondition",
    "location_context_required": "confirm_the_scene_location_before_environment_facts",
    "panel_binding_missing": "bind_the_panel_to_one_story_plan_event",
    "unknown_subject": "declare_the_subject_before_referencing_it",
}

_FROZEN = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)


def _bounded_label(value: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError("label: blank")
    if len(normalized) > MAX_CONTINUITY_LABEL_CODEPOINTS:
        raise ValueError("label: too_long")
    return normalized


BoundedLabel = Annotated[str, AfterValidator(_bounded_label)]


class TraitDeclaration(DomainModel):
    """One immutable appearance trait; changing it is a new author input."""

    model_config = _FROZEN

    key: BoundedLabel
    value: BoundedLabel


class CharacterDeclaration(DomainModel):
    """One immutable character identity plus its static appearance traits."""

    model_config = _FROZEN

    id: UUID
    name: BoundedLabel
    traits: tuple[TraitDeclaration, ...] = Field(default=(), max_length=MAX_CONTINUITY_TRAITS)
    catalog_ref: VersionRef | None = None

    @model_validator(mode="after")
    def _traits_are_unique(self) -> CharacterDeclaration:
        keys = [trait.key for trait in self.traits]
        if len(set(keys)) != len(keys):
            raise ValueError("traits: duplicate_key")
        return self


class CostumeDeclaration(DomainModel):
    """One named costume variant owned by exactly one declared character."""

    model_config = _FROZEN

    id: UUID
    character_id: UUID
    label: BoundedLabel
    catalog_ref: VersionRef | None = None


class LocationDeclaration(DomainModel):
    """One recurring location identity."""

    model_config = _FROZEN

    id: UUID
    name: BoundedLabel
    catalog_ref: VersionRef | None = None


class PropDeclaration(DomainModel):
    """One prop identity local to the authored evidence."""

    model_config = _FROZEN

    id: UUID
    name: BoundedLabel


class StateSlot(DomainModel):
    """One typed state slot; payload fields are validated per slot kind."""

    model_config = _FROZEN

    kind: SlotKind
    character_id: UUID | None = None
    costume_id: UUID | None = None
    location_id: UUID | None = None
    subject_id: UUID | None = None
    reference_id: UUID | None = None
    relation: Relation | None = None
    facing: FacingValue | None = None
    target_id: UUID | None = None
    prop_id: UUID | None = None
    holder_id: UUID | None = None
    availability: CustodyAvailability | None = None
    env_key: BoundedLabel | None = None
    env_value: BoundedLabel | None = None
    presence: PresenceValue | None = None

    def identity(self) -> tuple[str, ...]:
        """Return the canonical identity used for comparison and ordering."""

        if self.kind == "relative_position":
            assert self.subject_id is not None and self.reference_id is not None
            assert self.relation is not None
            _, subject, reference, relation = normalize_relation(
                self.subject_id, self.reference_id, self.relation
            )
            return ("relative_position", relation_axis(self.relation), subject, reference)
        if self.kind == "costume":
            return ("costume", str(self.character_id))
        if self.kind == "presence":
            return ("presence", str(self.character_id))
        if self.kind == "scene_location":
            return ("scene_location",)
        if self.kind == "facing":
            return ("facing", str(self.character_id))
        if self.kind == "prop_custody":
            return ("prop_custody", str(self.prop_id))
        return ("environment", str(self.location_id), str(self.env_key))

    def sort_key(self) -> tuple[str, ...]:
        return (self.kind, *self.identity()[1:])


class StateTransition(DomainModel):
    """A set or explicit clear of one state slot, with an optional precondition."""

    model_config = _FROZEN

    operation: Literal["set", "clear"]
    slot: StateSlot
    expected_previous: StateSlot | None = None

    @model_validator(mode="after")
    def _transition_is_consistent(self) -> StateTransition:
        if self.operation == "set":
            validate_value_slot(self.slot)
        else:
            validate_target_slot(self.slot)
        if self.expected_previous is not None:
            validate_value_slot(self.expected_previous)
            if self.expected_previous.kind != self.slot.kind:
                raise ValueError("transition: precondition_kind")
        return self


class ObservationFact(DomainModel):
    """An authored observation of a declared subject at one exact event."""

    model_config = _FROZEN

    kind: Literal["observation"]
    event_id: PositiveInt
    event_sha256: Sha256
    ordinal: PositiveInt
    slot: StateSlot

    @model_validator(mode="after")
    def _slot_is_a_value(self) -> ObservationFact:
        validate_value_slot(self.slot)
        return self


class TransitionFact(DomainModel):
    """An explicit event-driven change backed by source or a recorded decision."""

    model_config = _FROZEN

    kind: Literal["transition"]
    event_id: PositiveInt
    event_sha256: Sha256
    ordinal: PositiveInt
    provenance: TransitionProvenance
    decision_id: UUID | None = None
    transition: StateTransition

    @model_validator(mode="after")
    def _decision_matches_provenance(self) -> TransitionFact:
        if self.provenance == "decision":
            if self.decision_id is None:
                raise ValueError("transition: decision_id_required")
        elif self.decision_id is not None:
            raise ValueError("transition: decision_id_forbidden")
        return self


FactRecord = Annotated[
    ObservationFact | TransitionFact,
    Field(discriminator="kind"),
]


class PanelBinding(DomainModel):
    """One explicit chapter panel mapped onto one exact StoryPlan event."""

    model_config = _FROZEN

    panel_id: UUID
    event_id: PositiveInt


class ContinuityInputV1(DomainModel):
    """The authored continuity evidence document stored under ``scripts/``."""

    model_config = _FROZEN

    schema_version: Literal[1] = 1
    story_plan_id: Sha256
    characters: tuple[CharacterDeclaration, ...] = ()
    costumes: tuple[CostumeDeclaration, ...] = ()
    locations: tuple[LocationDeclaration, ...] = ()
    props: tuple[PropDeclaration, ...] = ()
    facts: tuple[FactRecord, ...] = Field(default=(), max_length=MAX_CONTINUITY_FACTS)
    panel_bindings: tuple[PanelBinding, ...] = Field(default=(), max_length=MAX_CONTINUITY_BINDINGS)

    @field_validator("schema_version", mode="before")
    @classmethod
    def _version_is_exact_integer(cls, value: object) -> object:
        if type(value) is not int or value != CONTINUITY_INPUT_SCHEMA_VERSION:
            raise ValueError("schema_version: unsupported")
        return value

    @model_validator(mode="after")
    def _document_is_consistent(self) -> ContinuityInputV1:
        declarations = (
            len(self.characters) + len(self.costumes) + len(self.locations) + len(self.props)
        )
        if declarations > MAX_CONTINUITY_DECLARATIONS:
            raise ValueError("declarations: limit")
        identifiers: list[UUID] = [
            record.id
            for group in (self.characters, self.costumes, self.locations, self.props)
            for record in group
        ]
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("declarations: duplicate_id")
        character_ids = {record.id for record in self.characters}
        for costume in self.costumes:
            if costume.character_id not in character_ids:
                raise ValueError("costume: unknown_character")
        ordinals: set[tuple[int, int]] = set()
        for fact in self.facts:
            key = (fact.event_id, fact.ordinal)
            if key in ordinals:
                raise ValueError("facts: duplicate_ordinal")
            ordinals.add(key)
        panel_ids = [binding.panel_id for binding in self.panel_bindings]
        if len(set(panel_ids)) != len(panel_ids):
            raise ValueError("panel_bindings: duplicate_panel")
        return self


class SourceEvidenceV1(DomainModel):
    """The trusted StoryPlan span an authored fact is anchored to."""

    model_config = _FROZEN

    event_id: PositiveInt
    ordinal: PositiveInt
    event_sha256: Sha256
    span: SourceSpan
    input_sha256: Sha256
    pointer: JsonPointer
    decision_id: UUID | None = None


class ContinuitySlotValueV1(DomainModel):
    """One confirmed slot value plus the evidence that established it."""

    model_config = _FROZEN

    slot: StateSlot
    provenance: EvidenceProvenance
    evidence: SourceEvidenceV1


class ScopeSubjectV1(DomainModel):
    """One subject explicitly named inside a snapshot's evidence scope."""

    model_config = _FROZEN

    kind: Literal["character", "prop"]
    id: UUID
    name: BoundedLabel
    catalog_ref: VersionRef | None = None
    traits: tuple[TraitDeclaration, ...] = ()
    costume_id: UUID | None = None
    costume_label: BoundedLabel | None = None
    costume_catalog_ref: VersionRef | None = None


class InferredCandidateV1(DomainModel):
    """A non-canonical hint derived from a matching visual requirement."""

    model_config = _FROZEN

    kind: Literal["character", "location"]
    label: BoundedLabel
    subject_id: UUID
    catalog_ref: VersionRef
    event_ids: tuple[PositiveInt, ...] = Field(min_length=1)


class ContinuityAssetRefV1(DomainModel):
    """One exact approved concept asset resolved by pinned version."""

    model_config = _FROZEN

    asset: VersionRef
    blob_id: UUID
    blob_sha256: Sha256


class ContinuityAssetPinV1(DomainModel):
    """One exact approved visual-bible design for a snapshot subject."""

    model_config = _FROZEN

    kind: Literal["character", "location"]
    subject_id: UUID
    entry: VersionRef
    approval: VersionRef
    assets: tuple[ContinuityAssetRefV1, ...] = Field(default=(), max_length=64)


class ContinuityStateV1(DomainModel):
    """Confirmed, missing, and disputed slots for one capture point."""

    model_config = _FROZEN

    confirmed: tuple[ContinuitySlotValueV1, ...] = ()
    missing: tuple[StateSlot, ...] = ()
    disputed: tuple[StateSlot, ...] = ()


class ContinuitySnapshotV1(DomainModel):
    """The continuity state at one scene entry, exit, or bound panel."""

    model_config = _FROZEN

    scene_id: BoundedLabel
    phase: Literal["entry", "exit", "panel"]
    event_id: PositiveInt
    panel_id: UUID | None = None
    state: ContinuityStateV1
    scope_subjects: tuple[ScopeSubjectV1, ...] = ()
    location_id: UUID | None = None
    location_name: BoundedLabel | None = None
    location_catalog_ref: VersionRef | None = None
    candidates: tuple[InferredCandidateV1, ...] = ()
    asset_pins: tuple[ContinuityAssetPinV1, ...] = ()

    @model_validator(mode="after")
    def _panel_identity_is_consistent(self) -> ContinuitySnapshotV1:
        if (self.phase == "panel") != (self.panel_id is not None):
            raise ValueError("snapshot: panel_id")
        return self


class ContinuityFindingV1(DomainModel):
    """One safe, actionable continuity diagnostic."""

    model_config = _FROZEN

    code: str
    severity: Literal["warning", "error"]
    slot: BoundedLabel | None = None
    entity_id: UUID | None = None
    current: SourceEvidenceV1 | None = None
    previous: SourceEvidenceV1 | None = None
    panel_id: UUID | None = None
    remediation: BoundedLabel

    @model_validator(mode="after")
    def _finding_is_consistent(self) -> ContinuityFindingV1:
        if self.code not in FINDING_CODES:
            raise ValueError("finding: unknown_code")
        if self.remediation != REMEDIATIONS[self.code]:
            raise ValueError("finding: remediation")
        if self.code == "panel_binding_missing":
            if self.panel_id is None or self.current is not None or self.previous is not None:
                raise ValueError("finding: binding_shape")
            if self.slot is not None:
                raise ValueError("finding: binding_slot")
            return self
        if self.panel_id is not None:
            raise ValueError("finding: anchored_panel")
        if self.current is None:
            raise ValueError("finding: current_required")
        return self


class ContinuityArtifactV1(DomainModel):
    """The immutable, independently versioned continuity publication."""

    model_config = _FROZEN

    schema_version: Literal[1] = 1
    recipe_version: PositiveInt
    project_id: UUID
    chapter_id: UUID
    base_revision_id: UUID
    story_plan_id: Sha256
    storyboard_sha256: Sha256
    input_sha256: Sha256
    catalog_sha256: Sha256
    snapshots: tuple[ContinuitySnapshotV1, ...] = ()
    findings: tuple[ContinuityFindingV1, ...] = Field(
        default=(), max_length=MAX_CONTINUITY_FINDINGS
    )
    findings_omitted: NonNegativeInt = 0

    @field_validator("schema_version", mode="before")
    @classmethod
    def _version_is_exact_integer(cls, value: object) -> object:
        if type(value) is not int or value != CONTINUITY_SCHEMA_VERSION:
            raise ValueError("schema_version: unsupported")
        return value


def relation_axis(relation: Relation) -> str:
    if relation in ("left_of", "right_of"):
        return "horizontal"
    if relation in ("in_front_of", "behind"):
        return "depth"
    return "proximity"


def _inverse(relation: Relation) -> Relation:
    if relation == "left_of":
        return "right_of"
    if relation == "right_of":
        return "left_of"
    if relation == "in_front_of":
        return "behind"
    if relation == "behind":
        return "in_front_of"
    return "near"


def normalize_relation(
    subject_id: UUID,
    reference_id: UUID,
    relation: Relation,
) -> tuple[str, str, str, Relation]:
    """Order a relation pair by UUID and flip the direction when swapped."""

    if str(subject_id) <= str(reference_id):
        return (relation_axis(relation), str(subject_id), str(reference_id), relation)
    return (
        relation_axis(relation),
        str(reference_id),
        str(subject_id),
        _inverse(relation),
    )


def normalize_position(slot: StateSlot) -> StateSlot:
    """Return a relation slot with its subject pair canonicalized."""

    assert slot.kind == "relative_position"
    assert slot.subject_id is not None and slot.reference_id is not None
    assert slot.relation is not None
    _, subject, reference, relation = normalize_relation(
        slot.subject_id, slot.reference_id, slot.relation
    )
    return slot.model_copy(
        update={
            "subject_id": UUID(subject),
            "reference_id": UUID(reference),
            "relation": relation,
        }
    )


def _require(slot: StateSlot, *names: str) -> None:
    for name in names:
        if getattr(slot, name) is None:
            raise ValueError(f"slot: {name}_required")


def _forbid(slot: StateSlot, *names: str) -> None:
    for name in names:
        if getattr(slot, name) is not None:
            raise ValueError(f"slot: {name}_forbidden")


def validate_value_slot(slot: StateSlot) -> None:
    """Reject slots whose payload does not fully describe their kind."""

    if slot.kind == "costume":
        _require(slot, "character_id", "costume_id")
        _forbid(
            slot,
            "location_id",
            "subject_id",
            "reference_id",
            "relation",
            "facing",
            "target_id",
            "prop_id",
            "holder_id",
            "availability",
            "env_key",
            "env_value",
            "presence",
        )
        return
    if slot.kind == "presence":
        _require(slot, "character_id", "presence")
        return
    if slot.kind == "scene_location":
        _require(slot, "location_id")
        return
    if slot.kind == "relative_position":
        _require(slot, "subject_id", "reference_id", "relation")
        if slot.subject_id == slot.reference_id:
            raise ValueError("slot: self_relation")
        return
    if slot.kind == "facing":
        _require(slot, "character_id", "facing")
        if slot.facing in ("toward", "away"):
            _require(slot, "target_id")
        else:
            _forbid(slot, "target_id")
        return
    if slot.kind == "prop_custody":
        _require(slot, "prop_id", "availability")
        if slot.availability == "held":
            _require(slot, "holder_id")
            _forbid(slot, "location_id")
        elif slot.availability == "at_location":
            _require(slot, "location_id")
            _forbid(slot, "holder_id")
        else:
            _forbid(slot, "holder_id", "location_id")
        return
    _require(slot, "location_id", "env_key", "env_value")


def validate_target_slot(slot: StateSlot) -> None:
    """Reject clear operations that do not identify exactly one slot."""

    if slot.kind == "costume":
        _require(slot, "character_id")
        _forbid(slot, "costume_id")
        return
    if slot.kind == "presence":
        _require(slot, "character_id")
        _forbid(slot, "presence")
        return
    if slot.kind == "scene_location":
        _forbid(slot, "location_id")
        return
    if slot.kind == "relative_position":
        _require(slot, "subject_id", "reference_id", "relation")
        if slot.subject_id == slot.reference_id:
            raise ValueError("slot: self_relation")
        return
    if slot.kind == "facing":
        _require(slot, "character_id")
        _forbid(slot, "facing", "target_id")
        return
    if slot.kind == "prop_custody":
        _require(slot, "prop_id")
        _forbid(slot, "holder_id", "location_id", "availability")
        return
    _require(slot, "location_id", "env_key")
    _forbid(slot, "env_value")


def encode_continuity_input(document: ContinuityInputV1) -> bytes:
    """Serialize validated authored evidence as canonical UTF-8 JSON."""

    validated = validated_for_write(document)
    if not isinstance(validated, ContinuityInputV1):
        raise ValueError("continuity input validation produced another type")
    return encode_json(validated)


def decode_continuity_input(data: bytes) -> ContinuityInputV1:
    """Read strict, canonical evidence bytes and re-validate every invariant."""

    if len(data) > MAX_CONTINUITY_INPUT_BYTES:
        raise ValueError("continuity input is too large")
    payload = decode_json_object(data)
    version = payload.get("schema_version")
    if type(version) is not int or version != CONTINUITY_INPUT_SCHEMA_VERSION:
        raise ValueError("schema_version: unsupported")
    try:
        return ContinuityInputV1.model_validate(payload)
    except Exception:
        raise ValueError("continuity input is invalid") from None


def continuity_input_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode_continuity_artifact(artifact: ContinuityArtifactV1) -> bytes:
    """Serialize a validated continuity artifact as canonical UTF-8 JSON."""

    validated = validated_for_write(artifact)
    if not isinstance(validated, ContinuityArtifactV1):
        raise ValueError("continuity artifact validation produced another type")
    payload = encode_json(validated)
    if len(payload) > MAX_CONTINUITY_ARTIFACT_BYTES:
        raise ContinuityOutputLimitError()
    return payload


def decode_continuity_artifact(data: bytes) -> ContinuityArtifactV1:
    """Read canonical continuity artifact bytes and re-validate every invariant."""

    if len(data) > MAX_CONTINUITY_ARTIFACT_BYTES:
        raise ValueError("continuity artifact is too large")
    payload = decode_json_object(data)
    version = payload.get("schema_version")
    if type(version) is not int or version != CONTINUITY_SCHEMA_VERSION:
        raise ValueError("schema_version: unsupported")
    try:
        return ContinuityArtifactV1.model_validate(payload)
    except Exception:
        raise ValueError("continuity artifact is invalid") from None


def continuity_artifact_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


__all__ = [
    "CONTINUITY_INPUT_SCHEMA_VERSION",
    "CONTINUITY_RECIPE_VERSION",
    "CONTINUITY_SCHEMA_VERSION",
    "CharacterDeclaration",
    "ContinuityArtifactV1",
    "ContinuityAssetPinV1",
    "ContinuityAssetRefV1",
    "ContinuityFindingV1",
    "ContinuityInputV1",
    "ContinuitySnapshotV1",
    "ContinuitySlotValueV1",
    "ContinuityStateV1",
    "CostumeDeclaration",
    "CustodyAvailability",
    "FINDING_CODES",
    "FactRecord",
    "FacingValue",
    "InferredCandidateV1",
    "LocationDeclaration",
    "MAX_CONTINUITY_ARTIFACT_BYTES",
    "MAX_CONTINUITY_BINDINGS",
    "MAX_CONTINUITY_DECLARATIONS",
    "MAX_CONTINUITY_FACTS",
    "MAX_CONTINUITY_FINDINGS",
    "MAX_CONTINUITY_INPUT_BYTES",
    "MAX_CONTINUITY_LABEL_CODEPOINTS",
    "MAX_CONTINUITY_PINS",
    "ObservationFact",
    "PanelBinding",
    "PresenceValue",
    "PropDeclaration",
    "REMEDIATIONS",
    "Relation",
    "ScopeSubjectV1",
    "SourceEvidenceV1",
    "StateSlot",
    "StateTransition",
    "TransitionFact",
    "TransitionProvenance",
    "continuity_artifact_digest",
    "continuity_input_digest",
    "decode_continuity_artifact",
    "decode_continuity_input",
    "encode_continuity_artifact",
    "encode_continuity_input",
    "normalize_position",
    "normalize_relation",
    "relation_axis",
    "validate_target_slot",
    "validate_value_slot",
]
