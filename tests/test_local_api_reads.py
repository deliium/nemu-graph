"""Verified read projections for the local editor API."""

from __future__ import annotations

import hashlib
from pathlib import Path
from uuid import UUID

import pytest
from local_api_support import publish_api_fixture

from nemu_graph.errors import NotFoundError
from nemu_graph.transport.local_api_reads import LocalApiReads


def test_pages_panels_and_verified_media(tmp_path: Path) -> None:
    fixture = publish_api_fixture(tmp_path)
    reads = LocalApiReads.open(fixture.workspace.root, bindings_path=fixture.bindings_path)

    pages = reads.pages(fixture.revision_id)
    assert len(pages.pages) >= 1
    assert pages.next_cursor is None
    bound = [page for page in pages.pages if page.bound]
    assert [page.page_id for page in bound] == [fixture.creative_page_id]
    assert bound[0].structural_page_id == fixture.structural_page_id
    assert bound[0].bindings_digest is not None

    panels = reads.panels(fixture.revision_id, fixture.creative_page_id)
    assert [panel.panel_id for panel in panels.panels] == [fixture.creative_panel_id]
    assert panels.panels[0].structural_panel_id == fixture.structural_panel_id
    assert panels.panels[0].bound is True

    bible = reads.visual_bible(fixture.revision_id)
    assert bible.entries
    assert bible.entries[0].status == "approved"
    assert bible.entries[0].approval_id is not None
    # Fixture catalog blobs may be sentinels, so unreadable media is omitted
    # rather than advertised as a downloadable sheet.
    assert all(sheet.media_type == "image/png" for entry in bible.entries for sheet in entry.sheets)

    artifacts = reads.layered_artifacts(fixture.revision_id)
    assert artifacts
    content, layered_type = reads.layered_artifact(fixture.revision_id, artifacts[0].artifact_id)
    assert layered_type == artifacts[0].media_type
    assert len(content) == artifacts[0].size_bytes
    assert hashlib.sha256(content).hexdigest() == artifacts[0].sha256


def test_missing_page_and_media_are_not_found(tmp_path: Path) -> None:
    fixture = publish_api_fixture(tmp_path)
    reads = LocalApiReads.open(fixture.workspace.root, bindings_path=fixture.bindings_path)
    with pytest.raises(NotFoundError):
        reads.page(
            fixture.revision_id,
            UUID("00000000-0000-4000-8000-000000000000"),
        )
    with pytest.raises(NotFoundError):
        reads.visual_bible_media(fixture.revision_id, fixture.project_id)
