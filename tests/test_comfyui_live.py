"""One opt-in smoke against a compatible local ComfyUI instance."""

from __future__ import annotations

import os
from pathlib import Path
from uuid import UUID

import pytest
import support

from nemu_graph.domain.render_drafts import PanelRenderTargetV1
from nemu_graph.settings import load_settings
from nemu_graph.transport.render_runtime import RenderStartOptions, render_start
from nemu_graph.transport.workflow_runtime import export_structural_nemu, read_direction

pytestmark = pytest.mark.skipif(
    os.environ.get("NEMU_COMFYUI_LIVE") != "1",
    reason="set NEMU_COMFYUI_LIVE=1 to run the local ComfyUI smoke",
)


def test_live_baseline_workflow_publishes_a_traceable_png(tmp_path: Path) -> None:
    model = os.environ.get("NEMU_COMFYUI_LIVE_MODEL")
    if not model:
        pytest.fail("NEMU_COMFYUI_LIVE_MODEL must name an installed checkpoint")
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
    settings = load_settings()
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
    offline = load_settings().model_copy(update={"render_backend": "disabled"})
    replay = render_start(root, options, offline)
    assert replay.job.media_sha256 == result.job.media_sha256
