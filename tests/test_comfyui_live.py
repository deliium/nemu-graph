"""One opt-in smoke against a compatible local ComfyUI instance."""

from __future__ import annotations

import os
from pathlib import Path
from uuid import UUID

import httpx
import pytest
import support

from nemu_graph.domain.render_drafts import PanelRenderTargetV1
from nemu_graph.errors import WorkflowConflictError
from nemu_graph.settings import load_settings
from nemu_graph.transport.render_runtime import (
    RenderStartOptions,
    render_media,
    render_start,
)
from nemu_graph.transport.workflow_runtime import export_structural_nemu, read_direction

pytestmark = pytest.mark.skipif(
    os.environ.get("NEMU_COMFYUI_LIVE") != "1",
    reason="set NEMU_COMFYUI_LIVE=1 to run the local ComfyUI smoke",
)


def test_live_baseline_workflow_publishes_once_and_replays_locally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = os.environ.get("NEMU_COMFYUI_LIVE_MODEL")
    if not model:
        pytest.fail("NEMU_COMFYUI_LIVE_MODEL must name an installed checkpoint")
    settings = load_settings()
    if settings.render_backend != "comfyui":
        pytest.fail("NEMU_RENDER_BACKEND=comfyui is required for the live smoke")

    requests: list[httpx.Request] = []
    real_client = httpx.AsyncClient

    def _hook(request: httpx.Request) -> None:
        requests.append(request)

    class _ObservedClient(real_client):  # type: ignore[misc, valid-type]
        def __init__(self, *args: object, **kwargs: object) -> None:
            hooks = dict(kwargs.pop("event_hooks", {}) or {})
            hook_list = list(hooks.get("request", []))
            hook_list.append(_hook)
            hooks["request"] = hook_list
            kwargs["event_hooks"] = hooks
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _ObservedClient)

    ctx = support.publish_structural_direction_fixture(tmp_path, "chapter-story-plan-sfx.md")
    root = ctx["workspace"].root
    exported = export_structural_nemu(root, direction_id=ctx["direction_id"], preset="manga")
    page = read_direction(root, direction_id=ctx["direction_id"], page=1).page
    assert page is not None
    panel = page.panels[0]
    target = PanelRenderTargetV1(
        direction_id=ctx["direction_id"],
        structural_manifest_id=exported.manifest_id,
        page_number=1,
        panel_id=panel.id,
    )
    draft_id = UUID("99999999-aaaa-4aaa-8aaa-999999999999")
    options = RenderStartOptions(
        draft_id=draft_id,
        target=target,
        recipe_id="baseline-v1",
        model=model,
        model_version="live-smoke",
        seed=4242,
        width=512,
        height=512,
    )
    result = render_start(root, options, settings)
    assert result.job.state == "published"
    assert result.manifest is not None
    assert result.manifest.media_id == result.job.media_sha256
    submits = [
        item for item in requests if item.method == "POST" and item.url.path.endswith("/prompt")
    ]
    assert len(submits) == 1
    prompt_id = result.job.prompt_id
    media = render_media(root, draft_id, str(result.job.media_sha256))
    assert media.startswith(b"\x89PNG\r\n\x1a\n")

    requests.clear()
    offline = settings.model_copy(update={"render_backend": "disabled"})
    replay = render_start(root, options, offline)
    assert replay.job.state == "published"
    assert replay.job.media_sha256 == result.job.media_sha256
    assert render_media(root, draft_id, str(result.job.media_sha256)) == media
    assert requests == []
    assert replay.job.prompt_id == prompt_id

    changed = RenderStartOptions(
        draft_id=draft_id,
        target=target,
        recipe_id="baseline-v1",
        model=model,
        model_version="live-smoke",
        seed=4243,
        width=512,
        height=512,
    )
    with pytest.raises(WorkflowConflictError):
        render_start(root, changed, offline)
    assert requests == []
