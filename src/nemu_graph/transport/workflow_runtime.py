"""Dependency assembly for the durable chapter workflow runtime.

This is the only module that combines repository sessions, the official saver,
published revisions, offline stubs, settings, and the structured provider.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import replace
from pathlib import Path
from typing import cast
from uuid import UUID

import httpx
from pydantic import BaseModel

from nemu_graph.domain.continuity import decode_continuity_input
from nemu_graph.domain.execution import CancellationToken, ExecutionControl
from nemu_graph.domain.story_plan import (
    ScriptMarkdownError,
    SourceSpan,
    StoryPlanOptions,
    blocking_finding,
    remediation_for,
)
from nemu_graph.errors import (
    ContinuityNotReadyError,
    GenerationConfigError,
    GenerationInputError,
    InvalidDataError,
    NotFoundError,
    StorageError,
    StoryPlanFailedError,
    StoryPlanNotReadyError,
    StructuredOutputExhaustedError,
    WorkflowConflictError,
)
from nemu_graph.generation.models import StructuredLLMRequest, StructuredLLMResult
from nemu_graph.generation.stage_outputs import NarrativePlanV1, ParsedScriptV1
from nemu_graph.generation.stages import (
    spec_for,
)
from nemu_graph.generation.story_plan_stages import (
    SceneDecisionV1,
    SegmentationDecisionV1,
)
from nemu_graph.integrations.providers import build_llm_provider
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.script_inputs import (
    load_continuity_source,
    load_markdown_source,
    load_script_source,
)
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.services.continuity import (
    bind_continuity_inputs,
    catalog_digest,
    enrich_snapshot_pins,
    evaluate_continuity,
)
from nemu_graph.services.generation_context import (
    build_continuity_input,
    build_narrative_plan_input,
    build_script_parse_input,
)
from nemu_graph.services.generation_gateway import (
    GenerationContext,
    GenerationPolicy,
    StructuredGenerationGateway,
)
from nemu_graph.services.ports import (
    ContinuitySource,
    MarkdownSource,
    ScriptSource,
    StructuredLLMProvider,
)
from nemu_graph.services.script_markdown import ParsedChapter, parse_chapter_markdown
from nemu_graph.services.story_planning import (
    SceneDecisionResult,
    SceneUnit,
    SegmentationUnit,
    assemble_story_plan,
    build_scene_unit,
    build_segmentation_unit,
    segment_parsed_chapter,
    verify_plan_against_projection,
    verify_plan_against_source,
)
from nemu_graph.services.workflow_effects import (
    STORY_PLAN_EFFECT_BINDING_VERSION,
    STORY_PLAN_RECIPE_REVISION,
    STRUCTURED_EFFECT_BINDING_VERSION,
    STRUCTURED_STAGES,
    ContinuityStore,
    GenerationBinding,
    GenerationStore,
    GenerationUnit,
    SourceKind,
    StoryPlanFailure,
    StoryPlanParseRecord,
    StoryPlanStore,
    WorkflowSessionPort,
    canonical_json_bytes,
    compute_story_plan_unit_effect_key,
)
from nemu_graph.services.workflow_runs import (
    ApprovalResume,
    ContinueRun,
    ContinuityResult,
    ContinuityRunInputs,
    Stage,
    StartWorkflow,
    StoryPlanResult,
    WorkflowRunService,
    WorkflowStatus,
    WorkflowUsage,
)
from nemu_graph.settings import Settings, load_settings
from nemu_graph.workflows.checkpoints import make_checkpointer
from nemu_graph.workflows.workflow_nodes import (
    StageContext,
    StubProducer,
    default_stub_producers,
)
from nemu_graph.workflows.workflow_runtime import (
    LangGraphWorkflowRunService,
    WorkflowRuntime,
)

_LOGGER = logging.getLogger("nemu_graph.transport.workflow_runtime")

ProviderFactory = Callable[[], StructuredLLMProvider]


class _EphemeralDeepSeek:
    """Build a caller-owned HTTPX client per attempt and always close it."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def generate_structured(
        self,
        request: StructuredLLMRequest,
        execution: ExecutionControl,
    ) -> StructuredLLMResult:
        client = httpx.Client(trust_env=False, follow_redirects=False)
        try:
            provider = build_llm_provider(self._settings, client)
            if provider is None:
                raise GenerationConfigError("structured generation provider is disabled")
            structured = cast(StructuredLLMProvider, provider)
            return structured.generate_structured(request, execution)
        finally:
            client.close()


class _LazyProvider:
    """Resolve settings and provider only when an attempt actually dispatches."""

    def __init__(
        self,
        env_file: Path | None,
        provider_factory: ProviderFactory | None,
        backend: str,
        policy: GenerationPolicy,
    ) -> None:
        self._env_file = env_file
        self._provider_factory = provider_factory
        self._backend = backend
        self._policy = policy
        self._provider: StructuredLLMProvider | None = None

    def generate_structured(
        self,
        request: StructuredLLMRequest,
        execution: ExecutionControl,
    ) -> StructuredLLMResult:
        if self._provider is None:
            if self._backend != self._policy.backend:
                raise GenerationConfigError("generation backend differs from the registered run")
            if self._provider_factory is not None:
                self._provider = self._provider_factory()
            else:
                settings = load_settings(self._env_file)
                if settings.llm_provider == "disabled":
                    raise GenerationConfigError("structured generation provider is disabled")
                live_policy = policy_from_settings(settings, backend=self._backend)
                if live_policy.fingerprint() != self._policy.fingerprint():
                    raise GenerationConfigError(
                        "generation settings differ from the registered run"
                    )
                self._provider = _EphemeralDeepSeek(settings)
        return self._provider.generate_structured(request, execution)


class _StructuredStageProducer:
    """Bind one graph stage to the injected gateway and typed upstream output."""

    def __init__(
        self,
        reader: SQLiteProjectStore,
        gateway: StructuredGenerationGateway,
        binding: GenerationBinding,
        script_loader: Callable[[], ScriptSource | None],
        *,
        input_ceiling: int,
        cancellation: CancellationToken | None,
    ) -> None:
        self._reader = reader
        self._gateway = gateway
        self._binding = binding
        self._script_loader = script_loader
        self._input_ceiling = input_ceiling
        self._cancellation = cancellation or CancellationToken()

    def __call__(
        self,
        context: StageContext,
        inputs: tuple[Mapping[str, object], ...],
    ) -> Mapping[str, object]:
        stage = context.stage
        if stage not in STRUCTURED_STAGES:
            raise InvalidDataError("stage is not a structured generation stage")
        revision = self._reader.load_project_revision(context.request.revision_id)
        base = GenerationContext(
            request=context.request,
            stage=stage,
            spec=spec_for(stage),
            effect_key=context.effect_key,
            storyboard_sha256=context.storyboard_sha256,
            upstream=context.upstream_refs,
            upstream_digests=_upstream_digests(inputs),
            binding=self._binding,
            policy=self._gateway.policy,
        )
        recovered = self._gateway.recover(base)
        if recovered is not None:
            _LOGGER.info(
                "structured stage recovered",
                extra={
                    "event": "structured_stage_recovered",
                    "run_id": str(context.request.run_id),
                    "stage": stage,
                },
            )
            return recovered.marker

        script: ScriptSource | None = None
        if stage == "script_parse" and self._binding.source_kind == "script":
            script = self._script_loader()
            if script is None:
                raise InvalidDataError("script input is unavailable")
            if script.sha256 != self._binding.source_sha256:
                raise InvalidDataError("script input changed since the run was registered")

        if stage == "script_parse":
            stage_input = build_script_parse_input(
                revision,
                context.chapter_id,
                script,
                input_ceiling=self._input_ceiling,
            )
        elif stage == "narrative_plan":
            parsed = _upstream_model(inputs, ParsedScriptV1)
            stage_input = build_narrative_plan_input(
                revision,
                context.chapter_id,
                parsed,
                input_ceiling=self._input_ceiling,
            )
        else:
            plan = _upstream_model(inputs, NarrativePlanV1)
            stage_input = build_continuity_input(
                revision,
                context.chapter_id,
                plan,
                input_ceiling=self._input_ceiling,
            )
        outcome = self._gateway.generate(
            replace(base, stage_input=stage_input),
            ExecutionControl(cancellation=self._cancellation),
        )
        return outcome.marker


def _upstream_digests(inputs: tuple[Mapping[str, object], ...]) -> tuple[str, ...]:
    digests: list[str] = []
    for marker in inputs:
        generation = marker.get("generation")
        if isinstance(generation, Mapping):
            digest = generation.get("output_sha256")
            if isinstance(digest, str):
                digests.append(digest)
    return tuple(digests)


def _upstream_model[ModelT: BaseModel](
    inputs: tuple[Mapping[str, object], ...],
    model: type[ModelT],
) -> ModelT:
    if not inputs:
        raise InvalidDataError("required structured upstream output is missing")
    marker = inputs[-1]
    if marker.get("schema_version") != 2 or marker.get("kind") != "structured_v1":
        raise InvalidDataError("required structured upstream output is missing")
    output = marker.get("output")
    if not isinstance(output, Mapping):
        raise InvalidDataError("structured upstream output is corrupt")
    try:
        return model.model_validate(dict(output))
    except Exception:
        raise InvalidDataError("structured upstream output is corrupt") from None


def _story_marker(
    context: StageContext,
    *,
    kind: str,
    extra: Mapping[str, object],
) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema_version": 1,
        "stage": context.stage,
        "run_id": str(context.request.run_id),
        "project_id": str(context.request.project_id),
        "chapter_id": str(context.chapter_id),
        "revision_id": str(context.request.revision_id),
        "storyboard_sha256": context.storyboard_sha256,
        "upstream": [str(pointer.artifact_id) for pointer in context.upstream],
        "kind": kind,
        "chapter_title": context.chapter_title,
        "page_count": context.page_count,
    }
    payload.update(extra)
    return payload


def _span_payload(span: SourceSpan) -> dict[str, object]:
    return span.model_dump(mode="json")


def _finding_payload(
    code: str,
    *,
    event_ids: tuple[int, ...] = (),
    spans: tuple[SourceSpan, ...] = (),
) -> dict[str, object]:
    return {
        "code": code,
        "severity": blocking_finding(code),
        "event_ids": list(event_ids),
        "spans": [_span_payload(span) for span in spans],
        "remediation": remediation_for(code),
    }


class _StoryPlanProducerBase:
    """Shared unit execution and safe failure recording for story planning."""

    def __init__(
        self,
        reader: SQLiteProjectStore,
        gateway: StructuredGenerationGateway,
        generation_store: GenerationStore,
        binding: GenerationBinding,
        store: StoryPlanStore,
        source_loader: Callable[[], MarkdownSource | None],
        *,
        input_ceiling: int,
        cancellation: CancellationToken | None,
    ) -> None:
        self._reader = reader
        self._gateway = gateway
        self._generation_store = generation_store
        self._binding = binding
        self._store = store
        self._source_loader = source_loader
        self._input_ceiling = input_ceiling
        self._cancellation = cancellation or CancellationToken()

    def _options(self) -> StoryPlanOptions:
        options = self._binding.story_options()
        if options is None:
            raise StorageError("story plan options are missing")
        return options

    def _source(self) -> MarkdownSource:
        source = self._source_loader()
        if source is None:
            raise WorkflowConflictError("story plan source is required to resume")
        if source.sha256 != self._binding.source_sha256:
            raise WorkflowConflictError("story plan source does not match the run")
        return source

    def _unit_context(
        self,
        unit: SceneUnit | SegmentationUnit,
        context: StageContext,
        stage: Stage,
    ) -> tuple[str, GenerationUnit]:
        provisional = GenerationUnit(
            kind="scene" if isinstance(unit, SceneUnit) else "segmentation",
            ordinal=unit.ordinal,
            slot=unit.ordinal,
            input_digest=unit.stage_input.digest,
            source_digest=unit.source_digest,
            spec_digest=unit.spec.schema_digest(),
            effect_key=unit.stage_input.digest,
            input_digests=(unit.stage_input.digest,),
            coordinates=unit.coordinates,
        )
        effect_key = compute_story_plan_unit_effect_key(
            context.request, stage, self._binding, provisional
        )
        return effect_key, replace(provisional, effect_key=effect_key)

    def _run_unit(
        self,
        unit: SceneUnit | SegmentationUnit,
        context: StageContext,
        stage: Stage,
        parsed: ParsedChapter,
    ) -> BaseModel:
        effect_key, generation_unit = self._unit_context(unit, context, stage)
        _LOGGER.debug(
            "story plan unit dispatched",
            extra={
                "event": "story_plan_unit",
                "run_id": str(context.request.run_id),
                "stage": stage,
                "kind": generation_unit.kind,
                "ordinal": unit.ordinal,
                "estimated_input_tokens": unit.stage_input.estimated_input_tokens,
            },
        )
        generation = GenerationContext(
            request=context.request,
            stage=stage,
            spec=unit.spec,
            effect_key=effect_key,
            storyboard_sha256=context.storyboard_sha256,
            upstream=context.upstream_refs,
            binding=self._binding,
            policy=self._gateway.policy,
            stage_input=unit.stage_input,
            unit=generation_unit,
        )
        try:
            outcome = self._gateway.generate(
                generation, ExecutionControl(cancellation=self._cancellation)
            )
        except StructuredOutputExhaustedError as error:
            code = self._terminal_code(effect_key)
            local_findings = error.findings or self._stored_findings(effect_key)
            findings = self._anchored_findings(local_findings, unit, parsed, code)
            _LOGGER.warning(
                "story plan unit exhausted",
                extra={
                    "event": "story_plan_unit_exhausted",
                    "run_id": str(context.request.run_id),
                    "stage": stage,
                    "kind": generation_unit.kind,
                    "ordinal": unit.ordinal,
                    "error_code": code,
                },
            )
            self._record_failure(context.stage, code, findings)
            raise
        except GenerationInputError:
            self._record_failure(
                context.stage,
                "generation_input_too_large",
                (_finding_payload("source_limit"),),
            )
            raise
        return outcome.output

    def _recover_unit(
        self,
        unit: SceneUnit | SegmentationUnit,
        context: StageContext,
        stage: Stage,
    ) -> BaseModel | None:
        effect_key, generation_unit = self._unit_context(unit, context, stage)
        generation = GenerationContext(
            request=context.request,
            stage=stage,
            spec=unit.spec,
            effect_key=effect_key,
            storyboard_sha256=context.storyboard_sha256,
            upstream=context.upstream_refs,
            binding=self._binding,
            policy=self._gateway.policy,
            stage_input=unit.stage_input,
            unit=generation_unit,
        )
        outcome = self._gateway.recover(generation)
        return None if outcome is None else outcome.output

    def _replay_failure(self) -> None:
        failure = self._store.get_failure(self._binding.run_id)
        if failure is None:
            return
        _LOGGER.warning(
            "story plan failure replayed",
            extra={
                "event": "story_plan_failure_replayed",
                "run_id": str(self._binding.run_id),
                "failed_stage": failure.failed_stage,
                "error_code": failure.error_code,
            },
        )
        raise StoryPlanFailedError(failure.error_code, failure.findings)

    def _terminal_code(self, effect_key: str) -> str:
        records = self._generation_store.attempts(effect_key)
        for record in reversed(records):
            if record.outcome == "invalid" and record.error_code:
                return record.error_code
        return "structured_output_exhausted"

    def _stored_findings(self, effect_key: str) -> tuple[dict[str, object], ...]:
        records = self._generation_store.attempts(effect_key)
        for record in reversed(records):
            if record.outcome != "invalid":
                continue
            findings = self._generation_store.unit_findings(effect_key, record.attempt_number)
            if findings:
                return findings
        return ()

    def _anchored_findings(
        self,
        local_findings: tuple[dict[str, object], ...],
        unit: SceneUnit | SegmentationUnit,
        parsed: ParsedChapter,
        fallback_code: str,
    ) -> tuple[dict[str, object], ...]:
        if not local_findings:
            return (_finding_payload(fallback_code),)
        produced: list[dict[str, object]] = []
        for item in local_findings:
            code = str(item.get("code") or fallback_code)
            raw_ids = item.get("local_event_ids")
            local_ids = tuple(int(value) for value in raw_ids) if isinstance(raw_ids, list) else ()
            global_ids = tuple(unit.segment.event_start + value - 1 for value in local_ids)
            spans = tuple(
                parsed.events[event_id - 1].span
                for event_id in global_ids
                if 1 <= event_id <= len(parsed.events)
            )
            if len(spans) != len(global_ids):
                global_ids = ()
                spans = ()
            produced.append(_finding_payload(code, event_ids=global_ids, spans=spans))
        return tuple(produced[:32])

    def _record_failure(
        self,
        stage: Stage,
        code: str,
        findings: tuple[dict[str, object], ...],
    ) -> None:
        _LOGGER.warning(
            "story plan failure recorded",
            extra={
                "event": "story_plan_failure_recorded",
                "run_id": str(self._binding.run_id),
                "stage": stage,
                "error_code": code,
                "finding_count": len(findings),
                "findings_truncated": len(findings) > 32,
            },
        )
        self._store.record_failure(
            StoryPlanFailure(
                run_id=self._binding.run_id,
                failed_stage=stage,
                error_code=code,
                findings=findings[:32],
                findings_truncated=len(findings) > 32,
            )
        )

    def _verify_parse(self, payload: bytes, parsed: object) -> None:
        from nemu_graph.services.script_markdown import ParsedChapter

        assert isinstance(parsed, ParsedChapter)
        try:
            metadata = json.loads(payload)
        except ValueError:
            raise StorageError("story plan parse metadata is corrupt") from None
        if not isinstance(metadata, dict):
            raise StorageError("story plan parse metadata is corrupt")
        if (
            metadata.get("source_sha256") != parsed.source_sha256
            or metadata.get("source_length") != parsed.source_length
        ):
            raise StorageError("story plan parse metadata does not match the source")
        events = metadata.get("events")
        if not isinstance(events, list) or len(events) != len(parsed.events):
            raise StorageError("story plan parse metadata does not match the source")
        for expected, event in zip(events, parsed.events, strict=True):
            if not isinstance(expected, dict):
                raise StorageError("story plan parse metadata is corrupt")
            if (
                expected.get("event_id") != event.event_id
                or expected.get("kind") != event.kind
                or expected.get("sha256") != event.sha256
                or expected.get("span") != event.span.model_dump(mode="json")
            ):
                raise StorageError("story plan parse metadata does not match the source")

    def _parse_metadata(self, parsed: object, segments: tuple[object, ...]) -> dict[str, object]:
        from nemu_graph.services.script_markdown import ParsedChapter

        assert isinstance(parsed, ParsedChapter)
        return {
            "version": 1,
            "source_sha256": parsed.source_sha256,
            "source_length": parsed.source_length,
            "events": [
                {
                    "event_id": event.event_id,
                    "kind": event.kind,
                    "span": _span_payload(event.span),
                    "sha256": event.sha256,
                }
                for event in parsed.events
            ],
            "scenes": [
                {
                    "event_start": segment.event_start,  # type: ignore[attr-defined]
                    "event_end": segment.event_end,  # type: ignore[attr-defined]
                    "heading": segment.heading,  # type: ignore[attr-defined]
                    "origin": segment.origin,  # type: ignore[attr-defined]
                }
                for segment in segments
            ],
        }


class _StoryPlanParseProducer(_StoryPlanProducerBase):
    """Run deterministic scanning plus any eligible segmentation unit."""

    def __call__(
        self,
        context: StageContext,
        inputs: tuple[Mapping[str, object], ...],
    ) -> Mapping[str, object]:
        del inputs
        self._replay_failure()
        raw = self._source()
        options = self._options()
        try:
            parsed = parse_chapter_markdown(raw.data, options)
        except ScriptMarkdownError as error:
            _LOGGER.warning(
                "story plan parse failed",
                extra={
                    "event": "story_plan_parse_failed",
                    "run_id": str(context.request.run_id),
                    "stage": "script_parse",
                    "error_code": error.finding_code,
                },
            )
            self._record_failure(
                "script_parse", error.finding_code, (_finding_payload(error.finding_code),)
            )
            raise InvalidDataError("script markdown is invalid") from None

        segments = list(parsed.segments)
        eligible = next((item for item in segments if not item.deterministic), None)
        if eligible is not None:
            try:
                unit = build_segmentation_unit(
                    parsed,
                    eligible,
                    ordinal=1,
                    input_ceiling=self._input_ceiling,
                )
            except GenerationInputError:
                self._record_failure(
                    "script_parse",
                    "generation_input_too_large",
                    (_finding_payload("source_limit"),),
                )
                raise
            if unit is not None:
                decision = cast(
                    SegmentationDecisionV1,
                    self._run_unit(unit, context, "script_parse", parsed),
                )
                replacement = segment_parsed_chapter(parsed, eligible, decision)
                position = segments.index(eligible)
                segments[position : position + 1] = replacement

        _LOGGER.debug(
            "story plan parsed",
            extra={
                "event": "story_plan_parsed",
                "run_id": str(context.request.run_id),
                "stage": "script_parse",
                "event_count": len(parsed.events),
                "scene_count": len(segments),
            },
        )
        metadata = self._parse_metadata(parsed, tuple(segments))
        payload = canonical_json_bytes(metadata)
        record = StoryPlanParseRecord(
            run_id=context.request.run_id,
            effect_key=context.effect_key,
            metadata_version=1,
            digest=hashlib.sha256(payload).hexdigest(),
            payload=payload,
        )
        self._store.put_parse(record)
        return _story_marker(
            context,
            kind="story_plan_parse_v1",
            extra={
                "parse": {
                    "effect_key": record.effect_key,
                    "metadata_version": record.metadata_version,
                    "digest": record.digest,
                    "source_sha256": parsed.source_sha256,
                    "event_count": len(parsed.events),
                    "scene_count": len(segments),
                }
            },
        )


class _StoryPlanNarrativeProducer(_StoryPlanProducerBase):
    """Recover or generate scene decisions, assemble, and publish one plan."""

    def __call__(
        self,
        context: StageContext,
        inputs: tuple[Mapping[str, object], ...],
    ) -> Mapping[str, object]:
        reference = self._store.get_for_run(context.request.run_id)
        failure = self._store.get_failure(context.request.run_id)
        if reference is not None and failure is not None:
            raise StorageError("story plan run has both a plan and a terminal failure")
        if failure is not None:
            self._replay_failure()
        if reference is not None:
            plan = self._store.get_by_id(reference.plan_id)
            if (
                plan.project_id != context.request.project_id
                or plan.chapter_id != context.request.chapter_id
                or plan.base_revision_id != context.request.revision_id
                or reference.revision_id != context.request.revision_id
                or reference.schema_version != plan.schema_version
            ):
                raise StorageError("story plan association does not match the run")
            _LOGGER.debug(
                "story plan publication replayed",
                extra={
                    "event": "story_plan_publication_replayed",
                    "run_id": str(context.request.run_id),
                    "stage": "narrative_plan",
                    "page_count": len(plan.pages),
                    "beat_count": len(plan.beats),
                },
            )
            return _story_marker(
                context,
                kind="story_plan_v1",
                extra={
                    "plan": {
                        "plan_id": reference.plan_id,
                        "schema_version": reference.schema_version,
                        "revision_id": str(reference.revision_id),
                        "page_count": len(plan.pages),
                        "beat_count": len(plan.beats),
                    }
                },
            )
        if not inputs:
            raise InvalidDataError("story plan parse metadata is missing")
        parse_marker = inputs[-1]
        if parse_marker.get("kind") != "story_plan_parse_v1":
            raise InvalidDataError("story plan parse marker is missing")
        parse_info = parse_marker.get("parse")
        if not isinstance(parse_info, Mapping):
            raise InvalidDataError("story plan parse marker is invalid")
        record = self._store.get_parse(context.request.run_id)
        if record is None:
            raise StorageError("story plan parse metadata is missing")
        if (
            record.effect_key != parse_info.get("effect_key")
            or record.digest != parse_info.get("digest")
            or record.metadata_version != parse_info.get("metadata_version")
        ):
            raise StorageError("story plan parse metadata does not match its receipt")

        raw = self._source()
        options = self._options()
        try:
            parsed = parse_chapter_markdown(raw.data, options)
        except ScriptMarkdownError as error:
            _LOGGER.warning(
                "story plan parse failed",
                extra={
                    "event": "story_plan_parse_failed",
                    "run_id": str(context.request.run_id),
                    "stage": "narrative_plan",
                    "error_code": error.finding_code,
                },
            )
            self._record_failure(
                "narrative_plan", error.finding_code, (_finding_payload(error.finding_code),)
            )
            raise InvalidDataError("script markdown is invalid") from None
        self._verify_parse(record.payload, parsed)

        segments = list(parsed.segments)
        eligible = next((item for item in segments if not item.deterministic), None)
        if eligible is not None:
            try:
                unit = build_segmentation_unit(
                    parsed,
                    eligible,
                    ordinal=1,
                    input_ceiling=self._input_ceiling,
                )
            except GenerationInputError:
                self._record_failure(
                    "script_parse",
                    "generation_input_too_large",
                    (_finding_payload("source_limit"),),
                )
                raise
            if unit is not None:
                recovered = self._recover_unit(unit, context, "script_parse")
                decision = (
                    recovered
                    if recovered is not None
                    else self._run_unit(unit, context, "script_parse", parsed)
                )
                replacement = segment_parsed_chapter(
                    parsed, eligible, cast(SegmentationDecisionV1, decision)
                )
                position = segments.index(eligible)
                segments[position : position + 1] = replacement

        revision = self._reader.load_project_revision(context.request.revision_id)
        chapter = next(
            (item for item in revision.project.chapters if item.id == context.chapter_id),
            None,
        )
        if chapter is None:
            raise InvalidDataError("chapter is not part of the pinned revision")

        decisions: list[SceneDecisionResult] = []
        for ordinal, segment in enumerate(segments, start=1):
            try:
                scene_unit = build_scene_unit(
                    revision,
                    chapter,
                    parsed,
                    segment,
                    ordinal=ordinal,
                    input_ceiling=self._input_ceiling,
                )
            except GenerationInputError:
                self._record_failure(
                    "narrative_plan",
                    "generation_input_too_large",
                    (_finding_payload("source_limit"),),
                )
                raise
            recovered = self._recover_unit(scene_unit, context, "narrative_plan")
            decision = (
                recovered
                if recovered is not None
                else self._run_unit(scene_unit, context, "narrative_plan", parsed)
            )
            decisions.append(SceneDecisionResult(segment, cast(SceneDecisionV1, decision)))

        from nemu_graph.services.story_planning import style_facts

        try:
            plan = assemble_story_plan(
                parsed,
                project_id=context.request.project_id,
                chapter_id=context.request.chapter_id,
                base_revision_id=context.request.revision_id,
                options=options,
                segments=tuple(segments),
                decisions=tuple(decisions),
                style_facts=style_facts(revision),
            )
            verify_plan_against_source(plan, raw.data)
            verify_plan_against_projection(plan, revision, raw.data)
        except ValueError:
            self._record_failure("narrative_plan", "storage_error", ())
            raise StorageError("story plan assembly does not match the source") from None
        reference = self._store.publish(context.request.run_id, context.effect_key, plan)
        _LOGGER.debug(
            "story plan published",
            extra={
                "event": "story_plan_published",
                "run_id": str(context.request.run_id),
                "stage": "narrative_plan",
                "page_count": len(plan.pages),
                "beat_count": len(plan.beats),
            },
        )
        return _story_marker(
            context,
            kind="story_plan_v1",
            extra={
                "plan": {
                    "plan_id": reference.plan_id,
                    "schema_version": reference.schema_version,
                    "revision_id": str(reference.revision_id),
                    "page_count": len(plan.pages),
                    "beat_count": len(plan.beats),
                }
            },
        )


class _ContinuityProducer:
    """Reduce authored evidence over one already-published StoryPlan."""

    def __init__(
        self,
        reader: SQLiteProjectStore,
        store: ContinuityStore,
        plan_store: StoryPlanStore,
        source_loader: Callable[[], ContinuitySource | None],
        *,
        expected_plan_id: str,
        expected_input_sha256: str,
    ) -> None:
        self._reader = reader
        self._store = store
        self._plan_store = plan_store
        self._source_loader = source_loader
        self._expected_plan_id = expected_plan_id
        self._expected_input_sha256 = expected_input_sha256

    def __call__(
        self,
        context: StageContext,
        inputs: tuple[Mapping[str, object], ...],
    ) -> Mapping[str, object]:
        del inputs
        existing = self._store.get_for_run(context.request.run_id)
        if existing is not None:
            _LOGGER.debug(
                "continuity publication replayed",
                extra={
                    "event": "continuity_replayed",
                    "run_id": str(context.request.run_id),
                    "stage": "continuity",
                    "artifact_id": existing.continuity_id,
                },
            )
            return _story_marker(
                context,
                kind="visual_continuity_v1",
                extra={
                    "continuity_id": existing.continuity_id,
                    "continuity_schema_version": existing.schema_version,
                },
            )
        source = self._source_loader()
        if source is None:
            raise WorkflowConflictError("continuity input is required to resume")
        if source.sha256 != self._expected_input_sha256:
            raise WorkflowConflictError("continuity input does not match the run")
        try:
            document = decode_continuity_input(source.data)
        except ValueError:
            raise InvalidDataError("continuity input is invalid") from None
        reference = self._plan_store.get_for_run(context.request.continuity.story_plan_run_id)  # type: ignore[union-attr]
        if reference is None or reference.plan_id != self._expected_plan_id:
            raise StorageError("continuity story plan is missing")
        plan = self._plan_store.get_by_id(reference.plan_id)
        if (
            plan.project_id != context.request.project_id
            or plan.chapter_id != context.chapter_id
            or plan.base_revision_id != context.request.revision_id
        ):
            raise InvalidDataError("continuity story plan does not match the run")
        revision = self._reader.load_project_revision(context.request.revision_id)
        bound = bind_continuity_inputs(
            plan,
            reference.plan_id,
            revision,
            document,
            source.sha256,
        )
        artifact = enrich_snapshot_pins(evaluate_continuity(bound), revision.assets)
        published = self._store.publish(
            context.request.run_id,
            context.effect_key,
            artifact,
        )
        _LOGGER.info(
            "continuity completed",
            extra={
                "event": "continuity_completed",
                "run_id": str(context.request.run_id),
                "stage": "continuity",
                "status": "completed",
            },
        )
        return _story_marker(
            context,
            kind="visual_continuity_v1",
            extra={
                "continuity_id": published.continuity_id,
                "continuity_schema_version": published.schema_version,
            },
        )


def policy_from_settings(settings: Settings, *, backend: str) -> GenerationPolicy:
    endpoint = ""
    if backend == "deepseek":
        endpoint = hashlib.sha256(settings.deepseek_base_url.encode("utf-8")).hexdigest()
    return GenerationPolicy(
        backend=backend,
        model=settings.deepseek_model,
        input_token_ceiling=settings.generation_input_token_ceiling,
        output_token_ceiling=settings.generation_output_token_ceiling,
        stage_timeout_seconds=settings.generation_stage_timeout_seconds,
        request_limit_per_minute=settings.generation_request_limit_per_minute,
        token_limit_per_minute=settings.generation_token_limit_per_minute,
        repair_credits=settings.generation_repair_credits,
        throttle_credits=settings.generation_throttle_credits,
        input_price_usd_per_million=settings.generation_input_price_usd_per_million,
        output_price_usd_per_million=settings.generation_output_price_usd_per_million,
        endpoint_fingerprint=endpoint,
    )


def read_story_plan(
    project_root: Path,
    *,
    run_id: UUID | None = None,
    plan_id: str | None = None,
) -> StoryPlanResult:
    """Read a published StoryPlan without a provider, saver, or gate."""

    repository = WorkflowRuntimeRepository(project_root)
    with repository.open_story_plan_read() as store:
        if plan_id is not None:
            plan = store.get_by_id(plan_id)
            return StoryPlanResult(
                plan_id=plan_id,
                revision_id=plan.base_revision_id,
                plan=plan,
            )
        if run_id is None:
            raise InvalidDataError("a run or plan identifier is required")
        request = store.get_run_request(run_id)
        if request is None:
            raise NotFoundError("workflow run not found")
        if request.generation_mode != "story-plan":
            raise InvalidDataError("workflow run is not a story planning run")
        reference = store.get_for_run(run_id)
        if reference is not None:
            plan = store.get_by_id(reference.plan_id)
            return StoryPlanResult(
                plan_id=reference.plan_id,
                revision_id=reference.revision_id,
                plan=plan,
            )
        failure = store.get_failure(run_id)
        if failure is not None:
            raise StoryPlanFailedError(failure.error_code, failure.findings)
        raise StoryPlanNotReadyError()


def read_continuity(
    project_root: Path,
    *,
    run_id: UUID,
) -> ContinuityResult:
    """Read a published continuity artifact without a provider or saver."""

    repository = WorkflowRuntimeRepository(project_root)
    with repository.open_continuity_read() as store:
        request = store.get_run_request(run_id)
        if request.generation_mode != "visual-continuity":
            raise NotFoundError("workflow run not found")
        published = store.get_for_run(run_id)
        if published is None:
            raise ContinuityNotReadyError()
        return ContinuityResult(
            continuity_id=published.continuity_id,
            artifact=published.artifact,
        )


def build_continuity_run_inputs(
    project_root: Path,
    *,
    story_plan_run_id: UUID,
    continuity_input_path: str,
    project_id: UUID | None = None,
    chapter_id: UUID | None = None,
    revision_id: UUID | None = None,
) -> ContinuityRunInputs:
    """Resolve the exact pins required to register a continuity run."""

    workspace = Workspace(project_root)
    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open_story_plan_read() as store:
        reference = store.get_for_run(story_plan_run_id)
        if reference is None:
            raise ContinuityNotReadyError()
        plan = store.get_by_id(reference.plan_id)
    source = load_continuity_source(workspace, continuity_input_path)
    try:
        document = decode_continuity_input(source.data)
    except ValueError:
        raise InvalidDataError("continuity input is invalid") from None
    if document.story_plan_id != reference.plan_id:
        raise InvalidDataError("continuity evidence names another story plan")
    if plan.base_revision_id != reference.revision_id:
        raise StorageError("continuity story plan provenance is inconsistent")
    if project_id is not None and plan.project_id != project_id:
        raise InvalidDataError("continuity story plan belongs to another project")
    if chapter_id is not None and plan.chapter_id != chapter_id:
        raise InvalidDataError("continuity story plan belongs to another chapter")
    if revision_id is not None and plan.base_revision_id != revision_id:
        raise InvalidDataError("continuity story plan belongs to another revision")
    reader = SQLiteProjectStore.open_existing(
        workspace,
        FilesystemArtifactStore(workspace),
    )
    revision = reader.load_project_revision(reference.revision_id)
    return ContinuityRunInputs(
        story_plan_run_id=story_plan_run_id,
        story_plan_id=reference.plan_id,
        input_sha256=source.sha256,
        storyboard_sha256=revision.manifest.storyboard_sha256,
        catalog_sha256=catalog_digest(revision.assets),
    )


def open_workflow_service(
    project_root: Path,
    *,
    env_file: Path | None = None,
    provider_factory: ProviderFactory | None = None,
    provider_backend: str | None = None,
) -> WorkflowRunService:
    """Assemble one project-scoped service with offline stubs and optional LLM."""

    workspace = Workspace(project_root)
    repository = WorkflowRuntimeRepository(
        workspace.root,
        checkpointer_factory=make_checkpointer,
    )
    backend = provider_backend or ("fixture" if provider_factory is not None else "deepseek")

    def open_reader() -> SQLiteProjectStore:
        return SQLiteProjectStore.open_existing(
            workspace,
            FilesystemArtifactStore(workspace),
        )

    def binding_factory(
        request: StartWorkflow,
        script_path: str | None,
    ) -> GenerationBinding | None:
        if request.generation_mode == "visual-continuity":
            if script_path is not None or request.continuity is None:
                raise InvalidDataError("continuity inputs are invalid")
            return None
        if request.generation_mode == "offline":
            if script_path is not None:
                raise InvalidDataError("a script path requires structured generation")
            revision = open_reader().load_project_revision(request.revision_id)
            return GenerationBinding(
                run_id=request.run_id,
                generation_mode="offline",
                source_kind="revision",
                source_sha256=revision.manifest.storyboard_sha256,
                policy_fingerprint=hashlib.sha256(b"nemu-graph/offline/v1").hexdigest(),
                policy_json="{}",
                schema_version=2,
            )
        settings = load_settings(env_file)
        if provider_factory is None and settings.llm_provider == "disabled":
            raise GenerationConfigError("structured generation provider is disabled")
        policy = policy_from_settings(settings, backend=backend)
        if request.generation_mode == "story-plan":
            if script_path is None:
                raise InvalidDataError("a script path is required for story planning")
            if request.story_options is None:
                raise InvalidDataError("story plan options are required")
            markdown = load_markdown_source(workspace, script_path)
            return GenerationBinding(
                run_id=request.run_id,
                generation_mode="story-plan",
                source_kind="markdown",
                source_sha256=markdown.sha256,
                policy_fingerprint=policy.fingerprint(),
                policy_json=policy.to_json(),
                schema_version=STORY_PLAN_EFFECT_BINDING_VERSION,
                story_options_json=canonical_json_bytes(
                    request.story_options.model_dump(mode="json")
                ).decode("utf-8"),
                recipe_revision=STORY_PLAN_RECIPE_REVISION,
            )
        source_kind: SourceKind
        if script_path is not None:
            script = load_script_source(workspace, script_path)
            source_kind = "script"
            source_digest = script.sha256
        else:
            revision = open_reader().load_project_revision(request.revision_id)
            source_kind = "revision"
            source_digest = revision.manifest.storyboard_sha256
        return GenerationBinding(
            run_id=request.run_id,
            generation_mode="structured",
            source_kind=source_kind,
            source_sha256=source_digest,
            policy_fingerprint=policy.fingerprint(),
            policy_json=policy.to_json(),
            schema_version=STRUCTURED_EFFECT_BINDING_VERSION,
        )

    def producer_factory(
        request: StartWorkflow,
        session: WorkflowSessionPort,
        script_path: str | None,
        continuity_input_path: str | None,
        cancellation: CancellationToken | None,
    ) -> Mapping[Stage, StubProducer]:
        if request.generation_mode == "visual-continuity":
            inputs = request.continuity
            if inputs is None or script_path is not None:
                raise InvalidDataError("continuity inputs are invalid")

            def continuity_loader() -> ContinuitySource | None:
                if continuity_input_path is None:
                    return None
                return load_continuity_source(workspace, continuity_input_path)

            return {
                "continuity": _ContinuityProducer(
                    open_reader(),
                    session.continuity_store,
                    session.story_plan_store,
                    continuity_loader,
                    expected_plan_id=inputs.story_plan_id,
                    expected_input_sha256=inputs.input_sha256,
                )
            }
        binding = session.generation_store.get_binding(request.run_id)
        if binding is None or not binding.policy_json:
            raise StorageError("structured generation binding is missing")
        try:
            policy = GenerationPolicy.from_payload(json.loads(binding.policy_json))
        except ValueError:
            raise StorageError("structured generation policy is corrupt") from None
        if policy.fingerprint() != binding.policy_fingerprint:
            raise StorageError("structured generation policy does not match its binding")
        gateway = StructuredGenerationGateway(
            session.generation_store,
            _LazyProvider(env_file, provider_factory, backend, policy),
            policy,
        )

        def script_loader() -> ScriptSource | None:
            if script_path is None:
                return None
            return load_script_source(workspace, script_path)

        def markdown_loader() -> MarkdownSource | None:
            if script_path is None:
                return None
            return load_markdown_source(workspace, script_path)

        reader = open_reader()
        if request.generation_mode == "story-plan":
            common = {
                "reader": reader,
                "gateway": gateway,
                "generation_store": session.generation_store,
                "binding": binding,
                "store": session.story_plan_store,
                "source_loader": markdown_loader,
                "input_ceiling": policy.input_token_ceiling,
                "cancellation": cancellation,
            }
            return {
                "script_parse": _StoryPlanParseProducer(**common),  # type: ignore[arg-type]
                "narrative_plan": _StoryPlanNarrativeProducer(**common),  # type: ignore[arg-type]
            }

        producers: dict[Stage, StubProducer] = {}
        for stage in sorted(STRUCTURED_STAGES, key=str):
            producers[stage] = _StructuredStageProducer(
                reader,
                gateway,
                binding,
                script_loader,
                input_ceiling=policy.input_token_ceiling,
                cancellation=cancellation,
            )
        return producers

    runtime = WorkflowRuntime(
        open_session=lambda *, initialize, migrate=False: cast(
            AbstractContextManager[WorkflowSessionPort],
            repository.open(initialize=initialize, migrate=migrate),
        ),
        open_reader=open_reader,
        producers=default_stub_producers(),
        binding_factory=binding_factory,
        producer_factory=producer_factory,
        read_story_plan=read_story_plan,
        read_continuity=read_continuity,
    )
    _LOGGER.debug(
        "workflow service assembled",
        extra={"event": "workflow_service_assembled", "operation": "assemble"},
    )
    return LangGraphWorkflowRunService(runtime)


__all__ = [
    "ApprovalResume",
    "CancellationToken",
    "ContinueRun",
    "ContinuityRunInputs",
    "StartWorkflow",
    "StoryPlanOptions",
    "WorkflowStatus",
    "WorkflowUsage",
    "build_continuity_run_inputs",
    "open_workflow_service",
    "policy_from_settings",
    "read_continuity",
    "read_story_plan",
]
