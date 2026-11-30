"""Versioned stage specifications, prompt rendering, and output normalization."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal, cast
from uuid import UUID

from pydantic import BaseModel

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

StageName = Literal["script_parse", "narrative_plan", "continuity"]

FRAMING_TOKEN_ALLOWANCE = 64
SPEC_VERSION = "1"


class StageValidationError(ValueError):
    """A reply is well-formed JSON but violates the stage contract."""

    def __init__(self, validation_class: str) -> None:
        super().__init__(validation_class)
        self.validation_class = validation_class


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

    def schema(self) -> bytes:
        return canonical_json_bytes(compact_schema(self.draft_model.model_json_schema()))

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
    messages = render_messages(spec, payload)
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
    seen: set[str] = set()
    scenes: list[ParsedScene] = []
    for scene_index, scene in enumerate(parsed.scenes, start=1):
        for span_id in scene.source_span_ids:
            if span_id not in allowed:
                raise StageValidationError("unknown_span_reference")
            seen.add(span_id)
        candidates: list[BeatCandidate] = []
        for candidate_index, candidate in enumerate(scene.beat_candidates, start=1):
            for span_id in candidate.source_span_ids:
                if span_id not in allowed:
                    raise StageValidationError("unknown_span_reference")
                seen.add(span_id)
            candidates.append(
                BeatCandidate(
                    candidate_key=f"s{scene_index:03d}b{candidate_index:03d}",
                    intent=candidate.intent,
                    source_span_ids=candidate.source_span_ids,
                )
            )
        scenes.append(
            ParsedScene(
                scene_key=f"s{scene_index:03d}",
                intent=scene.intent,
                source_span_ids=scene.source_span_ids,
                location_label=scene.location_label,
                character_labels=scene.character_labels,
                beat_candidates=tuple(candidates),
            )
        )
    if allowed and seen != allowed:
        raise StageValidationError("incomplete_span_coverage")
    return ParsedScriptV1(schema_version=1, scenes=tuple(scenes))


def _normalize_narrative_plan(draft: BaseModel, stage_input: StageInput) -> BaseModel:
    plan = cast(NarrativePlanDraftV1, draft)
    candidates = set(stage_input.upstream_keys)
    catalog = set(stage_input.catalog_ids)
    seen: set[str] = set()
    beats: list[PlanBeat] = []
    for index, beat in enumerate(plan.beats, start=1):
        if beat.candidate_key not in candidates or beat.candidate_key in seen:
            raise StageValidationError("unknown_or_duplicate_candidate")
        seen.add(beat.candidate_key)
        for character_id in beat.character_ids:
            if character_id not in catalog:
                raise StageValidationError("unknown_character_reference")
        if beat.location_id is not None and beat.location_id not in catalog:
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
    return NarrativePlanV1(schema_version=1, beats=tuple(beats))


def _normalize_continuity(draft: BaseModel, stage_input: StageInput) -> BaseModel:
    report = cast(ContinuityReportV1, draft)
    known = set(stage_input.upstream_keys)
    for issue in report.issues:
        if issue.beat_key not in known:
            raise StageValidationError("unknown_beat_reference")
    return ContinuityReportV1(schema_version=1, issues=report.issues)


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
]
