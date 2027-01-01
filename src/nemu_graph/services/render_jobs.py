"""Request-driven coordination of one durable render job at a time.

The coordinator never schedules background work. Each call performs one
bounded wait, persists every transition before the next external step and
never resubmits after an uncertain dispatch.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from nemu_graph.domain.render_drafts import (
    PreparedRenderInputV1,
    RenderJobV1,
    RenderManifestV1,
    selector_fingerprint,
    value_digest,
)
from nemu_graph.domain.render_recipes import RenderRecipeV1, recipe_digest
from nemu_graph.errors import WorkflowConflictError
from nemu_graph.services.ports import (
    RenderArtifactStore,
    RenderJobBackend,
    RenderJobStore,
)

_LOGGER = logging.getLogger("nemu_graph.services.render_jobs")

_CLAIMED = frozenset({"dispatching", "accepted", "queued", "running"})
_TERMINAL = frozenset({"published", "stale", "failed", "cancelled"})


@dataclass(frozen=True, slots=True)
class RenderRunResult:
    job: RenderJobV1
    manifest: RenderManifestV1 | None = None


class RenderJobCoordinator:
    """Advance exactly one existing draft per call."""

    def __init__(
        self,
        store: RenderJobStore,
        backend: RenderJobBackend | None,
        artifacts: RenderArtifactStore,
        *,
        total_wait_seconds: float = 120.0,
        poll_interval_seconds: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store = store
        self._backend = backend
        self._artifacts = artifacts
        self._total_wait = total_wait_seconds
        self._poll = poll_interval_seconds
        self._clock = clock
        self._sleep = sleep

    def status(self, draft_id: UUID) -> RenderJobV1:
        job = self._store.get(draft_id)
        if job is None:
            from nemu_graph.errors import NotFoundError

            raise NotFoundError("render draft not found")
        return job

    def read_published(self, job: RenderJobV1) -> tuple[RenderManifestV1, bytes]:
        manifest = self._artifacts.read_published_manifest(job)
        media = self._artifacts.read_published_media(job, manifest.media_id)
        return manifest, media

    async def start(
        self,
        *,
        prepared: PreparedRenderInputV1,
        recipe: RenderRecipeV1,
        draft_id: UUID,
        prompt_id: UUID,
        parent_draft_id: UUID | None,
        endpoint_digest: str,
    ) -> RenderRunResult:
        if self._backend is None:
            from nemu_graph.errors import RenderUnavailableError

            raise RenderUnavailableError()
        deadline = self._clock() + self._total_wait
        selector = selector_fingerprint(
            target=prepared.target,
            recipe_id=prepared.parameters.recipe_id,
            model=prepared.parameters.model,
            model_version=prepared.parameters.model_version,
            seed=prepared.parameters.seed,
            width=prepared.parameters.width,
            height=prepared.parameters.height,
            parent_draft_id=parent_draft_id,
            denoise_permille=prepared.parameters.denoise_permille,
        )
        request = _request_fingerprint(prepared, endpoint_digest, recipe)
        job, created = self._store.reserve(
            draft_id=draft_id,
            prompt_id=prompt_id,
            parent_draft_id=parent_draft_id,
            selector_fingerprint=selector,
            request_fingerprint=request,
            provenance=prepared.provenance,
            parameters=prepared.parameters,
            references=prepared.references,
            endpoint_digest=endpoint_digest,
        )
        _LOGGER.debug(
            "render draft reserved",
            extra={
                "event": "render_state_changed",
                "draft_id": str(draft_id),
                "state": job.state,
                "disposition": "created" if created else "replayed",
            },
        )
        if job.state == "published":
            return RenderRunResult(job, self._artifacts.read_published_manifest(job))
        if job.state in _TERMINAL:
            return RenderRunResult(job)
        if job.request_fingerprint != request:
            raise WorkflowConflictError("render draft configuration changed")
        if job.state == "prepared":
            job = await self._dispatch(
                job, prepared, recipe, prompt_id, endpoint_digest, deadline=deadline
            )
        return await self._advance(job, deadline=deadline)

    async def resume(
        self,
        *,
        job: RenderJobV1,
        prepared: PreparedRenderInputV1 | None,
        recipe: RenderRecipeV1 | None,
        endpoint_digest: str,
    ) -> RenderRunResult:
        if job.state == "published":
            return RenderRunResult(job, self._artifacts.read_published_manifest(job))
        if job.state in _TERMINAL:
            return RenderRunResult(job)
        deadline = self._clock() + self._total_wait
        if job.state == "prepared":
            if self._backend is None or prepared is None or recipe is None:
                from nemu_graph.errors import RenderUnavailableError

                raise RenderUnavailableError()
            request = _request_fingerprint(prepared, endpoint_digest, recipe)
            if job.request_fingerprint != request:
                raise WorkflowConflictError("render draft configuration changed")
            job = await self._dispatch(
                job, prepared, recipe, job.prompt_id, endpoint_digest, deadline=deadline
            )
        return await self._advance(job, deadline=deadline)

    def _remaining(self, deadline: float) -> float:
        return max(0.0, deadline - self._clock())

    async def _dispatch(
        self,
        job: RenderJobV1,
        prepared: PreparedRenderInputV1,
        recipe: RenderRecipeV1,
        prompt_id: UUID,
        endpoint_digest: str,
        *,
        deadline: float,
    ) -> RenderJobV1:
        assert self._backend is not None
        try:
            async with asyncio.timeout(self._remaining(deadline)):
                preflight = await self._backend.preflight(prepared, recipe, prompt_id)
        except TimeoutError:
            return self._store.record_observation(
                job.draft_id,
                expected_revision=job.revision,
                state=job.state,
                last_code="render_unresolved",
            )
        if preflight.endpoint_digest != endpoint_digest:
            raise WorkflowConflictError("render endpoint configuration changed")
        claimed = self._store.claim_dispatch(
            job.draft_id,
            expected_revision=job.revision,
            workflow_sha256=preflight.workflow_sha256,
        )
        if claimed is None:
            latest = self._store.get(job.draft_id)
            return job if latest is None else latest
        job = claimed
        if job.state in _TERMINAL:
            return job
        latest = self._store.get(job.draft_id)
        if latest is not None:
            if latest.cancel_requested and latest.state not in _TERMINAL:
                return self._store.record_observation(
                    latest.draft_id,
                    expected_revision=latest.revision,
                    state="cancelled",
                    last_code="render_cancelled",
                )
            if latest.state != "dispatching":
                return latest
        try:
            async with asyncio.timeout(self._remaining(deadline)):
                submission = await self._backend.submit(preflight, prompt_id, job.draft_id)
        except TimeoutError:
            return self._store.record_observation(
                job.draft_id,
                expected_revision=job.revision,
                state=job.state,
                last_code="render_unresolved",
            )
        if submission.uncertain:
            return self._store.record_observation(
                job.draft_id,
                expected_revision=job.revision,
                state="dispatching",
                last_code="render_unresolved",
            )
        if not submission.accepted:
            return self._store.record_observation(
                job.draft_id,
                expected_revision=job.revision,
                state="failed",
                last_code="render_rejected",
            )
        return self._store.record_observation(
            job.draft_id,
            expected_revision=job.revision,
            state="accepted",
        )

    async def _advance(self, job: RenderJobV1, *, deadline: float) -> RenderRunResult:
        assert self._backend is not None
        pending_logged = False
        while True:
            if job.state in _TERMINAL:
                return RenderRunResult(job)
            if job.cancel_requested and job.state == "output_ready":
                return RenderRunResult(
                    self._store.record_observation(
                        job.draft_id,
                        expected_revision=job.revision,
                        state="cancelled",
                        last_code="render_cancelled",
                    )
                )
            if (
                job.cancel_requested
                and job.state in {"queued", "running"}
                and not job.cancel_acknowledged
            ):
                try:
                    async with asyncio.timeout(self._remaining(deadline)):
                        acknowledged = await self._backend.cancel(job.prompt_id)
                except TimeoutError:
                    acknowledged = False
                if acknowledged:
                    job = self._store.acknowledge_cancel(
                        job.draft_id, outcome="cancel_action_acknowledged"
                    )
            if self._remaining(deadline) <= 0:
                job = self._record_unresolved(job)
                return RenderRunResult(job)
            try:
                async with asyncio.timeout(self._remaining(deadline)):
                    observation = await self._backend.observe(job.prompt_id)
            except TimeoutError:
                job = self._record_unresolved(job)
                return RenderRunResult(job)
            if job.cancel_requested and job.cancel_acknowledged and observation.state == "unknown":
                return RenderRunResult(
                    self._store.record_observation(
                        job.draft_id,
                        expected_revision=job.revision,
                        state="cancelled",
                        last_code="render_cancel_acknowledged",
                    )
                )
            if observation.state == "output_ready" and observation.output is not None:
                if job.cancel_requested:
                    return RenderRunResult(
                        self._store.record_observation(
                            job.draft_id,
                            expected_revision=job.revision,
                            state="cancelled",
                            last_code="render_cancelled",
                        )
                    )
                job = self._store.record_observation(
                    job.draft_id,
                    expected_revision=job.revision,
                    state="output_ready",
                )
                try:
                    async with asyncio.timeout(self._remaining(deadline)):
                        output = await self._backend.fetch_output(job.prompt_id, observation.output)
                except TimeoutError:
                    return RenderRunResult(self._record_unresolved(job))
                self._artifacts.stage_candidate(job, output)
                verified = self._artifacts.verify_candidate(job)
                job = self._store.publish(
                    job.draft_id,
                    expected_revision=job.revision,
                    manifest_id=value_digest(verified),
                    media_sha256=verified.png_sha256,
                    expected_head=job.expected_head,
                )
                _LOGGER.info(
                    "render draft published",
                    extra={
                        "event": "render_draft_published",
                        "draft_id": str(job.draft_id),
                        "artifact_id": value_digest(verified),
                        "project_id": str(job.project_id),
                    },
                )
                return RenderRunResult(job, verified)
            if observation.state == "failed":
                state = "cancelled" if job.cancel_requested else "failed"
                return RenderRunResult(
                    self._store.record_observation(
                        job.draft_id,
                        expected_revision=job.revision,
                        state=state,
                        last_code="render_failed",
                    )
                )
            if observation.state in {"queued", "running"}:
                state = "running" if observation.state == "running" else "queued"
                job = self._store.record_observation(
                    job.draft_id,
                    expected_revision=job.revision,
                    state=state,
                )
            if self._clock() >= deadline:
                if not pending_logged:
                    _LOGGER.warning(
                        "render reconciliation pending",
                        extra={
                            "event": "render_reconciliation_pending",
                            "draft_id": str(job.draft_id),
                            "state": job.state,
                        },
                        stacklevel=2,
                    )
                    pending_logged = True
                job = self._record_unresolved(job)
                return RenderRunResult(job)
            await self._sleep(self._poll)

    def _record_unresolved(self, job: RenderJobV1) -> RenderJobV1:
        return self._store.record_observation(
            job.draft_id,
            expected_revision=job.revision,
            state=job.state,
            last_code="render_unresolved",
        )

    async def cancel(self, job: RenderJobV1) -> RenderJobV1:
        job = self._store.request_cancel(job.draft_id)
        if job.state in _TERMINAL - {"published", "stale"}:
            return job
        if self._backend is None or job.state not in _CLAIMED:
            return job
        try:
            async with asyncio.timeout(self._total_wait):
                acknowledged = await self._backend.cancel(job.prompt_id)
        except TimeoutError:
            acknowledged = False
        if acknowledged:
            return self._store.acknowledge_cancel(
                job.draft_id, outcome="cancel_action_acknowledged"
            )
        latest = self._store.get(job.draft_id)
        return job if latest is None else latest


def _request_fingerprint(
    prepared: PreparedRenderInputV1, endpoint_digest: str, recipe: RenderRecipeV1
) -> str:
    payload = {
        "input": value_digest(prepared),
        "endpoint": endpoint_digest,
        "recipe": recipe_digest(recipe),
    }
    text = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256((text + "\n").encode("utf-8")).hexdigest()


__all__ = ["RenderJobCoordinator", "RenderRunResult"]
