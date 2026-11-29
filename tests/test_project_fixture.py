"""Two-page v2 fixture and independent historical v1 workspace flows."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from pathlib import Path
from uuid import UUID

import pytest
from support import (
    PAGE_1,
    PAGE_2,
    PAGE_ARTIFACT_ID,
    PANEL_LEFT,
    PANEL_RIGHT,
    REVISION_2,
    REVISION_ID,
)

from nemu_graph.domain.assets import AssetManifest
from nemu_graph.domain.editor_map import EditorMap
from nemu_graph.domain.project import Project
from nemu_graph.domain.project_codec import decode_project
from nemu_graph.domain.revision_bundle import Revision
from nemu_graph.domain.revisions import ProjectDescriptor, RevisionManifest
from nemu_graph.domain.storyboard import Storyboard
from nemu_graph.domain.values import VersionRef
from nemu_graph.errors import InvalidDataError
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.visual_sources import load_visual_source
from nemu_graph.repositories.workspace import Workspace, encode_json
from nemu_graph.services.projects import inspect_project

FIXTURES_V2 = Path(__file__).resolve().parent / "fixtures" / "example-project-v2"
FIXTURES_V1 = Path(__file__).resolve().parent / "fixtures" / "example-project"
REVISION_3 = UUID("b0000000-0000-4000-8000-000000000003")
PAGE_ARTIFACT_2_ID = UUID("a0000000-0000-4000-8000-000000000005")


def _fixture_descriptor() -> ProjectDescriptor:
    return ProjectDescriptor.model_validate_json((FIXTURES_V2 / "project.json").read_text())


def _workspace(tmp_path: Path) -> Workspace:
    workspace = Workspace(tmp_path / "project")
    workspace.initialize(_fixture_descriptor())
    source_dir = FIXTURES_V2 / "visual-bible"
    for source in source_dir.glob("*.md"):
        shutil.copyfile(source, workspace.root / "visual-bible" / source.name)
    return workspace


def _storyboard_bytes() -> bytes:
    return (FIXTURES_V2 / "storyboard.json").read_bytes()


def _bind_assets(
    workspace: Workspace,
    artifacts: FilesystemArtifactStore,
    *,
    revision_id: UUID = REVISION_ID,
) -> AssetManifest:
    template = json.loads((FIXTURES_V2 / "assets.json").read_text(encoding="utf-8"))
    reference_blob = artifacts.put_catalog_blob(b"reference-sentinel", ".png")
    concept_blob = artifacts.put_catalog_blob(b"concept-sentinel", ".png")
    render_ref = artifacts.put("render", ".png", b"render-sentinel")
    ora_one = artifacts.put("layered", ".ora", b"ora-one-sentinel")
    ora_two = artifacts.put("layered", ".ora", b"ora-two-sentinel")

    character = load_visual_source(workspace, "visual-bible/character.md")
    location = load_visual_source(workspace, "visual-bible/location.md")
    style = load_visual_source(workspace, "visual-bible/style.md")

    template["revision_id"] = str(revision_id)
    template["sources"] = [
        character.source_record.model_dump(mode="json"),
        location.source_record.model_dump(mode="json"),
        style.source_record.model_dump(mode="json"),
    ]
    template["references"][0]["blob"] = reference_blob.model_dump(mode="json")
    template["concepts"][0]["blob"] = concept_blob.model_dump(mode="json")
    template["renders"][0]["artifact"] = render_ref.model_dump(mode="json")
    template["pages"][0]["artifact"] = ora_one.model_dump(mode="json")
    template["pages"][1]["artifact"] = ora_two.model_dump(mode="json")
    template["visual_bible"]["characters"][0] = character.record.model_dump(mode="json")
    template["visual_bible"]["locations"][0] = location.record.model_dump(mode="json")
    template["visual_bible"]["briefs"][1] = style.record.model_dump(mode="json")
    return AssetManifest.model_validate(template)


def _bind_editor(*, revision_id: UUID = REVISION_ID) -> EditorMap:
    template = json.loads((FIXTURES_V2 / "editor-map.json").read_text(encoding="utf-8"))
    template["revision_id"] = str(revision_id)
    return EditorMap.model_validate(template)


def _write_krita_sentinel(workspace: Workspace, data: bytes = b"artist-owned") -> Path:
    path = workspace.root / "krita" / "page-001.kra"
    path.write_bytes(data)
    return path


def _publish(
    store: SQLiteProjectStore,
    artifacts: FilesystemArtifactStore,
    project: Project,
    assets: AssetManifest,
    editor: EditorMap,
    revision_id: UUID,
    expected_head: UUID | None,
    *,
    origin: str = "artist",
) -> Revision:
    return store.project_revision_transaction(expected_head, artifacts).commit(
        revision_id,
        project,
        assets,
        editor,
        origin=origin,  # type: ignore[arg-type]
    )


def test_two_page_fixture_publishes_and_round_trips_byte_for_byte(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    artifacts = FilesystemArtifactStore(workspace)
    store = SQLiteProjectStore.open(workspace, artifacts)
    project = decode_project(_storyboard_bytes(), _fixture_descriptor())

    assert [page.id for page in project.chapters[0].pages] == [PAGE_1, PAGE_2]
    page_one = project.chapters[0].pages[0]
    assert [panel.id for panel in page_one.panels] == [PANEL_LEFT, PANEL_RIGHT]
    assert [panel.id for panel in page_one.panels_in_reading_order()] == [PANEL_RIGHT, PANEL_LEFT]
    assert page_one.panels[0].dialogue[0].text == "「待った？」"
    assert page_one.panels[0].sfx[0].text == "ザアア"
    assert page_one.panels[0].geometry is not None
    assert page_one.panels[0].geometry.z_index == 1

    assets = _bind_assets(workspace, artifacts)
    editor = _bind_editor()
    _write_krita_sentinel(workspace)

    revision = _publish(store, artifacts, project, assets, editor, REVISION_ID, None)
    assert revision.schema_version == 2

    directory = workspace.root / "storyboard" / "revisions" / str(REVISION_ID)
    raw = {
        name: (directory / name).read_bytes()
        for name in ("manifest.json", "storyboard.json", "assets.json", "editor-map.json")
    }
    reopened = SQLiteProjectStore.open_existing(workspace, artifacts)
    loaded = reopened.load_project_revision(REVISION_ID)

    assert loaded.project == project
    assert loaded.assets == assets
    assert loaded.editor_map == editor
    assert isinstance(loaded.manifest, Revision)
    assert loaded.manifest.storyboard_sha256 == hashlib.sha256(raw["storyboard.json"]).hexdigest()
    assert loaded.manifest.assets_sha256 == hashlib.sha256(raw["assets.json"]).hexdigest()
    assert loaded.manifest.editor_map_sha256 == hashlib.sha256(raw["editor-map.json"]).hexdigest()
    assert inspect_project(reopened).page_count == 2
    for name, data in raw.items():
        assert (directory / name).read_bytes() == data


def test_artist_source_edit_and_generated_refresh_preserve_working_bytes(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    artifacts = FilesystemArtifactStore(workspace)
    store = SQLiteProjectStore.open(workspace, artifacts)
    project = decode_project(_storyboard_bytes(), _fixture_descriptor())
    parent_assets = _bind_assets(workspace, artifacts)
    parent_editor = _bind_editor()
    sentinel = _write_krita_sentinel(workspace, b"original-artist-bytes")
    _publish(store, artifacts, project, parent_assets, parent_editor, REVISION_ID, None)

    character_path = workspace.root / "visual-bible" / "character.md"
    text = character_path.read_text(encoding="utf-8")
    character_path.write_text(
        text.replace('"version": 1', '"version": 2').replace(
            "雨に濡れた制服の学生。無口だが、目線で感情を示す。",
            "雨に濡れた制服の学生。今は少しだけ笑う。",
        ),
        encoding="utf-8",
    )
    updated = load_visual_source(workspace, "visual-bible/character.md")
    child_project = project.model_copy(update={"title": "雨の日の約束 (改訂)"})
    child_catalog = parent_assets.visual_bible.model_copy(
        update={"characters": (*parent_assets.visual_bible.characters, updated.record)}
    )
    child_assets = parent_assets.model_copy(
        update={
            "revision_id": REVISION_2,
            "sources": (*parent_assets.sources, updated.source_record),
            "visual_bible": child_catalog,
        }
    )
    child_editor = parent_editor.model_copy(update={"revision_id": REVISION_2})
    _publish(
        store,
        artifacts,
        child_project,
        child_assets,
        child_editor,
        REVISION_2,
        REVISION_ID,
    )

    original = store.load_project_revision(REVISION_ID)
    edited = store.load_project_revision(REVISION_2)
    assert original.assets.visual_bible.characters[0].version == 1
    assert original.assets.visual_bible.characters[0].description.endswith(
        "無口だが、目線で感情を示す。"
    )
    assert original.assets.sources[0].sha256 == parent_assets.sources[0].sha256
    assert edited.assets.visual_bible.characters[-1].version == 2
    assert edited.assets.visual_bible.characters[-1].description.endswith("今は少しだけ笑う。")

    new_ora = artifacts.put("layered", ".ora", b"new-generated-ora")
    page_one = child_assets.pages[0]
    refreshed_page = page_one.model_copy(update={"version": 2, "artifact": new_ora})
    refreshed_assets = child_assets.model_copy(
        update={
            "revision_id": REVISION_3,
            "pages": (child_assets.pages[0], refreshed_page, *child_assets.pages[1:]),
        }
    )
    page_one_map = child_editor.pages[0]
    assert page_one_map.ora is not None
    refreshed_editor = child_editor.model_copy(
        update={
            "revision_id": REVISION_3,
            "pages": (
                page_one_map.model_copy(
                    update={
                        "ora": page_one_map.ora.model_copy(
                            update={
                                "page_artifact": VersionRef(
                                    id=PAGE_ARTIFACT_ID,
                                    version=2,
                                )
                            }
                        )
                    }
                ),
                *child_editor.pages[1:],
            ),
        }
    )
    generated_project = child_project.model_copy(update={"title": "Generated refresh"})
    _publish(
        store,
        artifacts,
        generated_project,
        refreshed_assets,
        refreshed_editor,
        REVISION_3,
        REVISION_2,
        origin="generated",
    )

    assert sentinel.read_bytes() == b"original-artist-bytes"
    previous = store.load_project_revision(REVISION_2)
    refreshed = store.load_project_revision(REVISION_3)
    assert previous.editor_map.pages[0].working == refreshed.editor_map.pages[0].working
    assert any(page.id == PAGE_ARTIFACT_ID and page.version == 2 for page in refreshed.assets.pages)


@pytest.mark.parametrize(
    "case",
    [
        "beat",
        "character",
        "render_panel",
        "concept_brief",
        "page_target",
        "editor_panel",
        "ora_target",
    ],
)
def test_invalid_fixture_references_cannot_advance_head(tmp_path: Path, case: str) -> None:
    workspace = _workspace(tmp_path)
    artifacts = FilesystemArtifactStore(workspace)
    store = SQLiteProjectStore.open(workspace, artifacts)
    project = decode_project(_storyboard_bytes(), _fixture_descriptor())
    assets = _bind_assets(workspace, artifacts)
    editor = _bind_editor()
    _write_krita_sentinel(workspace)

    if case == "beat":
        project.chapters[0].pages[0].panels[0].beat_id = UUID(int=0)
    elif case == "character":
        project.chapters[0].pages[0].panels[0].dialogue[0].speaker_id = UUID(int=0)
    elif case == "render_panel":
        assets = assets.model_copy(
            update={"renders": (assets.renders[0].model_copy(update={"panel_id": UUID(int=0)}),)}
        )
    elif case == "concept_brief":
        assets = assets.model_copy(
            update={
                "concepts": (
                    assets.concepts[0].model_copy(
                        update={"brief": VersionRef(id=assets.concepts[0].brief.id, version=2)}
                    ),
                )
            }
        )
    elif case == "page_target":
        assets = assets.model_copy(
            update={
                "pages": (
                    assets.pages[0].model_copy(update={"page_id": PAGE_2}),
                    assets.pages[1],
                )
            }
        )
    elif case == "editor_panel":
        page = editor.pages[0]
        assert page.ora is not None
        editor = editor.model_copy(
            update={
                "pages": (
                    page.model_copy(
                        update={
                            "ora": page.ora.model_copy(
                                update={
                                    "layers": (
                                        page.ora.layers[0].model_copy(
                                            update={"panel_id": UUID(int=0)}
                                        ),
                                        *page.ora.layers[1:],
                                    )
                                }
                            )
                        }
                    ),
                    *editor.pages[1:],
                )
            }
        )
    else:
        page = editor.pages[0]
        assert page.ora is not None
        editor = editor.model_copy(
            update={
                "pages": (
                    page.model_copy(
                        update={
                            "ora": page.ora.model_copy(
                                update={
                                    "page_artifact": VersionRef(
                                        id=PAGE_ARTIFACT_2_ID,
                                        version=1,
                                    )
                                }
                            )
                        }
                    ),
                    *editor.pages[1:],
                )
            }
        )

    with pytest.raises(InvalidDataError):
        _publish(store, artifacts, project, assets, editor, REVISION_ID, None)
    assert store.head_revision_id() is None


def _historical_v1_state(workspace: Workspace) -> tuple[bytes, bytes, UUID]:
    descriptor = ProjectDescriptor.model_validate_json(
        (FIXTURES_V1 / "project.json").read_text(encoding="utf-8")
    )
    storyboard = Storyboard.model_validate_json(
        (FIXTURES_V1 / "storyboard.json").read_text(encoding="utf-8")
    )
    canonical = encode_json(storyboard)
    revision_id = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    revision_dir = workspace.root / "storyboard" / "revisions" / str(revision_id)
    revision_dir.mkdir(parents=True)
    manifest = RevisionManifest(
        schema_version=1,
        project_id=descriptor.project_id,
        revision_id=revision_id,
        parent_revision_id=None,
        storyboard_sha256=hashlib.sha256(canonical).hexdigest(),
        artifacts=[],
    )
    manifest_bytes = encode_json(manifest)
    (revision_dir / "manifest.json").write_bytes(manifest_bytes)
    (revision_dir / "storyboard.json").write_bytes(canonical)

    database = workspace.root / ".nemu" / "state.sqlite3"
    connection = sqlite3.connect(database, isolation_level=None)
    try:
        connection.execute("PRAGMA user_version = 1")
        connection.execute(
            "CREATE TABLE revision (revision_id TEXT NOT NULL PRIMARY KEY, "
            "parent_revision_id TEXT, FOREIGN KEY (parent_revision_id) REFERENCES revision(revision_id))"
        )
        connection.execute(
            "CREATE TABLE project (singleton INTEGER NOT NULL PRIMARY KEY CHECK (singleton = 1), "
            "project_id TEXT NOT NULL, head_revision_id TEXT, "
            "FOREIGN KEY (head_revision_id) REFERENCES revision(revision_id))"
        )
        connection.execute(
            "INSERT INTO project (singleton, project_id, head_revision_id) VALUES (1, ?, ?)",
            (str(descriptor.project_id), str(revision_id)),
        )
        connection.execute(
            "INSERT INTO revision (revision_id, parent_revision_id) VALUES (?, NULL)",
            (str(revision_id),),
        )
    finally:
        connection.close()
    return manifest_bytes, canonical, revision_id


def test_independent_historical_v1_state_normalizes_and_accepts_v2_child(
    tmp_path: Path,
) -> None:
    workspace = _workspace(tmp_path)
    manifest_bytes, storyboard_bytes, revision_id = _historical_v1_state(workspace)
    artifacts = FilesystemArtifactStore(workspace)
    store = SQLiteProjectStore.open(workspace, artifacts)

    legacy_manifest, legacy_storyboard = store.load_revision(revision_id)
    assert isinstance(legacy_manifest, RevisionManifest)
    assert legacy_storyboard.pages[0].panels[0].dialogue[0] == "「待った？」"
    normalized = store.load_project_revision(revision_id)
    assert normalized.project.chapters[0].title == "雨の日の約束"
    assert normalized.assets.references == ()

    child_assets = AssetManifest(
        schema_version=1,
        project_id=normalized.project.id,
        revision_id=REVISION_2,
    )
    child_editor = EditorMap(
        schema_version=1,
        project_id=normalized.project.id,
        revision_id=REVISION_2,
    )
    child = _publish(
        store,
        artifacts,
        normalized.project,
        child_assets,
        child_editor,
        REVISION_2,
        revision_id,
    )

    assert child.parent_revision_id == revision_id
    directory = workspace.root / "storyboard" / "revisions" / str(revision_id)
    assert (directory / "manifest.json").read_bytes() == manifest_bytes
    assert (directory / "storyboard.json").read_bytes() == storyboard_bytes
    assert str(store.load_revision(revision_id)[0].revision_id) == str(revision_id)

    connection = sqlite3.connect(workspace.root / ".nemu" / "state.sqlite3", isolation_level=None)
    try:
        assert int(connection.execute("PRAGMA user_version").fetchone()[0]) == 1
    finally:
        connection.close()


def test_fixture_supports_copy_without_binary_payloads(tmp_path: Path) -> None:
    target = tmp_path / "copied"
    shutil.copytree(FIXTURES_V2, target)
    payloads = [
        path
        for path in target.rglob("*")
        if path.is_file() and path.suffix in {".png", ".jpg", ".ora", ".kra"}
    ]

    assert payloads == []
