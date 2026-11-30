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

import httpx
from pydantic import BaseModel

from nemu_graph.domain.execution import CancellationToken, ExecutionControl
from nemu_graph.errors import GenerationConfigError, InvalidDataError, StorageError
from nemu_graph.generation.models import StructuredLLMRequest, StructuredLLMResult
from nemu_graph.generation.stage_outputs import NarrativePlanV1, ParsedScriptV1
from nemu_graph.generation.stages import spec_for
from nemu_graph.integrations.providers import build_llm_provider
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.script_inputs import load_script_source
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
from nemu_graph.repositories.workspace import Workspace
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
from nemu_graph.services.ports import ScriptSource, StructuredLLMProvider
from nemu_graph.services.workflow_effects import (
    STRUCTURED_EFFECT_BINDING_VERSION,
    STRUCTURED_STAGES,
    GenerationBinding,
    SourceKind,
    WorkflowSessionPort,
)
from nemu_graph.services.workflow_runs import (
    ApprovalResume,
    ContinueRun,
    Stage,
    StartWorkflow,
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
    ) -> GenerationBinding:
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
        cancellation: CancellationToken | None,
    ) -> Mapping[Stage, StubProducer]:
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

        reader = open_reader()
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
    "StartWorkflow",
    "WorkflowStatus",
    "WorkflowUsage",
    "open_workflow_service",
    "policy_from_settings",
]
