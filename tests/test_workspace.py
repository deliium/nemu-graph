"""Workspace ownership, canonical encoding, and artifact storage tests."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest

from nemu_graph.domain.revisions import ArtifactRef, ProjectDescriptor
from nemu_graph.errors import InvalidDataError, NotFoundError
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.workspace import (
    WORKSPACE_DIRECTORIES,
    Workspace,
    encode_json,
    publish_exclusive,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "example-project"


def _descriptor() -> ProjectDescriptor:
    return ProjectDescriptor.model_validate_json((FIXTURES / "project.json").read_text())


def _workspace(tmp_path: Path) -> Workspace:
    workspace = Workspace(tmp_path / "project")
    workspace.initialize(_descriptor())
    return workspace


def test_initialize_creates_exact_tree(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)

    directories = sorted(
        path.relative_to(workspace.root).as_posix()
        for path in workspace.root.rglob("*")
        if path.is_dir()
    )
    expected = set(WORKSPACE_DIRECTORIES) | {"pages", "storyboard"}
    assert set(directories) == expected
    assert [path.name for path in workspace.root.iterdir() if path.is_file()] == ["project.json"]
    assert workspace.descriptor() == _descriptor()


def test_initialize_is_idempotent(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    workspace.initialize(_descriptor())

    assert workspace.descriptor() == _descriptor()


def test_canonical_encoding_is_sorted_compact_and_newline_terminated() -> None:
    encoded = encode_json(_descriptor())

    assert encoded.endswith(b"\n")
    assert (
        b'{"project_id":"11111111-1111-4111-8111-111111111111","schema_version":1,"title":'
        in encoded
    )
    assert encoded.count(b"\n") == 1


def test_descriptor_read_never_creates_the_workspace(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path / "absent")

    with pytest.raises(NotFoundError):
        workspace.descriptor()

    assert not workspace.root.exists()


def test_malformed_descriptor_does_not_repair_missing_directories(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    shutil.rmtree(workspace.root / "renders")
    (workspace.root / "project.json").write_text("{not json", encoding="utf-8")

    with pytest.raises(InvalidDataError):
        workspace.initialize(_descriptor())

    assert not (workspace.root / "renders").exists()


def test_mismatched_descriptor_does_not_repair_missing_directories(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    shutil.rmtree(workspace.root / "renders")
    other = ProjectDescriptor(
        schema_version=1,
        project_id="99999999-9999-4999-8999-999999999999",
        title="Other",
    )
    (workspace.root / "project.json").write_text(
        encode_json(other).decode("utf-8"), encoding="utf-8"
    )

    with pytest.raises(InvalidDataError):
        workspace.initialize(_descriptor())

    assert not (workspace.root / "renders").exists()


def test_existing_valid_descriptor_repairs_directories_only(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    shutil.rmtree(workspace.root / "renders")

    workspace.initialize(_descriptor())

    assert (workspace.root / "renders").is_dir()


def test_artifact_round_trip_uses_kind_scope_and_digest(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    store = FilesystemArtifactStore(workspace)

    payload = b"\x89PNG\r\n\x1a\nfake"
    ref = store.put("render", ".png", payload)

    assert ref.path == f"renders/{ref.artifact_id}.png"
    assert ref.sha256 == hashlib.sha256(payload).hexdigest()
    assert store.read(ref) == payload


@pytest.mark.parametrize(
    ("kind", "suffix"),
    [("layered", ".svg"), ("layered", ".ora"), ("export", ".pdf"), ("export", ".png")],
)
def test_allowed_suffixes(tmp_path: Path, kind: str, suffix: str) -> None:
    store = FilesystemArtifactStore(_workspace(tmp_path))

    ref = store.put(kind, suffix, b"data")  # type: ignore[arg-type]

    assert ref.path.endswith(suffix)
    assert store.read(ref) == b"data"


@pytest.mark.parametrize(
    ("kind", "suffix"),
    [("render", ".svg"), ("render", ".ora"), ("layered", ".png"), ("export", ".svg")],
)
def test_invalid_suffixes_are_rejected(tmp_path: Path, kind: str, suffix: str) -> None:
    store = FilesystemArtifactStore(_workspace(tmp_path))

    with pytest.raises(InvalidDataError):
        store.put(kind, suffix, b"data")  # type: ignore[arg-type]


def test_tampered_reference_is_rejected(tmp_path: Path) -> None:
    store = FilesystemArtifactStore(_workspace(tmp_path))
    ref = store.put("render", ".png", b"data")

    with pytest.raises(InvalidDataError):
        store.read(ref.model_copy(update={"sha256": "b" * 64}))


def test_reference_paths_are_confined_to_the_canonical_name(tmp_path: Path) -> None:
    store = FilesystemArtifactStore(_workspace(tmp_path))
    ref = store.put("render", ".png", b"data")

    bad_paths = [
        "../../escape.png",
        "renders/../renders/escape.png",
        "pages/layered/" + Path(ref.path).name,
        f"renders/{ref.artifact_id}.svg",
    ]
    for bad_path in bad_paths:
        with pytest.raises(InvalidDataError):
            store.read(ref.model_copy(update={"path": bad_path}))


def test_static_symlink_components_are_rejected(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    store = FilesystemArtifactStore(workspace)
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.rmtree(workspace.root / "renders")
    (workspace.root / "renders").symlink_to(outside)

    with pytest.raises(InvalidDataError):
        store.put("render", ".png", b"data")

    assert list(outside.iterdir()) == []


def test_symlinked_descriptor_is_rejected(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.move(str(workspace.root / "project.json"), str(outside / "project.json"))
    (workspace.root / "project.json").symlink_to(outside / "project.json")

    with pytest.raises(InvalidDataError):
        workspace.descriptor()

    with pytest.raises(InvalidDataError):
        workspace.initialize(_descriptor())


def test_symlinked_machine_owned_directory_is_rejected_during_initialize(
    tmp_path: Path,
) -> None:
    workspace = _workspace(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.rmtree(workspace.root / "renders")
    (workspace.root / "renders").symlink_to(outside, target_is_directory=True)

    with pytest.raises(InvalidDataError):
        workspace.initialize(_descriptor())

    assert list(outside.iterdir()) == []


def test_duplicate_publication_never_replaces(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    target = workspace.root / "renders" / "artifact.png"
    publish_exclusive(target, b"one")

    with pytest.raises(FileExistsError):
        publish_exclusive(target, b"two")

    assert target.read_bytes() == b"one"


def test_missing_artifact_is_not_found(tmp_path: Path) -> None:
    store = FilesystemArtifactStore(_workspace(tmp_path))
    ref = ArtifactRef(
        artifact_id="66666666-6666-4666-8666-666666666666",
        kind="render",
        path="renders/66666666-6666-4666-8666-666666666666.png",
        sha256="a" * 64,
    )

    with pytest.raises(NotFoundError):
        store.read(ref)


def test_artist_krita_files_are_untouched(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    working_file = workspace.root / "krita" / "page-001.kra"
    working_file.write_bytes(b"artist-owned-bytes")

    workspace.initialize(_descriptor())
    store = FilesystemArtifactStore(workspace)
    store.put("layered", ".ora", b"generated")

    assert working_file.read_bytes() == b"artist-owned-bytes"
