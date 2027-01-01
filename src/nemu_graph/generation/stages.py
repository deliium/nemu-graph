"""Versioned stage specifications, prompt rendering, and output normalization."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal, cast
from uuid import UUID

from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from nemu_graph.domain.concepts import ConceptBriefReplyV1
from nemu_graph.errors import GenerationInputError
from nemu_graph.generation.models import ChatMessage
from nemu_graph.generation.stage_outputs import (
    BeatCandidate,
    ContinuityReportV1,
    NarrativePlanDraftV1,
    NarrativePlanV1,
    ParsedScene,
    ParsedScriptDraftV1,
    ParsedScriptV1,
    PlanBeat,
)

StageName = Literal[
    "script_parse",
    "narrative_plan",
    "continuity",
    "segment_unheaded_v1",
    "plan_scene_v1",
    "concept_brief",
    "direction",
]

FRAMING_TOKEN_ALLOWANCE = 64
REPAIR_HINT_ALLOWANCE = 256
SPEC_VERSION = "1"


class StageValidationError(ValueError):
    """A reply is well-formed JSON but violates the stage contract.

    Diagnostics are deliberately structural: schema/model name, a JSON field
    path, a stable category, and the expected type or constraint. Raw input
    values, prompts, headers, and credentials are never copied into findings.
    """

    def __init__(
        self,
        validation_class: str,
        *,
        event_ids: tuple[int, ...] = (),
        schema_name: str | None = None,
        field_path: str | None = None,
        error_category: str | None = None,
        expected: str | None = None,
        panel_index: int | None = None,
        region_ordinal: int | None = None,
        text_alias: int | None = None,
        invariant: str | None = None,
        expected_beat_range: tuple[int, int] | None = None,
        actual_beat_aliases: tuple[int, ...] | None = None,
        segment_alias: int | None = None,
        scene_alias: int | None = None,
        page_number: int | None = None,
        actual: str | None = None,
        subject_alias: int | None = None,
        target_alias: int | None = None,
        expected_relationship: str | None = None,
        actual_relationship: str | None = None,
    ) -> None:
        super().__init__(validation_class)
        self.validation_class = validation_class
        # Local, unit-scoped event anchors for safe user-facing findings.
        self.event_ids = event_ids
        self.schema_name = schema_name
        self.field_path = field_path
        self.error_category = error_category
        self.expected = expected
        # Structural locators only: no text, prompt text, or raw reply content.
        self.panel_index = panel_index
        self.region_ordinal = region_ordinal
        self.text_alias = text_alias
        # Stable invariant and alias-level evidence. These are one-based
        # page-local references, never source text or provider payloads.
        self.invariant = invariant
        self.expected_beat_range = expected_beat_range
        self.actual_beat_aliases = actual_beat_aliases
        self.segment_alias = segment_alias
        self.scene_alias = scene_alias
        self.page_number = page_number
        # ``actual`` is restricted to domain enum spellings or stable codes,
        # never free text from a provider reply. Relationship strings are
        # likewise assembled only from aliases and domain enum spellings.
        self.actual = actual
        self.subject_alias = subject_alias
        self.target_alias = target_alias
        self.expected_relationship = expected_relationship
        self.actual_relationship = actual_relationship


def stage_validation_error_from_pydantic(
    error: PydanticValidationError,
    *,
    schema_name: str,
) -> StageValidationError:
    """Map a Pydantic validation failure onto safe, bounded diagnostics.

    Only the location, the stable Pydantic error code, and whitelisted
    constraint metadata are retained. ``include_input=False`` guarantees that
    the rejected value itself cannot leak into logs or persisted findings.
    """

    details = error.errors(include_url=False, include_context=True, include_input=False)
    first = details[0] if details else None
    error_type = str(first.get("type", "invalid")) if first is not None else "invalid"
    location = first.get("loc", ()) if first is not None else ()
    raw_context = first.get("ctx", {}) if first is not None else {}
    expected = _expected_constraint(
        error_type,
        raw_context if isinstance(raw_context, dict) else {},
    )
    return StageValidationError(
        "schema_mismatch",
        schema_name=schema_name,
        field_path=_safe_field_path(location),
        error_category=_safe_error_category(error_type),
        expected=expected,
    )


def _safe_field_path(location: object) -> str:
    if not isinstance(location, (list, tuple)) or not location:
        return "<root>"
    return ".".join(str(part) for part in location)


def _safe_error_category(error_type: str) -> str:
    if error_type == "missing":
        return "missing"
    if error_type == "extra_forbidden":
        return "unexpected_field"
    if error_type in {"literal_error", "enum"}:
        return "enum"
    if error_type == "value_error":
        return "invariant"
    if error_type in {
        "greater_than",
        "greater_than_equal",
        "less_than",
        "less_than_equal",
        "multiple_of",
        "too_long",
        "too_short",
        "string_too_long",
        "string_too_short",
        "string_pattern_mismatch",
    }:
        return "constraint"
    if error_type.endswith("_type") or "parsing" in error_type or error_type == "none_required":
        return "type"
    return "invalid"


def _expected_constraint(error_type: str, context: Mapping[str, object]) -> str:
    if error_type == "missing":
        return "required field"
    if error_type == "extra_forbidden":
        return "no additional properties"
    if error_type in {"literal_error", "enum"}:
        expected = context.get("expected")
        if isinstance(expected, str) and expected:
            return expected
        return "one of the allowed values"
    if error_type in {"greater_than_equal", "greater_than"}:
        boundary = context.get("ge", context.get("gt"))
        return f">= {boundary}" if error_type == "greater_than_equal" else f"> {boundary}"
    if error_type in {"less_than_equal", "less_than"}:
        boundary = context.get("le", context.get("lt"))
        return f"<= {boundary}" if error_type == "less_than_equal" else f"< {boundary}"
    if error_type == "too_short":
        limit = context.get("min_length")
        return f"at least {limit} items"
    if error_type == "too_long":
        limit = context.get("max_length")
        return f"at most {limit} items"
    if error_type == "string_too_short":
        limit = context.get("min_length")
        return f"at least {limit} characters"
    if error_type == "string_too_long":
        limit = context.get("max_length")
        return f"at most {limit} characters"
    if error_type == "value_error":
        detail = context.get("error")
        text = str(detail) if detail is not None else ""
        # Domain validators use stable ``scope: reason`` codes. Anything else
        # is treated as opaque so a third-party message cannot become a finding.
        if 0 < len(text) <= 96 and all(
            character.isalnum() or character in ":_ -" for character in text
        ):
            return text
        return "invariant constraint"
    return {
        "int_type": "integer",
        "int_parsing": "integer",
        "int_from_float": "integer",
        "string_type": "string",
        "string_unicode": "string",
        "bool_type": "boolean",
        "bool_parsing": "boolean",
        "tuple_type": "array",
        "list_type": "array",
        "dict_type": "object",
        "model_type": "object",
        "model_attributes_type": "object",
        "none_required": "null",
    }.get(error_type, error_type)


@dataclass(frozen=True, slots=True)
class StageInput:
    """Bounded stage context plus the exact messages rendered from it."""

    payload: Mapping[str, object]
    messages: tuple[ChatMessage, ...]
    digest: str
    estimated_input_tokens: int
    span_ids: tuple[str, ...] = ()
    catalog_ids: tuple[UUID, ...] = ()
    upstream_keys: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StageSpec:
    stage: StageName
    template_version: str
    draft_model: type[BaseModel]
    output_model: type[BaseModel]
    system_prompt: str
    normalize: Callable[[BaseModel, StageInput], BaseModel]
    validate_normalized: Callable[[BaseModel, StageInput], None] | None = None
    schema_compactor: Callable[[object], object] | None = None
    schema_bytes: bytes | None = None

    def schema(self) -> bytes:
        if self.schema_bytes is not None:
            return self.schema_bytes
        source = self.draft_model.model_json_schema()
        compactor = self.schema_compactor or compact_schema
        return canonical_json_bytes(compactor(source))

    def schema_digest(self) -> str:
        return hashlib.sha256(self.schema()).hexdigest()


def canonical_json_bytes(payload: object) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


_SCHEMA_DROP_KEYS = frozenset({"title", "description", "$schema", "examples"})


def compact_schema(value: object) -> object:
    """Strip documentation-only schema keys to keep the prompt compact."""

    if isinstance(value, dict):
        return {
            key: compact_schema(item) for key, item in value.items() if key not in _SCHEMA_DROP_KEYS
        }
    if isinstance(value, list):
        return [compact_schema(item) for item in value]
    return value


def render_messages(spec: StageSpec, payload: Mapping[str, object]) -> tuple[ChatMessage, ...]:
    context = canonical_json_bytes(payload).decode("utf-8")
    schema = spec.schema().decode("utf-8")
    user = (
        f"Stage: {spec.stage}.\n"
        "<stage_input>\n"
        f"{context}\n"
        "</stage_input>\n"
        "Return exactly one JSON object that conforms to this JSON Schema:\n"
        "<output_schema>\n"
        f"{schema}\n"
        "</output_schema>"
    )
    return (
        ChatMessage(role="system", content=spec.system_prompt),
        ChatMessage(role="user", content=user),
    )


def estimate_input_tokens(messages: tuple[ChatMessage, ...]) -> int:
    payload = [{"role": message.role, "content": message.content} for message in messages]
    return len(canonical_json_bytes(payload)) + FRAMING_TOKEN_ALLOWANCE


def build_stage_input(
    spec: StageSpec,
    payload: Mapping[str, object],
    *,
    input_ceiling: int,
    span_ids: tuple[str, ...] = (),
    catalog_ids: tuple[UUID, ...] = (),
    upstream_keys: tuple[str, ...] = (),
) -> StageInput:
    try:
        messages = render_messages(spec, payload)
    except ValueError:
        raise GenerationInputError("stage input exceeds the configured token budget") from None
    estimate = estimate_input_tokens(messages)
    if estimate > input_ceiling:
        raise GenerationInputError("stage input exceeds the configured token budget")
    return StageInput(
        payload=payload,
        messages=messages,
        digest=hashlib.sha256(canonical_json_bytes(payload)).hexdigest(),
        estimated_input_tokens=estimate,
        span_ids=span_ids,
        catalog_ids=catalog_ids,
        upstream_keys=upstream_keys,
    )


def _normalize_script_parse(draft: BaseModel, stage_input: StageInput) -> BaseModel:
    parsed = cast(ParsedScriptDraftV1, draft)
    allowed = set(stage_input.span_ids)
    span_order = {span_id: index for index, span_id in enumerate(stage_input.span_ids)}
    seen: set[str] = set()
    scenes: list[ParsedScene] = []
    previous_scene = -1
    for scene_index, scene in enumerate(parsed.scenes, start=1):
        scene_positions = _span_positions(scene.source_span_ids, span_order, seen)
        candidates: list[BeatCandidate] = []
        previous_candidate = -1
        for candidate_index, candidate in enumerate(scene.beat_candidates, start=1):
            positions = _span_positions(candidate.source_span_ids, span_order, seen)
            if positions:
                if positions[0] < previous_candidate:
                    raise StageValidationError("unordered_span_reference")
                previous_candidate = positions[0]
                scene_positions.extend(positions)
            candidates.append(
                BeatCandidate(
                    candidate_key=f"s{scene_index:03d}b{candidate_index:03d}",
                    intent=candidate.intent,
                    source_span_ids=candidate.source_span_ids,
                )
            )
        if scene_positions:
            first_position = min(scene_positions)
            if first_position < previous_scene:
                raise StageValidationError("unordered_span_reference")
            previous_scene = first_position
        scenes.append(
            ParsedScene(
                scene_key=f"s{scene_index:03d}",
                intent=scene.intent,
                source_span_ids=scene.source_span_ids,
                location_label=scene.location_label,
                location_id=_resolve_label(stage_input, "locations", scene.location_label),
                character_labels=scene.character_labels,
                character_ids=_resolve_labels(stage_input, "characters", scene.character_labels),
                beat_candidates=tuple(candidates),
            )
        )
    if allowed and seen != allowed:
        raise StageValidationError("incomplete_span_coverage")
    return ParsedScriptV1(schema_version=1, scenes=tuple(scenes))


def _span_positions(
    references: tuple[str, ...], span_order: Mapping[str, int], seen: set[str]
) -> list[int]:
    try:
        positions = [span_order[reference] for reference in references]
    except KeyError:
        raise StageValidationError("unknown_span_reference") from None
    if positions != sorted(set(positions)):
        raise StageValidationError("unordered_span_reference")
    seen.update(references)
    return positions


def _catalog_group(stage_input: StageInput, group: str) -> set[str]:
    records = stage_input.payload.get(group)
    if not isinstance(records, list):
        return set()
    return {str(record["id"]) for record in records if isinstance(record, dict) and "id" in record}


def _catalog_names(stage_input: StageInput, group: str) -> Mapping[str, UUID | None]:
    """Map an exact catalog name to its ID, or to ``None`` when ambiguous."""

    records = stage_input.payload.get(group)
    if not isinstance(records, list):
        return {}
    names: dict[str, UUID | None] = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        name = record.get("name")
        identifier = record.get("id")
        if not isinstance(name, str) or not isinstance(identifier, str):
            continue
        try:
            parsed = UUID(identifier)
        except ValueError:
            continue
        names[name] = None if name in names and names[name] != parsed else parsed
    return names


def _resolve_label(stage_input: StageInput, group: str, label: str | None) -> UUID | None:
    if label is None:
        return None
    return _catalog_names(stage_input, group).get(label)


def _resolve_labels(
    stage_input: StageInput,
    group: str,
    labels: tuple[str, ...],
) -> tuple[UUID, ...]:
    names = _catalog_names(stage_input, group)
    resolved: list[UUID] = []
    for label in labels:
        value = names.get(label)
        if value is not None and value not in resolved:
            resolved.append(value)
    return tuple(resolved)


def _normalize_narrative_plan(draft: BaseModel, stage_input: StageInput) -> BaseModel:
    plan = cast(NarrativePlanDraftV1, draft)
    candidates = set(stage_input.upstream_keys)
    catalog = set(stage_input.catalog_ids)
    characters = _catalog_group(stage_input, "characters")
    locations = _catalog_group(stage_input, "locations")
    seen: set[str] = set()
    beats: list[PlanBeat] = []
    for index, beat in enumerate(plan.beats, start=1):
        if beat.candidate_key not in candidates or beat.candidate_key in seen:
            raise StageValidationError("unknown_or_duplicate_candidate")
        seen.add(beat.candidate_key)
        if len(set(beat.character_ids)) != len(beat.character_ids) or any(
            str(character_id) not in characters for character_id in beat.character_ids
        ):
            raise StageValidationError("unknown_character_reference")
        if beat.location_id is not None and str(beat.location_id) not in locations:
            raise StageValidationError("unknown_location_reference")
        for fact in (*beat.state_before, *beat.state_after):
            if fact.subject_id is not None and fact.subject_id not in catalog:
                raise StageValidationError("unknown_state_subject")
        beats.append(
            PlanBeat(
                beat_key=f"p{index:03d}",
                candidate_key=beat.candidate_key,
                objective=beat.objective,
                character_ids=beat.character_ids,
                location_id=beat.location_id,
                state_before=beat.state_before,
                state_after=beat.state_after,
            )
        )
    if candidates and seen != candidates:
        raise StageValidationError("incomplete_candidate_coverage")
    if tuple(beat.candidate_key for beat in beats) != stage_input.upstream_keys:
        raise StageValidationError("unordered_candidate_reference")
    return NarrativePlanV1(schema_version=1, beats=tuple(beats))


def _normalize_continuity(draft: BaseModel, stage_input: StageInput) -> BaseModel:
    report = cast(ContinuityReportV1, draft)
    order = {key: index for index, key in enumerate(stage_input.upstream_keys)}
    last = -1
    seen: set[tuple[str, str, str, str]] = set()
    for issue in report.issues:
        position = order.get(issue.beat_key)
        if position is None:
            raise StageValidationError("unknown_beat_reference")
        identity = (issue.beat_key, issue.severity, issue.kind, issue.suggestion)
        if position < last or identity in seen:
            raise StageValidationError("unordered_or_duplicate_issue")
        seen.add(identity)
        last = position
    return ContinuityReportV1(schema_version=1, issues=report.issues)


def _normalize_concept_brief(draft: BaseModel, stage_input: StageInput) -> BaseModel:
    reply = cast(ConceptBriefReplyV1, draft)
    payload = stage_input.payload
    allowed_sources = set(cast(list[str], payload["allowed_source_ids"]))
    suggestions = [
        *reply.uncertainties,
        *reply.proposals,
        *(item for alternative in reply.alternatives for item in alternative.uncertainties),
    ]
    for suggestion in suggestions:
        used = set(suggestion.source_ids)
        if not used <= allowed_sources or len(used) != len(suggestion.source_ids):
            raise StageValidationError("concept_evidence_mismatch")
    if any(
        (alternative.style_guide is not None) != (payload["track"] == "style")
        for alternative in reply.alternatives
    ):
        raise StageValidationError("concept_style_mismatch")
    if payload["media"] == "artist":
        alternatives = cast(list[dict[str, str]], payload["alternative_keys"])
        expected = {item["key"] for item in alternatives}
        keys = tuple(
            str(alternative.key)
            for alternative in reply.alternatives
            if alternative.key is not None and alternative.label is None
        )
        if (
            len(keys) != len(reply.alternatives)
            or len(keys) != len(expected)
            or set(keys) != expected
        ):
            raise StageValidationError("concept_alternative_mismatch")
        return reply.model_copy(
            update={
                "alternatives": tuple(sorted(reply.alternatives, key=lambda item: str(item.key)))
            }
        )
    if any(
        alternative.key is not None or alternative.label is None
        for alternative in reply.alternatives
    ):
        raise StageValidationError("concept_alternative_mismatch")
    return reply


def _validate_normalized_concept_brief(output: BaseModel, stage_input: StageInput) -> None:
    if _normalize_concept_brief(output, stage_input) != output:
        raise StageValidationError("concept_alternative_order")


CONCEPT_BRIEF_SPEC = StageSpec(
    stage="concept_brief",
    template_version="concept-brief-v1",
    draft_model=ConceptBriefReplyV1,
    output_model=ConceptBriefReplyV1,
    system_prompt=(
        "Write concise visual concept guidance for a manga artist. Preserve supplied constraints; "
        "keep uncertainty and proposals separate from facts. Use only supplied source IDs. "
        "For artist media return one advisory pitch per supplied key with no label. "
        "For fixture media return one to three alternatives with labels and no keys. "
        "Include typed style rules only for the style track. Return only the JSON object."
    ),
    normalize=_normalize_concept_brief,
    validate_normalized=_validate_normalized_concept_brief,
)


_SCRIPT_PARSE_PROMPT = (
    "You convert one bounded manga chapter source into compact scene and beat "
    "candidates. Return exactly one JSON object. Use only span_id values that "
    "appear in the supplied context. Never invent catalog identifiers. Keep every "
    "intent short and ordered."
)

_NARRATIVE_PLAN_PROMPT = (
    "You turn ordered parsed beat candidates into a concise narrative plan. "
    "Return exactly one JSON object. Use only candidate_key, character_ids, and "
    "location_id values supplied in the context. Omit unknown state; never infer "
    "a fact from its absence."
)

_CONTINUITY_PROMPT = (
    "You review an ordered narrative plan for continuity problems. Return exactly "
    "one JSON object with an issues array. Use only beat keys and catalog "
    "identifiers supplied in the context. An empty issues array is valid; "
    "findings are advisory."
)


SCRIPT_PARSE_SPEC = StageSpec(
    stage="script_parse",
    template_version="v1",
    draft_model=ParsedScriptDraftV1,
    output_model=ParsedScriptV1,
    system_prompt=_SCRIPT_PARSE_PROMPT,
    normalize=_normalize_script_parse,
)

NARRATIVE_PLAN_SPEC = StageSpec(
    stage="narrative_plan",
    template_version="v1",
    draft_model=NarrativePlanDraftV1,
    output_model=NarrativePlanV1,
    system_prompt=_NARRATIVE_PLAN_PROMPT,
    normalize=_normalize_narrative_plan,
)

CONTINUITY_SPEC = StageSpec(
    stage="continuity",
    template_version="v1",
    draft_model=ContinuityReportV1,
    output_model=ContinuityReportV1,
    system_prompt=_CONTINUITY_PROMPT,
    normalize=_normalize_continuity,
)

STAGE_SPECS: Mapping[StageName, StageSpec] = {
    "script_parse": SCRIPT_PARSE_SPEC,
    "narrative_plan": NARRATIVE_PLAN_SPEC,
    "continuity": CONTINUITY_SPEC,
}


def spec_for(stage: str) -> StageSpec:
    try:
        return STAGE_SPECS[cast(StageName, stage)]
    except KeyError:
        raise GenerationInputError("stage is not a structured generation stage") from None


__all__ = [
    "CONTINUITY_SPEC",
    "FRAMING_TOKEN_ALLOWANCE",
    "NARRATIVE_PLAN_SPEC",
    "REPAIR_HINT_ALLOWANCE",
    "SCRIPT_PARSE_SPEC",
    "SPEC_VERSION",
    "STAGE_SPECS",
    "StageInput",
    "StageName",
    "StageSpec",
    "StageValidationError",
    "build_stage_input",
    "canonical_json_bytes",
    "estimate_input_tokens",
    "render_messages",
    "spec_for",
    "stage_validation_error_from_pydantic",
]
