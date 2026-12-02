"""Shared local API fixtures built from the real structural workflow."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import support

from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.structural_exports import StructuralExportRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.transport.workflow_runtime import export_structural_nemu


@dataclass(frozen=True)
class ApiFixture:
    workspace: Workspace
    revision_id: UUID
    project_id: UUID
    chapter_id: UUID
    creative_page_id: UUID
    structural_page_id: UUID
    creative_panel_id: UUID
    structural_panel_id: UUID
    structural_manifest_id: str
    bindings_path: str


def publish_api_fixture(tmp_path: Path, fixture: str = "chapter-story-plan-sfx.md") -> ApiFixture:
    ctx = support.publish_structural_direction_fixture(tmp_path, fixture)
    workspace: Workspace = ctx["workspace"]
    structural = export_structural_nemu(
        workspace.root, direction_id=ctx["direction_id"], preset="compact"
    )
    store = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
    revision = store.load_project_revision(ctx["revision"].manifest.revision_id)
    structural_repository = StructuralExportRepository(workspace)
    manifest = structural_repository.read_manifest(structural.manifest_id)
    support.write_page_export_request(workspace, font=True)

    selected = None
    for chapter in revision.project.chapters:
        for page in chapter.pages:
            for reference in manifest.pages:
                layout = structural_repository.read_page_layout(
                    structural.manifest_id, reference.page_number
                )
                if len(layout.panels) == len(page.panels) and len(page.panels) >= 1:
                    selected = (chapter, page, layout)
                    break
            if selected is not None:
                break
        if selected is not None:
            break
    if selected is None:
        raise AssertionError("fixture has no page with a matching structural panel count")
    chapter, page, layout = selected
    bindings = {
        "schema_version": 1,
        "project_id": str(revision.project.id),
        "creative_revision_id": str(revision.manifest.revision_id),
        "chapters": [
            {
                "chapter_id": str(chapter.id),
                "structural_manifest_id": structural.manifest_id,
                "pages": [
                    {
                        "creative_page_id": str(page.id),
                        "structural_page_id": str(layout.page_id),
                        "panels": [
                            {
                                "creative_panel_id": str(panel.id),
                                "structural_panel_id": str(layout_panel.panel_id),
                            }
                            for panel, layout_panel in zip(page.panels, layout.panels, strict=True)
                        ],
                    }
                ],
            }
        ],
        "render_preset": {
            "id": "api-preset",
            "recipe_id": "baseline-v1",
            "model": "fixture",
            "model_version": "v1",
            "width": 64,
            "height": 64,
            "seed": 7,
        },
        "export_preset": {"id": "api-export", "inputs_path": "scripts/page-export.json"},
    }
    bindings_path = "editor-bindings.json"
    (workspace.root / bindings_path).write_text(
        json.dumps(bindings, ensure_ascii=False), encoding="utf-8"
    )
    return ApiFixture(
        workspace=workspace,
        revision_id=revision.manifest.revision_id,
        project_id=revision.project.id,
        chapter_id=chapter.id,
        creative_page_id=page.id,
        structural_page_id=layout.page_id,
        creative_panel_id=page.panels[0].id,
        structural_panel_id=layout.panels[0].panel_id,
        structural_manifest_id=structural.manifest_id,
        bindings_path=bindings_path,
    )


def auth_headers(token: str, port: int = 8765) -> list[tuple[str, str]]:
    return [
        ("Host", f"127.0.0.1:{port}"),
        ("Authorization", f"Bearer {token}"),
    ]


__all__ = ["ApiFixture", "auth_headers", "publish_api_fixture"]
