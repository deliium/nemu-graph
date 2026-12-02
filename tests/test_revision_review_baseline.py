"""Round-zero review baselines are derived from published artifacts."""

from __future__ import annotations

import json

import pytest
from review_support import make_published_review_fixture

from nemu_graph.domain.incremental_review import PublishedBaselineV1
from nemu_graph.errors import WorkflowConflictError
from nemu_graph.services.revision_dependencies import snapshot_from_payload
from nemu_graph.transport.review_baseline import build_published_review_baseline


def _baseline(fixture, **overrides) -> PublishedBaselineV1:
    values = {
        "direction_id": fixture.direction_id,
        "layout_id": fixture.layout_id,
        "export_id": fixture.export_id,
        "preset": "compact",
    }
    values.update(overrides)
    return PublishedBaselineV1(**values)


def test_baseline_is_derived_from_published_artifacts(tmp_path) -> None:
    fixture = make_published_review_fixture(tmp_path)
    data = build_published_review_baseline(
        fixture.workspace.root, _baseline(fixture)
    )
    snapshot = snapshot_from_payload(json.loads(data))
    assert snapshot.project_id == fixture.workspace.descriptor().project_id
    assert snapshot.chapter_id == fixture.chapter_id
    assert snapshot.creative_head == fixture.head
    assert tuple(page.page_id for page in snapshot.pages) == tuple(
        str(page_id) for page_id in fixture.page_ids
    )
    assert {
        panel.panel_id
        for page in snapshot.pages
        for panel in page.panels
    } == {str(panel_id) for panel_id in fixture.panel_ids}
    assert tuple(scene.scene_id for scene in snapshot.scenes) == fixture.scene_ids
    assert f"direction:{fixture.direction_id}" in snapshot.pins
    assert f"structural:{fixture.layout_id}" in snapshot.pins
    assert f"export:{fixture.export_id}" in snapshot.pins
    # The fixture export is an explicit art-free baseline: no selected drafts
    # exist, so generation digests stay typed-absent instead of being invented.
    assert all(
        panel.generation_digest is None
        for page in snapshot.pages
        for panel in page.panels
    )


def test_baseline_rejects_a_foreign_layout(tmp_path) -> None:
    fixture = make_published_review_fixture(tmp_path)
    with pytest.raises(WorkflowConflictError):
        build_published_review_baseline(
            fixture.workspace.root, _baseline(fixture, layout_id="f" * 64)
        )
