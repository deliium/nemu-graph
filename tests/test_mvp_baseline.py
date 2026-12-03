"""Opt-in reproducible MVP baseline measurements (no absolute timing gate)."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import statistics
import time
from pathlib import Path
from uuid import UUID

import mvp_support
import pytest
import support
from review_support import (
    decision_for,
    make_published_review_fixture,
    open_service,
    published_start_request,
)

from nemu_graph.domain.incremental_review import (
    PanelReviewTargetV1,
    PublishedBaselineV1,
    ReviewRenderOptionsV1,
)
from nemu_graph.domain.render_drafts import PanelRenderTargetV1
from nemu_graph.integrations.comfyui import endpoint_digest
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.settings import load_settings
from nemu_graph.transport.mvp_delivery import BuildOptions, build_project
from nemu_graph.transport.render_runtime import RenderStartOptions, render_start
from nemu_graph.transport.review_baseline import build_published_review_baseline
from nemu_graph.transport.review_stage_context import build_review_render_executor

pytestmark = pytest.mark.skipif(
    os.environ.get("NEMU_MVP_BASELINE") != "1",
    reason="set NEMU_MVP_BASELINE=1 to record observed MVP timings",
)

PROJECT_ID = UUID("14141414-1414-4141-8141-141414141414")
CHAPTER_ID = UUID("14141414-1414-4141-8141-141414141415")
RUN_ID = UUID("14141414-1414-4141-8141-141414141416")
REVIEW_RUN_ID = UUID("14141414-1414-4141-8141-141414141417")
REQUESTER_ID = UUID("14141414-1414-4141-8141-141414141418")
DECISION_ID = UUID("14141414-1414-4141-8141-141414141419")
ACTOR_ID = UUID("14141414-1414-4141-8141-141414141420")


def _measure(callable_) -> float:
    started = time.perf_counter()
    callable_()
    return (time.perf_counter() - started) * 1000.0


def _fixed_init(root: Path) -> dict[str, str]:
    return mvp_support.init_project(root, project_id=PROJECT_ID, chapter_id=CHAPTER_ID)


def _fixed_plan(root: Path, init: dict[str, str]):
    return mvp_support.plan_fixture(root, init, run_id=RUN_ID)


def _scenario(name: str, samples: list[float], *, dispatch_attempts: int = 0) -> dict[str, object]:
    return {
        "scenario": name,
        "median_ms": statistics.median(samples),
        "samples_ms": samples,
        "dispatch_attempts": dispatch_attempts,
    }


def _render_settings():
    return load_settings().model_copy(update={"render_backend": "comfyui"})


def _fake_render(root: Path, manifest_id: str, index: int) -> dict[str, object]:
    repository = StructuralExportRepository(Workspace(root))
    manifest = repository.read_manifest(manifest_id)
    layout = repository.read_page_layout(manifest_id, 1)
    panel_id = layout.panels[0].panel_id
    target = PanelRenderTargetV1(
        direction_id=manifest.direction_id,
        structural_manifest_id=manifest_id,
        page_number=1,
        panel_id=panel_id,
    )
    settings = _render_settings()
    backend = support.FakeRenderJobBackend(support.make_png(64, 64))
    backend.endpoint_digest = endpoint_digest(settings.comfyui_base_url)
    result = render_start(
        root,
        RenderStartOptions(
            draft_id=UUID(int=0x14141414000040008000000000000000 + index),
            target=target,
            recipe_id="baseline-v1",
            model="fixture.safetensors",
            model_version="baseline-1",
            seed=7,
            width=64,
            height=64,
        ),
        settings,
        backend=backend,
    )
    return {"state": result.job.state, "calls": dict(backend.calls)}


def _accepted_export_setup(tmp_path: Path):
    fixture = make_published_review_fixture(tmp_path)
    baseline = PublishedBaselineV1(
        direction_id=fixture.direction_id,
        layout_id=fixture.layout_id,
        export_id=fixture.export_id,
        preset="compact",
    )
    data = build_published_review_baseline(fixture.workspace.root, baseline)
    backend = support.FakeRenderJobBackend(support.make_png(64, 64))
    service, repository = open_service(
        fixture.workspace,
        render_policy="deferred",
        allow_fixture_render=False,
        render_executor=build_review_render_executor(fixture.workspace.root, backend=backend),
    )
    request = published_start_request(
        fixture,
        PanelReviewTargetV1(page_id=fixture.page_ids[1], panel_id=fixture.panel_ids[1]),
        run_id=REVIEW_RUN_ID,
        requester_id=REQUESTER_ID,
        render=ReviewRenderOptionsV1(
            recipe_id="baseline-v1",
            model="fixture.safetensors",
            model_version="baseline-1",
            seed=7,
            width=64,
            height=64,
        ),
    )
    waiting = service.start(request, data)
    assert waiting.render_requirement_id is not None
    candidate = service.complete_render(request.run_id, UUID(waiting.render_requirement_id))
    assert candidate.active_interrupt_id is not None
    accepted = service.decide(
        request.run_id,
        candidate.active_interrupt_id,
        decision_for(
            candidate,
            fixture.head,
            action="approve",
            parent=None,
            decision_id=DECISION_ID,
            actor_id=ACTOR_ID,
        ),
    )
    assert accepted.status == "completed"
    pointer = repository.accepted(fixture.chapter_id)
    assert pointer is not None
    return fixture, pointer


def test_mvp_baseline_is_reproducible(tmp_path: Path) -> None:
    init_samples: list[float] = []
    cold_samples: list[float] = []
    for index in range(5):
        root = tmp_path / f"init-{index}" / "project"
        init_samples.append(_measure(lambda root=root: _fixed_init(root)))
        cold_root = tmp_path / f"cold-{index}" / "project"
        cold_init = _fixed_init(cold_root)
        cold_samples.append(
            _measure(lambda root=cold_root, init=cold_init: _fixed_plan(root, init))
        )

    root = tmp_path / "main" / "project"
    init = _fixed_init(root)
    plan = _fixed_plan(root, init)
    assert plan.direction_id
    plan_usage = mvp_support.service_for(root).usage(RUN_ID)
    plan_dispatches = sum(stage.attempts_count for stage in plan_usage.stages)
    manifest_id = str(
        build_project(
            root,
            BuildOptions(mode="structural", direction_id=plan.direction_id),
        )["manifest_id"]
    )
    built = build_project(
        root,
        BuildOptions(mode="structural", direction_id=plan.direction_id),
    )
    assert built["manifest_id"] == manifest_id

    replay_samples = [_measure(lambda: _fixed_plan(root, init)) for _ in range(5)]
    build_samples = [
        _measure(
            lambda: build_project(
                root,
                BuildOptions(mode="structural", direction_id=plan.direction_id),
            )
        )
        for _ in range(5)
    ]
    export_samples = [
        _measure(lambda: mvp_support.export_base(root, manifest_id)) for _ in range(5)
    ]
    render_samples: list[float] = []
    render_calls: list[dict[str, object]] = []
    for index in range(5):
        started = time.perf_counter()
        render_calls.append(_fake_render(root, manifest_id, index))
        render_samples.append((time.perf_counter() - started) * 1000.0)

    accepted_root = tmp_path / "accepted" / "project"
    accepted_root.mkdir(parents=True)
    fixture, pointer = _accepted_export_setup(accepted_root)
    from nemu_graph.transport.mvp_delivery import export_accepted_pages

    accepted_samples = [
        _measure(
            lambda: export_accepted_pages(
                fixture.workspace.root,
                structural_manifest_id=fixture.layout_id,
                inputs_path="scripts/page-export.json",
                accepted_review_id=pointer.revision_id,
                accepted_manifest_sha256=pointer.manifest_digest,
                page_number=None,
            )
        )
        for _ in range(5)
    ]

    manifest = StructuralExportRepository(Workspace(root)).read_manifest(manifest_id)
    panel_count = sum(
        len(
            StructuralExportRepository(Workspace(root))
            .read_page_layout(manifest_id, page.page_number)
            .panels
        )
        for page in manifest.pages
    )
    payload = {
        "schema_version": 1,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "dependencies": {
            "langgraph": _version("langgraph"),
            "langgraph-checkpoint-sqlite": _version("langgraph-checkpoint-sqlite"),
            "pydantic": _version("pydantic"),
        },
        "fixture": "tests/fixtures/mvp-v1/chapter.md",
        "fixture_sha256": hashlib.sha256(mvp_support.CHAPTER.read_bytes()).hexdigest(),
        "preset": "manga",
        "backend": "fixture",
        "project_id": str(PROJECT_ID),
        "chapter_id": str(CHAPTER_ID),
        "run_id": str(RUN_ID),
        "direction_id": plan.direction_id,
        "page_count": len(manifest.pages),
        "panel_count": panel_count,
        "render_dispatches": render_calls,
        "scenarios": [
            _scenario("init", init_samples),
            _scenario("cold_plan", cold_samples, dispatch_attempts=plan_dispatches),
            _scenario("plan_replay", replay_samples),
            _scenario("structural_build", build_samples),
            _scenario("base_export", export_samples),
            _scenario(
                "fake_panel_render",
                render_samples,
                dispatch_attempts=sum(1 for call in render_calls if call["state"] == "published"),
            ),
            _scenario("accepted_panel_export", accepted_samples),
        ],
        "output_manifest_id": manifest_id,
    }
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    assert payload["page_count"] >= 2
    assert payload["panel_count"] >= 2
    assert all(bool(call["calls"]) for call in render_calls)


def _version(name: str) -> str:
    from importlib.metadata import version

    try:
        return version(name)
    except Exception:  # pragma: no cover - environment metadata is optional
        return "unknown"
