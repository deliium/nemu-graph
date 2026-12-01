"""End-to-end v2 publication, compatibility, and failure-path tests."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from uuid import UUID

import pytest
from support import (
    CHARACTER_ID,
    PAGE_1,
    PAGE_ARTIFACT_ID,
    PANEL_LEFT,
    PANEL_PAGE_2,
    REVISION_2,
    REVISION_ID,
    asset_manifest,
    concept_asset,
    descriptor,
    render_artifact,
    source,
    two_page_project,
    visual_bible_catalog,
)

import nemu_graph.repositories.sqlite as sqlite_module
from nemu_graph.domain.assets import AssetManifest, CatalogBlobRef
from nemu_graph.domain.editor_map import (
    EditorMap,
    LayerBinding,
    OraLink,
    PageEditorMapping,
    WorkingDocument,
)
from nemu_graph.domain.project import Project
from nemu_graph.domain.revision_bundle import (
    PageReviewTarget,
    ReviewDecision,
    Revision,
)
from nemu_graph.domain.revisions import ArtifactRef, RevisionManifest
from nemu_graph.domain.storyboard import Storyboard
from nemu_graph.domain.values import VersionRef
from nemu_graph.domain.visual_bible import Character, Prop
from nemu_graph.errors import (
    InvalidDataError,
    NotFoundError,
    RevisionConflictError,
    StorageError,
)
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.visual_sources import load_visual_source
from nemu_graph.repositories.workspace import Workspace, encode_json
from nemu_graph.services.projects import inspect_project

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "example-project"
REVISION_3 = UUID("b0000000-0000-4000-8000-000000000003")
REVISION_4 = UUID("b0000000-0000-4000-8000-000000000004")
REVIEWER = UUID("c0000000-0000-4000-8000-000000000001")
REVIEW_ID = UUID("c0000000-0000-4000-8000-000000000002")
TAG_GROUP = UUID("d0000000-0000-4000-8000-000000000001")
TAG_LAYER = UUID("d0000000-0000-4000-8000-000000000002")
ARTIST_TOKEN = UUID("e0000000-0000-4000-8000-000000000001")
ARTIST_TOKEN_2 = UUID("e0000000-0000-4000-8000-000000000002")
NEW_RENDER_ID = UUID("a0000000-0000-4000-8000-000000000099")


class _Verifier:
    def __init__(self) -> None:
        self.artifacts: list[ArtifactRef] = []
        self.blobs: list[CatalogBlobRef] = []

    def verify(self, ref: ArtifactRef) -> None:
        self.artifacts.append(ref)

    def verify_catalog_blob(self, ref: CatalogBlobRef) -> None:
        self.blobs.append(ref)


class _FailingCommitConnection:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def __getattr__(self, name: str) -> object:
        return getattr(self._connection, name)

    def commit(self) -> None:
        raise StorageError("injected commit failure")


def _workspace(tmp_path: Path) -> Workspace:
    workspace = Workspace(tmp_path / "project")
    workspace.initialize(descriptor())
    return workspace


def _open(tmp_path: Path) -> tuple[Workspace, FilesystemArtifactStore, SQLiteProjectStore]:
    workspace = _workspace(tmp_path)
    artifacts = FilesystemArtifactStore(workspace)
    store = SQLiteProjectStore.open(workspace, artifacts)
    return workspace, artifacts, store


def _layer(
    tag: UUID = TAG_LAYER,
    *,
    panel_id: UUID = PANEL_LEFT,
    owner: str = "artist",
    parent: UUID | None = TAG_GROUP,
) -> LayerBinding:
    return LayerBinding(
        panel_id=panel_id,
        tag_id=tag,
        target_kind="layer",
        owner=owner,  # type: ignore[arg-type]
        parent_tag_id=parent,
    )


def _group(
    tag: UUID = TAG_GROUP,
    *,
    panel_id: UUID = PANEL_LEFT,
    owner: str = "artist",
) -> LayerBinding:
    return LayerBinding(
        panel_id=panel_id,
        tag_id=tag,
        target_kind="group",
        owner=owner,  # type: ignore[arg-type]
    )


def _working(
    *,
    path: str = "krita/page-001.kra",
    token: UUID = ARTIST_TOKEN,
    layers: tuple[LayerBinding, ...] | None = None,
) -> WorkingDocument:
    return WorkingDocument(
        path=path,
        artist_revision_id=token,
        layers=(_group(), _layer()) if layers is None else layers,
    )


def _editor(
    project: Project,
    revision_id: UUID,
    *,
    working: WorkingDocument | None = None,
    ora_layers: tuple[LayerBinding, ...] | None = None,
) -> EditorMap:
    ora = OraLink(
        page_artifact=VersionRef(id=PAGE_ARTIFACT_ID, version=1),
        layers=(
            (_group(owner="generated"), _layer(owner="generated"))
            if ora_layers is None
            else ora_layers
        ),
    )
    return EditorMap(
        schema_version=1,
        project_id=project.id,
        revision_id=revision_id,
        pages=(PageEditorMapping(page_id=PAGE_1, ora=ora, working=working),),
    )


def _commit(
    store: SQLiteProjectStore,
    project: Project,
    assets: AssetManifest,
    editor: EditorMap,
    revision_id: UUID,
    expected_head: UUID | None,
    *,
    origin: str = "artist",
    reviews: tuple[ReviewDecision, ...] = (),
    verifier: _Verifier | None = None,
) -> Revision:
    return store.project_revision_transaction(expected_head, verifier or _Verifier()).commit(
        revision_id,
        project,
        assets,
        editor,
        origin=origin,  # type: ignore[arg-type]
        reviews=reviews,
    )


def test_prop_versions_are_cumulative_and_immutable(tmp_path: Path) -> None:
    _, _, store = _open(tmp_path)
    project = two_page_project()
    prop = Prop(id=CHARACTER_ID, version=1, source=source(), name="Umbrella", description="Black")
    first = asset_manifest(project)
    first.visual_bible.props = (prop,)
    first_editor = EditorMap(schema_version=1, project_id=project.id, revision_id=REVISION_ID)
    _commit(store, project, first, first_editor, REVISION_ID, None)

    child = first.model_copy(deep=True, update={"revision_id": REVISION_2})
    editor = EditorMap(schema_version=1, project_id=project.id, revision_id=REVISION_2)
    child.visual_bible.props = (prop.model_copy(update={"description": "Green"}),)
    with pytest.raises(InvalidDataError):
        _commit(store, project, child, editor, REVISION_2, REVISION_ID)

    child.visual_bible.props = (
        prop,
        prop.model_copy(update={"version": 2, "description": "Green"}),
    )
    _commit(store, project, child, editor, REVISION_2, REVISION_ID)
    assert (
        store.load_project_revision(REVISION_2).assets.visual_bible.props
        == child.visual_bible.props
    )
    assert store.load_project_revision(REVISION_ID).assets.visual_bible.props == (prop,)


def test_v2_commit_reopen_and_byte_identity(tmp_path: Path) -> None:
    workspace, artifacts, store = _open(tmp_path)
    project = two_page_project()
    assets = asset_manifest(project)
    editor = _editor(project, REVISION_ID)

    revision = _commit(store, project, assets, editor, REVISION_ID, None)

    assert revision.parent_revision_id is None
    assert store.head_revision_id() == REVISION_ID
    directory = workspace.root / "storyboard" / "revisions" / str(REVISION_ID)
    raw = {
        name: (directory / name).read_bytes()
        for name in (
            "manifest.json",
            "storyboard.json",
            "assets.json",
            "editor-map.json",
        )
    }

    reopened = SQLiteProjectStore.open_existing(workspace, artifacts)
    loaded = reopened.load_project_revision(REVISION_ID)

    assert loaded.project == project
    assert loaded.assets == assets
    assert loaded.editor_map == editor
    assert loaded.manifest == revision
    assert reopened.head_revision_id() == REVISION_ID
    assert inspect_project(reopened).page_count == 2
    for name, data in raw.items():
        assert (directory / name).read_bytes() == data
    assert isinstance(reopened.load_revision(REVISION_ID)[1], Project)


def test_read_only_open_never_initializes_or_writes(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    artifacts = FilesystemArtifactStore(workspace)

    with pytest.raises(NotFoundError):
        SQLiteProjectStore.open_existing(workspace, artifacts)
    assert not (workspace.root / ".nemu" / "state.sqlite3").exists()

    store = SQLiteProjectStore.open(workspace, artifacts)
    project = two_page_project()
    _commit(
        store, project, asset_manifest(project), _editor(project, REVISION_ID), REVISION_ID, None
    )

    inspection = SQLiteProjectStore.open_existing(workspace, artifacts)
    assert inspection.head_revision_id() == REVISION_ID
    with pytest.raises(StorageError):
        inspection.revision_transaction(None)
    with pytest.raises(StorageError):
        inspection.project_revision_transaction(None, _Verifier())


def test_missing_database_after_open_is_not_recreated(tmp_path: Path) -> None:
    workspace, artifacts, store = _open(tmp_path)
    project = two_page_project()
    _commit(
        store, project, asset_manifest(project), _editor(project, REVISION_ID), REVISION_ID, None
    )

    inspection = SQLiteProjectStore.open_existing(workspace, artifacts)
    database = workspace.root / ".nemu" / "state.sqlite3"
    database.unlink()

    with pytest.raises(StorageError):
        inspection.head_revision_id()
    assert not database.exists()


def test_v1_read_and_migration_do_not_rewrite(tmp_path: Path) -> None:
    workspace, artifacts, store = _open(tmp_path)
    storyboard = Storyboard.model_validate_json((FIXTURES / "storyboard.json").read_text())
    store.revision_transaction(None).commit(REVISION_ID, storyboard, [])
    directory = workspace.root / "storyboard" / "revisions" / str(REVISION_ID)
    before = {
        "manifest.json": (directory / "manifest.json").read_bytes(),
        "storyboard.json": (directory / "storyboard.json").read_bytes(),
    }

    legacy_manifest, loaded_storyboard = store.load_revision(REVISION_ID)
    normalized = store.load_project_revision(REVISION_ID)

    assert isinstance(legacy_manifest, RevisionManifest)
    assert loaded_storyboard == storyboard
    assert normalized.project.chapters[0].title == "雨の日の約束"
    assert normalized.project.chapters[0].pages[0].panels[0].dialogue[0].text == "「待った？」"
    assert normalized.assets.references == ()
    assert normalized.editor_map.pages == ()
    assert normalized.assets.revision_id == REVISION_ID
    assert inspect_project(store).page_count == 1
    for name, data in before.items():
        assert (directory / name).read_bytes() == data


def test_v2_child_of_v1_parent_is_allowed(tmp_path: Path) -> None:
    workspace, artifacts, store = _open(tmp_path)
    storyboard = Storyboard.model_validate_json((FIXTURES / "storyboard.json").read_text())
    store.revision_transaction(None).commit(REVISION_ID, storyboard, [])
    parent = store.load_project_revision(REVISION_ID)

    assets = AssetManifest(
        schema_version=1,
        project_id=parent.project.id,
        revision_id=REVISION_2,
    )
    editor = EditorMap(
        schema_version=1,
        project_id=parent.project.id,
        revision_id=REVISION_2,
    )
    revision = _commit(store, parent.project, assets, editor, REVISION_2, REVISION_ID)

    assert revision.parent_revision_id == REVISION_ID
    assert store.head_revision_id() == REVISION_2
    assert store.load_project_revision(REVISION_2).project == parent.project


def test_v1_child_of_v2_head_is_rejected(tmp_path: Path) -> None:
    workspace, artifacts, store = _open(tmp_path)
    project = two_page_project()
    _commit(
        store, project, asset_manifest(project), _editor(project, REVISION_ID), REVISION_ID, None
    )
    storyboard = Storyboard.model_validate_json((FIXTURES / "storyboard.json").read_text())

    with pytest.raises(RevisionConflictError):
        store.revision_transaction(REVISION_ID).commit(REVISION_3, storyboard, [])
    assert store.head_revision_id() == REVISION_ID


def test_stale_head_is_rejected_and_concurrent_writers_have_one_winner(tmp_path: Path) -> None:
    workspace, artifacts, store = _open(tmp_path)
    other = SQLiteProjectStore.open(workspace, artifacts)
    project = two_page_project()
    barrier = threading.Barrier(2)
    outcomes: list[object] = []

    def writer(target: SQLiteProjectStore, revision_id: UUID) -> None:
        local_assets = asset_manifest(project, revision_id=revision_id)
        local_editor = _editor(project, revision_id)
        barrier.wait(timeout=10)
        try:
            _commit(target, project, local_assets, local_editor, revision_id, None)
        except BaseException as error:  # noqa: BLE001 - recorded for assertions
            outcomes.append(error)
        else:
            outcomes.append(revision_id)

    threads = [
        threading.Thread(target=writer, args=(store, REVISION_ID)),
        threading.Thread(target=writer, args=(other, REVISION_2)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    winners = [value for value in outcomes if isinstance(value, UUID)]
    conflicts = [value for value in outcomes if isinstance(value, RevisionConflictError)]
    assert len(winners) == 1
    assert len(conflicts) == 1
    winner = winners[0]
    loser = REVISION_2 if winner == REVISION_ID else REVISION_ID
    assert store.head_revision_id() == winner
    with pytest.raises(NotFoundError):
        store.load_revision(loser)


def test_v2_replay_matches_payload_and_ignores_later_head(tmp_path: Path) -> None:
    _, _, store = _open(tmp_path)
    project = two_page_project()
    assets = asset_manifest(project)
    editor = _editor(project, REVISION_ID)
    first = _commit(store, project, assets, editor, REVISION_ID, None)

    child_project = project.model_copy(update={"title": "Child title"})
    child_assets = asset_manifest(child_project, revision_id=REVISION_2)
    child_editor = _editor(child_project, REVISION_2)
    _commit(store, child_project, child_assets, child_editor, REVISION_2, REVISION_ID)

    assert _commit(store, project, assets, editor, REVISION_ID, REVISION_2) == first
    assert _commit(store, project, assets, editor, REVISION_ID, None) == first
    assert store.head_revision_id() == REVISION_2

    with pytest.raises(RevisionConflictError):
        _commit(store, project, assets, editor, REVISION_ID, REVISION_2, origin="generated")

    changed_editor = _editor(
        project,
        REVISION_ID,
        ora_layers=(_group(owner="generated"),),
    )
    with pytest.raises(RevisionConflictError):
        _commit(store, project, assets, changed_editor, REVISION_ID, REVISION_2)


def test_cumulative_catalog_rejects_changed_or_gapped_history(tmp_path: Path) -> None:
    _, _, store = _open(tmp_path)
    project = two_page_project()
    parent_assets = asset_manifest(project)
    _commit(store, project, parent_assets, _editor(project, REVISION_ID), REVISION_ID, None)

    child_project = project.model_copy(update={"title": "Child"})
    dropped = asset_manifest(
        child_project,
        revision_id=REVISION_2,
        renders=(),
        pages=(),
        references=parent_assets.references,
        concepts=parent_assets.concepts,
        visual_bible=parent_assets.visual_bible,
    )
    with pytest.raises(InvalidDataError):
        _commit(
            store,
            child_project,
            dropped,
            _editor(child_project, REVISION_2),
            REVISION_2,
            REVISION_ID,
        )

    gapped = render_artifact().model_copy(update={"id": NEW_RENDER_ID, "version": 2})
    with_gap = asset_manifest(
        child_project,
        revision_id=REVISION_2,
        renders=(parent_assets.renders[0], gapped),
        references=parent_assets.references,
        concepts=parent_assets.concepts,
        visual_bible=parent_assets.visual_bible,
    )
    with pytest.raises(InvalidDataError):
        _commit(
            store,
            child_project,
            with_gap,
            _editor(child_project, REVISION_2),
            REVISION_2,
            REVISION_ID,
        )

    changed = parent_assets.renders[0].model_copy(update={"panel_id": PANEL_PAGE_2})
    rebound = asset_manifest(
        child_project,
        revision_id=REVISION_2,
        renders=(changed,),
        references=parent_assets.references,
        concepts=parent_assets.concepts,
        visual_bible=parent_assets.visual_bible,
    )
    with pytest.raises(InvalidDataError):
        _commit(
            store,
            child_project,
            rebound,
            _editor(child_project, REVISION_2),
            REVISION_2,
            REVISION_ID,
        )

    assert store.head_revision_id() == REVISION_ID


def test_source_normalization_round_trip_and_version_append(tmp_path: Path) -> None:
    workspace, artifacts, store = _open(tmp_path)
    project = two_page_project()
    markdown = (
        "```json\n"
        f'{{"schema_version": 1, "record_type": "character", "id": "{CHARACTER_ID}", '
        '"version": 1, "fields": {"name": "Aoi"}}\n'
        "```\n\n# Aoi\n\nA quiet student.\n"
    )
    path = workspace.root / "visual-bible" / "character.md"
    path.write_text(markdown, encoding="utf-8")
    normalized = load_visual_source(workspace, "visual-bible/character.md")
    catalog = visual_bible_catalog().model_copy(update={"characters": (normalized.record,)})
    assets = asset_manifest(
        project,
        sources=(normalized.source_record,),
        visual_bible=catalog,
    )
    _commit(store, project, assets, _editor(project, REVISION_ID), REVISION_ID, None)

    path.write_text(
        markdown.replace('"version": 1', '"version": 2').replace(
            "A quiet student.", "Wet and cold."
        ),
        encoding="utf-8",
    )
    updated = load_visual_source(workspace, "visual-bible/character.md")
    child_project = project.model_copy(update={"title": "Child"})
    child_catalog = catalog.model_copy(
        update={
            "characters": (*catalog.characters, updated.record),
        }
    )
    child_assets = asset_manifest(
        child_project,
        revision_id=REVISION_2,
        sources=(*assets.sources, updated.source_record),
        visual_bible=child_catalog,
        references=assets.references,
        concepts=assets.concepts,
        renders=assets.renders,
        pages=assets.pages,
    )
    _commit(
        store,
        child_project,
        child_assets,
        _editor(child_project, REVISION_2),
        REVISION_2,
        REVISION_ID,
    )

    parent = store.load_project_revision(REVISION_ID)
    child = store.load_project_revision(REVISION_2)
    assert parent.assets.visual_bible.characters[0].description.endswith("A quiet student.")
    assert child.assets.visual_bible.characters[-1].version == 2
    assert child.assets.visual_bible.characters[-1].description.endswith("Wet and cold.")
    assert parent.assets.sources[0].sha256 != child.assets.sources[-1].sha256


def test_source_drift_and_unpaired_imports_are_rejected(tmp_path: Path) -> None:
    workspace, _, store = _open(tmp_path)
    project = two_page_project()
    path = workspace.root / "visual-bible" / "character.md"
    path.write_text(
        "```json\n"
        f'{{"schema_version": 1, "record_type": "character", "id": "{CHARACTER_ID}", '
        '"version": 1, "fields": {"name": "Aoi"}}\n'
        "```\n\n# Aoi\n\nOriginal.\n",
        encoding="utf-8",
    )
    normalized = load_visual_source(workspace, "visual-bible/character.md")
    catalog = visual_bible_catalog().model_copy(update={"characters": (normalized.record,)})

    path.write_text(
        path.read_text(encoding="utf-8").replace("Original.", "Drifted."), encoding="utf-8"
    )
    drifted = asset_manifest(project, sources=(normalized.source_record,), visual_bible=catalog)
    with pytest.raises(InvalidDataError):
        _commit(store, project, drifted, _editor(project, REVISION_ID), REVISION_ID, None)
    assert store.head_revision_id() is None

    unpaired = asset_manifest(
        project,
        sources=(normalized.source_record,),
        visual_bible=visual_bible_catalog(),
    )
    with pytest.raises(InvalidDataError):
        _commit(store, project, unpaired, _editor(project, REVISION_ID), REVISION_ID, None)
    assert store.head_revision_id() is None


def test_missing_new_source_pair_for_a_new_version_is_rejected(tmp_path: Path) -> None:
    workspace, _, store = _open(tmp_path)
    project = two_page_project()
    path = workspace.root / "visual-bible" / "character.md"
    path.write_text(
        "```json\n"
        f'{{"schema_version": 1, "record_type": "character", "id": "{CHARACTER_ID}", '
        '"version": 1, "fields": {"name": "Aoi"}}\n'
        "```\n\n# Aoi\n\nFirst.\n",
        encoding="utf-8",
    )
    normalized = load_visual_source(workspace, "visual-bible/character.md")
    catalog = visual_bible_catalog().model_copy(update={"characters": (normalized.record,)})
    assets = asset_manifest(project, sources=(normalized.source_record,), visual_bible=catalog)
    _commit(store, project, assets, _editor(project, REVISION_ID), REVISION_ID, None)

    second = Character(
        id=CHARACTER_ID,
        version=2,
        source=normalized.record.source,
        name="Aoi",
        description="Second.",
    )
    child_project = project.model_copy(update={"title": "Child"})
    child_catalog = catalog.model_copy(update={"characters": (*catalog.characters, second)})
    child_assets = asset_manifest(
        child_project,
        revision_id=REVISION_2,
        sources=assets.sources,
        visual_bible=child_catalog,
        references=assets.references,
        concepts=assets.concepts,
        renders=assets.renders,
        pages=assets.pages,
    )
    with pytest.raises(InvalidDataError):
        _commit(
            store,
            child_project,
            child_assets,
            _editor(child_project, REVISION_2),
            REVISION_2,
            REVISION_ID,
        )
    assert store.head_revision_id() == REVISION_ID


def test_working_document_ownership_and_missing_files(tmp_path: Path) -> None:
    workspace, _, store = _open(tmp_path)
    project = two_page_project()
    assets = asset_manifest(project)
    missing = _editor(project, REVISION_ID, working=_working())

    with pytest.raises(InvalidDataError):
        _commit(store, project, assets, missing, REVISION_ID, None)
    assert store.head_revision_id() is None

    working_file = workspace.root / "krita" / "page-001.kra"
    working_file.write_bytes(b"artist-owned")
    _commit(store, project, assets, missing, REVISION_ID, None)

    child_project = project.model_copy(update={"title": "Child"})
    same_working = _editor(child_project, REVISION_2, working=_working())
    working_file.unlink()
    _commit(
        store,
        child_project,
        asset_manifest(child_project, revision_id=REVISION_2),
        same_working,
        REVISION_2,
        REVISION_ID,
    )

    assert working_file.exists() is False

    token_only = _editor(child_project, REVISION_3, working=_working(token=ARTIST_TOKEN_2))
    with pytest.raises(InvalidDataError):
        _commit(
            store,
            child_project,
            asset_manifest(child_project, revision_id=REVISION_3),
            token_only,
            REVISION_3,
            REVISION_2,
        )

    working_file.write_bytes(b"artist-owned")
    changed = _editor(
        child_project,
        REVISION_3,
        working=_working(token=ARTIST_TOKEN_2, layers=(_group(), _layer(parent=None))),
    )
    with pytest.raises(InvalidDataError):
        _commit(
            store,
            child_project,
            asset_manifest(child_project, revision_id=REVISION_3),
            changed,
            REVISION_3,
            REVISION_2,
        )

    generated_change = _editor(
        child_project,
        REVISION_3,
        working=_working(token=ARTIST_TOKEN_2),
    )
    with pytest.raises(InvalidDataError):
        _commit(
            store,
            child_project,
            asset_manifest(child_project, revision_id=REVISION_3),
            generated_change,
            REVISION_3,
            REVISION_2,
            origin="generated",
        )

    assert working_file.read_bytes() == b"artist-owned"
    assert store.head_revision_id() == REVISION_2


def test_symlinked_working_document_fails_closed(tmp_path: Path) -> None:
    workspace, _, store = _open(tmp_path)
    project = two_page_project()
    working_file = workspace.root / "krita" / "page-001.kra"
    working_file.write_bytes(b"artist-owned")
    _commit(
        store,
        project,
        asset_manifest(project),
        _editor(project, REVISION_ID, working=_working()),
        REVISION_ID,
        None,
    )

    outside = tmp_path / "outside.kra"
    outside.write_bytes(b"outside")
    working_file.unlink()
    working_file.symlink_to(outside)

    child = project.model_copy(update={"title": "Child"})
    token_only = _editor(child, REVISION_2, working=_working(token=ARTIST_TOKEN_2))
    with pytest.raises(InvalidDataError):
        _commit(
            store,
            child,
            asset_manifest(child, revision_id=REVISION_2),
            token_only,
            REVISION_2,
            REVISION_ID,
        )
    assert outside.read_bytes() == b"outside"
    assert store.head_revision_id() == REVISION_ID


def test_generated_transition_cannot_introduce_working_mapping(tmp_path: Path) -> None:
    workspace, _, store = _open(tmp_path)
    project = two_page_project()
    working_file = workspace.root / "krita" / "page-001.kra"
    working_file.write_bytes(b"artist-owned")

    with pytest.raises(InvalidDataError):
        _commit(
            store,
            project,
            asset_manifest(project),
            _editor(project, REVISION_ID, working=_working()),
            REVISION_ID,
            None,
            origin="generated",
        )
    assert store.head_revision_id() is None


@pytest.mark.parametrize(
    "filename",
    ["manifest.json", "storyboard.json", "assets.json", "editor-map.json"],
)
def test_fault_injection_at_each_file_boundary_retries_identically(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
) -> None:
    workspace, _, store = _open(tmp_path)
    project = two_page_project()
    assets = asset_manifest(project)
    editor = _editor(project, REVISION_ID)
    real_publish = sqlite_module.publish_exclusive

    def fail(path: Path, data: bytes, target: str = filename) -> None:
        if path.name == target:
            raise StorageError("injected")
        real_publish(path, data)

    monkeypatch.setattr(sqlite_module, "publish_exclusive", fail)
    with pytest.raises(StorageError):
        _commit(store, project, assets, editor, REVISION_ID, None)
    assert store.head_revision_id() is None
    with pytest.raises(NotFoundError):
        store.load_revision(REVISION_ID)

    monkeypatch.setattr(sqlite_module, "publish_exclusive", real_publish)
    revision = _commit(store, project, assets, editor, REVISION_ID, None)
    assert revision.revision_id == REVISION_ID
    assert store.head_revision_id() == REVISION_ID


def test_failure_before_sql_commit_is_invisible_and_retryable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, store = _open(tmp_path)
    project = two_page_project()
    assets = asset_manifest(project)
    editor = _editor(project, REVISION_ID)
    real_connect = store._connect

    monkeypatch.setattr(store, "_connect", lambda: _FailingCommitConnection(real_connect()))
    with pytest.raises(StorageError):
        _commit(store, project, assets, editor, REVISION_ID, None)
    monkeypatch.setattr(store, "_connect", real_connect)

    assert store.head_revision_id() is None
    with pytest.raises(NotFoundError):
        store.load_revision(REVISION_ID)

    _commit(store, project, assets, editor, REVISION_ID, None)
    assert store.head_revision_id() == REVISION_ID


def test_orphan_collision_requires_identical_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, _, store = _open(tmp_path)
    project = two_page_project()
    assets = asset_manifest(project)
    editor = _editor(project, REVISION_ID)
    real_publish = sqlite_module.publish_exclusive

    def fail_on_storyboard(path: Path, data: bytes) -> None:
        if path.name == "storyboard.json":
            raise StorageError("injected")
        real_publish(path, data)

    monkeypatch.setattr(sqlite_module, "publish_exclusive", fail_on_storyboard)
    with pytest.raises(StorageError):
        _commit(store, project, assets, editor, REVISION_ID, None)
    monkeypatch.setattr(sqlite_module, "publish_exclusive", real_publish)

    changed = project.model_copy(update={"title": "Changed"})
    with pytest.raises(RevisionConflictError):
        _commit(store, changed, asset_manifest(changed), editor, REVISION_ID, None)

    assert store.head_revision_id() is None
    _commit(store, project, assets, editor, REVISION_ID, None)
    assert store.head_revision_id() == REVISION_ID


def test_corrupt_committed_sidecars_fail_closed(tmp_path: Path) -> None:
    workspace, _, store = _open(tmp_path)
    project = two_page_project()
    _commit(
        store, project, asset_manifest(project), _editor(project, REVISION_ID), REVISION_ID, None
    )
    directory = workspace.root / "storyboard" / "revisions" / str(REVISION_ID)
    assets_path = directory / "assets.json"
    original_assets = assets_path.read_bytes()
    manifest_path = directory / "manifest.json"
    original_manifest = manifest_path.read_bytes()

    assets_path.unlink()
    with pytest.raises(StorageError):
        store.load_project_revision(REVISION_ID)
    assets_path.write_bytes(original_assets)

    loaded = store.load_revision(REVISION_ID)
    assert isinstance(loaded[0], Revision)
    tampered = loaded[0].model_copy(update={"storyboard_sha256": "b" * 64})
    manifest_path.write_bytes(encode_json(tampered))
    with pytest.raises(InvalidDataError):
        store.load_revision(REVISION_ID)
    manifest_path.write_bytes(original_manifest)

    assets_path.unlink()
    assets_path.mkdir()
    with pytest.raises(InvalidDataError):
        store.load_project_revision(REVISION_ID)
    assets_path.rmdir()
    assets_path.write_bytes(original_assets)

    assert store.head_revision_id() == REVISION_ID


@pytest.mark.parametrize(
    ("filename", "payload"),
    [
        ("manifest.json", b"{\n"),
        ("storyboard.json", b"{\n"),
        ("storyboard.json", b"{}\n"),
    ],
)
def test_corrupt_committed_document_fails_closed_as_invalid_data(
    tmp_path: Path, filename: str, payload: bytes
) -> None:
    workspace, _, store = _open(tmp_path)
    project = two_page_project()
    _commit(
        store, project, asset_manifest(project), _editor(project, REVISION_ID), REVISION_ID, None
    )
    directory = workspace.root / "storyboard" / "revisions" / str(REVISION_ID)
    (directory / filename).write_bytes(payload)

    with pytest.raises(InvalidDataError):
        store.load_revision(REVISION_ID)
    with pytest.raises(InvalidDataError):
        store.load_project_revision(REVISION_ID)


def test_corrupt_database_fails_closed_with_storage_error(tmp_path: Path) -> None:
    workspace, artifacts, store = _open(tmp_path)
    project = two_page_project()
    _commit(
        store, project, asset_manifest(project), _editor(project, REVISION_ID), REVISION_ID, None
    )
    database = workspace.root / ".nemu" / "state.sqlite3"
    database.write_bytes(b"not a database")

    with pytest.raises(StorageError):
        store.head_revision_id()
    with pytest.raises(StorageError):
        SQLiteProjectStore.open_existing(workspace, artifacts)


def test_dangling_concept_brief_cannot_advance_head(tmp_path: Path) -> None:
    _, _, store = _open(tmp_path)
    project = two_page_project()
    extra = concept_asset().model_copy(
        update={
            "id": UUID("a0000000-0000-4000-8000-000000000077"),
            "brief": VersionRef(id=concept_asset().brief.id, version=2),
        }
    )
    assets = asset_manifest(project, concepts=(concept_asset(), extra))

    with pytest.raises(InvalidDataError):
        _commit(store, project, assets, _editor(project, REVISION_ID), REVISION_ID, None)
    assert store.head_revision_id() is None


def test_broken_sqlite_parent_link_fails_closed(tmp_path: Path) -> None:
    workspace, _, store = _open(tmp_path)
    project = two_page_project()
    _commit(
        store, project, asset_manifest(project), _editor(project, REVISION_ID), REVISION_ID, None
    )
    child = project.model_copy(update={"title": "Child"})
    _commit(
        store,
        child,
        asset_manifest(child, revision_id=REVISION_2),
        _editor(child, REVISION_2),
        REVISION_2,
        REVISION_ID,
    )

    connection = sqlite3.connect(workspace.root / ".nemu" / "state.sqlite3", isolation_level=None)
    try:
        connection.execute(
            "UPDATE revision SET parent_revision_id = NULL WHERE revision_id = ?",
            (str(REVISION_2),),
        )
    finally:
        connection.close()

    with pytest.raises(InvalidDataError):
        store.load_revision(REVISION_2)


def test_preexisting_non_regular_leaf_is_rejected(tmp_path: Path) -> None:
    workspace, _, store = _open(tmp_path)
    project = two_page_project()
    assets = asset_manifest(project)
    editor = _editor(project, REVISION_ID)
    directory = workspace.root / "storyboard" / "revisions" / str(REVISION_ID)
    directory.mkdir(parents=True)
    (directory / "manifest.json").mkdir()

    with pytest.raises(InvalidDataError):
        _commit(store, project, assets, editor, REVISION_ID, None)
    assert store.head_revision_id() is None


def test_preexisting_symlink_leaf_is_rejected_without_touching_target(tmp_path: Path) -> None:
    workspace, _, store = _open(tmp_path)
    project = two_page_project()
    outside = tmp_path / "outside.json"
    outside.write_bytes(b"outside")
    directory = workspace.root / "storyboard" / "revisions" / str(REVISION_ID)
    directory.mkdir(parents=True)
    (directory / "manifest.json").symlink_to(outside)

    with pytest.raises(InvalidDataError):
        _commit(
            store,
            project,
            asset_manifest(project),
            _editor(project, REVISION_ID),
            REVISION_ID,
            None,
        )
    assert outside.read_bytes() == b"outside"
    assert store.head_revision_id() is None


def test_mutation_after_construction_is_rejected_before_publication(tmp_path: Path) -> None:
    _, _, store = _open(tmp_path)
    project = two_page_project()
    assets = asset_manifest(project)
    assets.concepts[0].generation.parameters["bad"] = float("inf")  # type: ignore[union-attr]

    with pytest.raises(InvalidDataError):
        _commit(store, project, assets, _editor(project, REVISION_ID), REVISION_ID, None)
    assert store.head_revision_id() is None


def test_inspection_rejects_non_regular_database(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    database = workspace.root / ".nemu" / "state.sqlite3"
    database.mkdir()

    with pytest.raises(InvalidDataError):
        SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))


def test_review_decision_publishes_and_reopens(tmp_path: Path) -> None:
    _, _, store = _open(tmp_path)
    project = two_page_project()
    review = ReviewDecision(
        id=REVIEW_ID,
        reviewer_id=REVIEWER,
        target=PageReviewTarget(kind="page", page_id=PAGE_1),
        decision="approve",
    )
    revision = _commit(
        store,
        project,
        asset_manifest(project),
        _editor(project, REVISION_ID),
        REVISION_ID,
        None,
        reviews=(review,),
    )

    assert revision.reviews == (review,)
    assert store.load_project_revision(REVISION_ID).manifest == revision


def test_uninitialized_descriptor_without_state_stays_absent(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    artifacts = FilesystemArtifactStore(workspace)

    with pytest.raises(NotFoundError):
        SQLiteProjectStore.open_existing(workspace, artifacts)

    assert not any(workspace.root.glob(".nemu/*"))
