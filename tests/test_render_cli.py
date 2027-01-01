"""End-to-end render commands with the injected fake backend."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid5

import httpx
import pytest
import support
from test_concept_planning import evidence as evidence  # noqa: F401
from test_concept_storage import _publish

from nemu_graph.cli import main
from nemu_graph.domain.render_drafts import (
    ConceptRenderSourceV1,
    ConceptRenderTargetV1,
    PanelRenderTargetV1,
)
from nemu_graph.errors import NotFoundError, RenderUnavailableError, WorkflowConflictError
from nemu_graph.integrations.comfyui import endpoint_digest
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.settings import load_settings
from nemu_graph.transport.render_runtime import (
    RenderStartOptions,
    read_planned_concept_brief,
    render_cancel,
    render_media,
    render_resume,
    render_start,
    render_status,
)
from nemu_graph.transport.workflow_runtime import (
    export_structural_nemu,
    read_direction,
)


def _settings(**updates):
    values = {"render_backend": "comfyui"}
    values.update(updates)
    return load_settings().model_copy(update=values)


def _fake(png: bytes, observations=("queued", "running", "output_ready"), ack=True):
    backend = support.FakeRenderJobBackend(png, observations=tuple(observations), cancel_ack=ack)
    backend.endpoint_digest = endpoint_digest(_settings().comfyui_base_url)
    return backend


@pytest.fixture(scope="module")
def panel_source(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("render-cli")
    ctx = support.publish_structural_direction_fixture(tmp_path, "chapter-story-plan-sfx.md")
    root = ctx["workspace"].root
    exported = export_structural_nemu(root, direction_id=ctx["direction_id"], preset="manga")
    page = read_direction(root, direction_id=ctx["direction_id"], page=3).page
    assert page is not None
    return {
        "ctx": ctx,
        "root": root,
        "exported": exported,
        "panel": page.panels[0],
        "page": page,
    }


def _panel_options(source, draft_id: UUID, seed: int = 7, parent: UUID | None = None):
    target = PanelRenderTargetV1(
        direction_id=source["ctx"]["direction_id"],
        structural_manifest_id=source["exported"].manifest_id,
        page_number=3,
        panel_id=source["panel"].id,
    )
    return RenderStartOptions(
        draft_id=draft_id,
        target=target,
        recipe_id="baseline-v1",
        model="model.safetensors",
        model_version="operator-1",
        seed=seed,
        width=64,
        height=64,
        parent_draft_id=parent,
    )


def _tree_digest(root: Path, relative: str) -> dict[str, str]:
    base = root / relative
    return {
        path.relative_to(base).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(base.rglob("*"))
        if path.is_file()
    }


def test_panel_render_publishes_a_verified_immutable_draft(panel_source) -> None:
    root = panel_source["root"]
    before_svg = _tree_digest(root, "pages/exported")
    before_dialogue = _tree_digest(root, "scripts")
    draft_id = UUID("11111111-aaaa-4aaa-8aaa-111111111111")
    backend = _fake(support.make_png(64, 64))
    result = render_start(
        root, _panel_options(panel_source, draft_id), _settings(), backend=backend
    )
    assert result.job.state == "published"
    assert result.manifest is not None
    assert result.manifest.panel_art_frame is not None
    assert backend.calls == {
        "preflight": 1,
        "submit": 1,
        "observe": 3,
        "fetch_output": 1,
    }
    assert render_status(root, draft_id).state == "published"
    media = render_media(root, draft_id, result.job.media_sha256 or "")
    assert media.startswith(b"\x89PNG")
    assert _tree_digest(root, "pages/exported") == before_svg
    assert _tree_digest(root, "scripts") == before_dialogue


def test_manga_storyboard_recipe_uses_the_existing_publish_flow(panel_source) -> None:
    root = panel_source["root"]
    draft_id = UUID("11111111-aaaa-4aaa-8aaa-111111111140")
    options = replace(
        _panel_options(panel_source, draft_id),
        recipe_id="manga-storyboard-v1",
    )
    backend = _fake(support.make_png(64, 64))
    result = render_start(root, options, _settings(), backend=backend)
    assert result.job.state == "published"
    assert result.manifest is not None
    assert result.job.parameters.recipe_id == "manga-storyboard-v1"
    prepared = backend.preflight_inputs[0]
    assert prepared.parameters.recipe_id == "manga-storyboard-v1"
    assert prepared.parameters.model == "model.safetensors"
    assert "monochrome manga" in prepared.positive
    assert "photorealistic" in prepared.negative
    assert backend.calls == {
        "preflight": 1,
        "submit": 1,
        "observe": 3,
        "fetch_output": 1,
    }


def test_completed_replay_needs_no_live_backend_or_settings(panel_source) -> None:
    root = panel_source["root"]
    draft_id = UUID("11111111-aaaa-4aaa-8aaa-111111111112")
    backend = _fake(support.make_png(64, 64))
    first = render_start(root, _panel_options(panel_source, draft_id), _settings(), backend=backend)
    calls = dict(backend.calls)
    replay = render_start(
        root,
        _panel_options(panel_source, draft_id),
        _settings(render_backend="disabled"),
    )
    assert replay.job.state == "published"
    assert replay.manifest is not None
    assert backend.calls == calls
    assert first.job.media_sha256 == replay.job.media_sha256


def test_duplicate_start_with_changed_selectors_conflicts(panel_source) -> None:
    root = panel_source["root"]
    draft_id = UUID("11111111-aaaa-4aaa-8aaa-111111111118")
    first = render_start(
        root,
        _panel_options(panel_source, draft_id, seed=7),
        _settings(),
        backend=_fake(support.make_png(64, 64)),
    )
    assert first.job.state == "published"
    with pytest.raises(WorkflowConflictError):
        render_start(
            root,
            _panel_options(panel_source, draft_id, seed=8),
            _settings(),
            backend=_fake(support.make_png(64, 64)),
        )


def test_cli_completed_replay_ignores_invalid_live_settings(
    panel_source, monkeypatch, capsys
) -> None:
    root = panel_source["root"]
    draft_id = UUID("11111111-aaaa-4aaa-8aaa-111111111119")
    published = render_start(
        root,
        _panel_options(panel_source, draft_id, seed=7),
        _settings(),
        backend=_fake(support.make_png(64, 64)),
    )
    assert published.job.state == "published"
    monkeypatch.setenv("NEMU_COMFYUI_BASE_URL", "not-a-loopback-url")
    code = main(
        [
            "render",
            "panel",
            "--project-root",
            str(root),
            "--draft-id",
            str(draft_id),
            "--direction-id",
            panel_source["ctx"]["direction_id"],
            "--structural-manifest-id",
            panel_source["exported"].manifest_id,
            "--page",
            "3",
            "--panel-id",
            str(panel_source["panel"].id),
            "--model",
            "model.safetensors",
            "--model-version",
            "operator-1",
            "--seed",
            "7",
            "--width",
            "64",
            "--height",
            "64",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["state"] == "published"
    assert payload["media_id"] == published.job.media_sha256


def test_local_cancel_before_dispatch_needs_no_live_settings(panel_source) -> None:
    root = panel_source["root"]
    draft_id = UUID("11111111-aaaa-4aaa-8aaa-111111111120")

    class UnavailableBackend(support.FakeRenderJobBackend):
        async def preflight(self, prepared, recipe, prompt_id):
            raise RenderUnavailableError()

    with pytest.raises(RenderUnavailableError):
        render_start(
            root,
            _panel_options(panel_source, draft_id),
            _settings(),
            backend=UnavailableBackend(support.make_png(64, 64)),
        )
    cancelled = render_cancel(root, draft_id)
    assert cancelled.state == "cancelled"
    assert cancelled.cancel_requested is True


def test_start_deadline_bounds_slow_preflight(panel_source) -> None:
    root = panel_source["root"]
    draft_id = UUID("11111111-aaaa-4aaa-8aaa-111111111121")

    class SlowBackend(support.FakeRenderJobBackend):
        async def preflight(self, prepared, recipe, prompt_id):
            await asyncio.sleep(1)
            return await super().preflight(prepared, recipe, prompt_id)

    settings = _settings(render_total_wait_seconds=0.01)
    started = time.monotonic()
    result = render_start(
        root,
        _panel_options(panel_source, draft_id),
        settings,
        backend=SlowBackend(support.make_png(64, 64)),
    )
    elapsed = time.monotonic() - started
    assert elapsed < 0.5
    assert result.job.state == "prepared"
    assert result.job.last_code == "render_unresolved"


def test_single_target_regeneration_submits_once_and_preserves_siblings(
    panel_source,
) -> None:
    root = panel_source["root"]
    parent_id = UUID("11111111-aaaa-4aaa-8aaa-111111111113")
    parent = render_start(
        root,
        _panel_options(panel_source, parent_id),
        _settings(),
        backend=_fake(support.make_png(64, 64)),
    )
    assert parent.job.state == "published"
    parent_hash = parent.job.media_sha256
    assert parent_hash is not None
    parent_media = render_media(root, parent_id, parent_hash)

    child_id = UUID("11111111-aaaa-4aaa-8aaa-111111111114")
    child_backend = _fake(support.make_png(64, 64))
    child = render_start(
        root,
        _panel_options(panel_source, child_id, seed=99, parent=parent_id),
        _settings(),
        backend=child_backend,
    )
    assert child.job.state == "published"
    assert len(child_backend.submitted) == 1
    assert child.job.parent_draft_id == parent_id
    assert render_media(root, parent_id, parent_hash) == parent_media
    assert parent.job.manifest_id == render_status(root, parent_id).manifest_id


def test_cancel_keeps_intent_and_acknowledgement_distinct(panel_source) -> None:
    root = panel_source["root"]
    draft_id = UUID("11111111-aaaa-4aaa-8aaa-111111111115")
    backend = _fake(support.make_png(64, 64), observations=("running",) * 4)
    settings = _settings(render_total_wait_seconds=0.005, render_poll_interval_seconds=0.001)
    result = render_start(root, _panel_options(panel_source, draft_id), settings, backend=backend)
    assert result.job.state == "running"
    cancelled_backend = _fake(support.make_png(64, 64), observations=("unknown",))
    cancelled_backend.endpoint_digest = backend.endpoint_digest
    cancelled = render_cancel(root, draft_id, settings, backend=cancelled_backend)
    assert cancelled.cancel_requested is True
    assert cancelled.cancel_acknowledged is True
    assert cancelled.state == "running"
    assert cancelled_backend.cancelled


def test_lost_cancel_ack_keeps_intent_pending(panel_source) -> None:
    root = panel_source["root"]
    draft_id = UUID("11111111-aaaa-4aaa-8aaa-111111111122")
    settings = _settings(render_total_wait_seconds=0.005, render_poll_interval_seconds=0.001)
    result = render_start(
        root,
        _panel_options(panel_source, draft_id),
        settings,
        backend=_fake(support.make_png(64, 64), observations=("running",) * 4),
    )
    assert result.job.state == "running"
    lost = _fake(support.make_png(64, 64), observations=("unknown",), ack=False)
    lost.endpoint_digest = endpoint_digest(settings.comfyui_base_url)
    cancelled = render_cancel(root, draft_id, settings, backend=lost)
    assert cancelled.cancel_requested is True
    assert cancelled.cancel_acknowledged is False
    assert cancelled.state == "running"


def test_planned_brief_cli_lookup_and_candidate_rejection(evidence, capsys) -> None:
    request, candidate_round, *_ = _publish(evidence)
    root = evidence[0].root
    lookup = read_planned_concept_brief(root, run_id=request.run_id, round=0)
    assert lookup.package_id != candidate_round.package_id

    code = main(
        [
            "workflow",
            "concept-brief",
            "--project-root",
            str(root),
            str(request.run_id),
            "--round",
            "0",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["package_id"] == lookup.package_id
    assert payload["brief_id"] == str(lookup.brief_id)

    sheet = lookup.sheet_kinds[0]
    target = ConceptRenderTargetV1(
        source=ConceptRenderSourceV1(
            concept_run_id=request.run_id,
            round=0,
            planned_brief_package_id=lookup.package_id,
        ),
        brief_id=lookup.brief_id,
        brief_version=lookup.brief_version,
        sheet=sheet,
    )
    options = RenderStartOptions(
        draft_id=UUID("33333333-aaaa-4aaa-8aaa-333333333333"),
        target=target,
        recipe_id="baseline-v1",
        model="model.safetensors",
        model_version="operator-1",
        seed=3,
        width=64,
        height=64,
    )
    result = render_start(root, options, _settings(), backend=_fake(support.make_png(64, 64)))
    assert result.job.state == "published"

    bad_target = target.model_copy(
        update={
            "source": target.source.model_copy(
                update={"planned_brief_package_id": candidate_round.package_id}
            )
        }
    )
    bad_options = replace(
        options,
        draft_id=UUID("33333333-aaaa-4aaa-8aaa-333333333334"),
        target=bad_target,
    )
    with pytest.raises(WorkflowConflictError):
        render_start(
            root,
            bad_options,
            _settings(),
            backend=_fake(support.make_png(64, 64)),
        )


def test_concept_render_uses_the_published_brief_catalog(tmp_path: Path) -> None:
    workspace, revision_id = support.publish_example_project(tmp_path)
    target = ConceptRenderTargetV1(
        source=ConceptRenderSourceV1(visual_revision_id=revision_id),
        brief_id=support.BRIEF_ID,
        brief_version=1,
        sheet="general",
    )
    options = RenderStartOptions(
        draft_id=UUID("22222222-aaaa-4aaa-8aaa-222222222222"),
        target=target,
        recipe_id="baseline-v1",
        model="model.safetensors",
        model_version="operator-1",
        seed=3,
        width=64,
        height=64,
    )
    backend = _fake(support.make_png(64, 64))
    result = render_start(workspace.root, options, _settings(), backend=backend)
    assert result.job.state == "published"
    assert result.manifest is not None
    assert result.manifest.brief_id == support.BRIEF_ID
    assert result.manifest.references


def test_disabled_new_render_points_to_structural_fallback(panel_source) -> None:
    draft_id = UUID("11111111-aaaa-4aaa-8aaa-111111111116")
    with pytest.raises(RenderUnavailableError):
        render_start(
            panel_source["root"],
            _panel_options(panel_source, draft_id),
            _settings(render_backend="disabled"),
        )
    with pytest.raises(NotFoundError):
        render_status(panel_source["root"], draft_id)


def test_structural_fallback_still_exports_offline(panel_source) -> None:
    again = export_structural_nemu(
        panel_source["root"],
        direction_id=panel_source["ctx"]["direction_id"],
        preset="manga",
    )
    assert again.manifest_id == panel_source["exported"].manifest_id
    assert Workspace(panel_source["root"]).descriptor().project_id


def test_uncertain_submit_is_never_resent_on_resume(panel_source) -> None:
    root = panel_source["root"]
    draft_id = UUID("11111111-aaaa-4aaa-8aaa-111111111117")
    settings = _settings(render_total_wait_seconds=0.005, render_poll_interval_seconds=0.001)
    backend = _fake(support.make_png(64, 64), observations=("unknown",) * 3, ack=True)
    backend.submit_uncertain = True
    first = render_start(root, _panel_options(panel_source, draft_id), settings, backend=backend)
    assert first.job.state == "dispatching"
    assert first.job.last_code == "render_unresolved"
    assert backend.calls["submit"] == 1
    resumed_backend = _fake(support.make_png(64, 64), observations=("unknown",) * 3)
    resumed_backend.endpoint_digest = backend.endpoint_digest
    second = render_resume(root, draft_id, settings, backend=resumed_backend)
    assert second.job.state == "dispatching"
    assert resumed_backend.calls.get("submit", 0) == 0
    assert resumed_backend.calls.get("preflight", 0) == 0


def test_built_client_dispatches_and_closes_on_one_event_loop(panel_source, monkeypatch) -> None:
    from test_comfyui_backend import Server

    draft_id = UUID("11111111-aaaa-4aaa-8aaa-111111111130")
    namespace = UUID("6f9619ff-8b86-d011-b42d-00cf4fc964ff")
    prompt_id = uuid5(namespace, f"nemu-render-prompt:{draft_id}")
    server = Server()
    server.version = "0.15.0"
    server.history = {
        "status": {"status_str": "success", "completed": True},
        "outputs": {
            "7": {
                "images": [
                    {
                        "filename": f"{prompt_id}_00001_.png",
                        "subfolder": "nemu",
                        "type": "output",
                    }
                ]
            }
        },
    }
    transport = httpx.MockTransport(server.handler)
    loops: dict[str, int] = {}
    real_client = httpx.AsyncClient

    class RecordingClient(real_client):  # type: ignore[misc, valid-type]
        async def get(self, *args: object, **kwargs: object) -> httpx.Response:
            loops.setdefault("dispatch", id(asyncio.get_running_loop()))
            return await super().get(*args, **kwargs)

        async def post(self, *args: object, **kwargs: object) -> httpx.Response:
            loops.setdefault("dispatch", id(asyncio.get_running_loop()))
            return await super().post(*args, **kwargs)

        async def aclose(self) -> None:
            loops["cleanup"] = id(asyncio.get_running_loop())
            await super().aclose()

    def factory(*args: object, **kwargs: object) -> RecordingClient:
        kwargs["transport"] = transport
        return RecordingClient(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    result = render_start(panel_source["root"], _panel_options(panel_source, draft_id), _settings())

    assert result.job.state == "published"
    assert loops["dispatch"] == loops["cleanup"]


def test_client_cleanup_error_does_not_mask_the_original_failure(panel_source, monkeypatch) -> None:
    from test_comfyui_backend import Server

    draft_id = UUID("11111111-aaaa-4aaa-8aaa-111111111131")
    server = Server()
    server.version = "9.9.9"
    transport = httpx.MockTransport(server.handler)
    real_client = httpx.AsyncClient

    class FailingCloseClient(real_client):  # type: ignore[misc, valid-type]
        async def aclose(self) -> None:
            raise RuntimeError("cleanup must not escape")

    def factory(*args: object, **kwargs: object) -> FailingCloseClient:
        kwargs["transport"] = transport
        return FailingCloseClient(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    with pytest.raises(RenderUnavailableError) as caught:
        render_start(panel_source["root"], _panel_options(panel_source, draft_id), _settings())

    assert "cleanup must not escape" not in str(caught.value)


def test_concept_regeneration_uses_a_new_draft(tmp_path: Path) -> None:
    workspace, revision_id = support.publish_example_project(tmp_path)
    target = ConceptRenderTargetV1(
        source=ConceptRenderSourceV1(visual_revision_id=revision_id),
        brief_id=support.BRIEF_ID,
        brief_version=1,
        sheet="general",
    )

    def options(draft_id: UUID, parent: UUID | None) -> RenderStartOptions:
        return RenderStartOptions(
            draft_id=draft_id,
            target=target,
            recipe_id="baseline-v1",
            model="model.safetensors",
            model_version="operator-1",
            seed=5,
            width=64,
            height=64,
            parent_draft_id=parent,
        )

    parent_id = UUID("22222222-aaaa-4aaa-8aaa-222222222221")
    parent = render_start(
        workspace.root,
        options(parent_id, None),
        _settings(),
        backend=_fake(support.make_png(64, 64)),
    )
    child_id = UUID("22222222-aaaa-4aaa-8aaa-222222222222")
    child_backend = _fake(support.make_png(64, 64))
    child = render_start(
        workspace.root,
        options(child_id, parent_id),
        _settings(),
        backend=child_backend,
    )
    assert parent.job.state == "published"
    assert child.job.state == "published"
    assert child.job.parent_draft_id == parent_id
    assert len(child_backend.submitted) == 1
    assert child.job.media_sha256 == parent.job.media_sha256
    assert child.job.draft_id != parent.job.draft_id
