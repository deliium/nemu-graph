"""Artist save receipt tests over the real revision store."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from uuid import UUID

from local_api_support import publish_api_fixture

from nemu_graph.domain.editor_map import LayerBinding
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.local_api_requests import LocalApiRequestRepository
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.transport.local_api_commands import LocalApiCommands
from nemu_graph.transport.local_api_models import PageSyncCommandV1
from nemu_graph.transport.local_api_reads import LocalApiReads

ACTOR = UUID("cccccccc-1111-4111-8111-cccccccccccc")


def _commands(fixture) -> LocalApiCommands:
    reads = LocalApiReads.open(fixture.workspace.root, bindings_path=fixture.bindings_path)
    return LocalApiCommands(fixture.workspace.root, reads, actor_id=ACTOR, enabled=True)


def _sync(
    fixture,
    *,
    save_id: UUID,
    expected_head: UUID,
    path: str,
    layer_tag: UUID,
    previous: UUID | None = None,
) -> PageSyncCommandV1:
    return PageSyncCommandV1(
        kind="page_sync",
        command_id=save_id,
        expected_head=expected_head,
        page_id=fixture.creative_page_id,
        previous_artist_save_id=previous,
        artist_save_id=save_id,
        path=path,
        layers=(
            LayerBinding(
                panel_id=fixture.creative_panel_id,
                tag_id=layer_tag,
                target_kind="layer",
                owner="artist",
                parent_tag_id=None,
            ),
        ),
    )


def test_first_artist_registration_preserves_art_and_storyboard(tmp_path: Path) -> None:
    fixture = publish_api_fixture(tmp_path)
    commands = _commands(fixture)
    kra = fixture.workspace.root / "krita" / "page-002.kra"
    sentinel = b"artist-owned-kra-bytes"
    kra.write_bytes(sentinel)
    save_id = UUID("dddddddd-1111-4111-8111-dddddddddddd")
    layer_tag = UUID("eeeeeeee-1111-4111-8111-eeeeeeeeeeee")
    receipt = commands.execute(
        _sync(
            fixture,
            save_id=save_id,
            expected_head=fixture.revision_id,
            path="krita/page-002.kra",
            layer_tag=layer_tag,
        )
    )
    assert receipt.phase == "succeeded", receipt.error_code
    assert receipt.result is not None
    committed = UUID(str(receipt.result["committed_revision_id"]))
    assert receipt.result["artist_revision_id"] == str(save_id)

    store = SQLiteProjectStore.open_existing(
        fixture.workspace, FilesystemArtifactStore(fixture.workspace)
    )
    before = store.load_project_revision(fixture.revision_id)
    after = store.load_project_revision(committed)
    assert after.manifest.parent_revision_id == fixture.revision_id
    assert after.manifest.origin == "artist"  # type: ignore[union-attr]
    assert after.manifest.storyboard_sha256 == before.manifest.storyboard_sha256
    page = next(item for item in after.editor_map.pages if item.page_id == fixture.creative_page_id)
    assert page.working is not None
    assert page.working.path == "krita/page-002.kra"
    assert page.working.artist_revision_id == save_id
    assert page.working.layers[0].tag_id == layer_tag
    assert kra.read_bytes() == sentinel
    assert hashlib.sha256(kra.read_bytes()).hexdigest() == hashlib.sha256(sentinel).hexdigest()


def test_stale_head_and_invalid_path_never_overwrite(tmp_path: Path) -> None:
    fixture = publish_api_fixture(tmp_path)
    commands = _commands(fixture)
    kra = fixture.workspace.root / "krita" / "page-002.kra"
    kra.write_bytes(b"artist")
    save_id = UUID("dddddddd-2222-4222-8222-dddddddddddd")
    layer_tag = UUID("eeeeeeee-2222-4222-8222-eeeeeeeeeeee")
    first = commands.execute(
        _sync(
            fixture,
            save_id=save_id,
            expected_head=fixture.revision_id,
            path="krita/page-002.kra",
            layer_tag=layer_tag,
        )
    )
    assert first.phase == "succeeded", first.error_code

    stale = commands.execute(
        _sync(
            fixture,
            save_id=UUID("dddddddd-5555-4555-8555-dddddddddddd"),
            expected_head=fixture.revision_id,
            path="krita/page-002.kra",
            layer_tag=layer_tag,
            previous=save_id,
        )
    )
    assert stale.phase == "conflict"

    outside = fixture.workspace.root / "scripts" / "page-002.kra"
    outside.write_bytes(b"outside")
    invalid = commands.execute(
        _sync(
            fixture,
            save_id=UUID("dddddddd-3333-4333-8333-dddddddddddd"),
            expected_head=UUID(str(first.result["committed_revision_id"])),
            path="scripts/page-002.kra",
            layer_tag=layer_tag,
            previous=save_id,
        )
    )
    assert invalid.phase == "failed"
    assert invalid.error_code == "invalid_data"

    symlink = fixture.workspace.root / "krita" / "page-link.kra"
    os.symlink(kra, symlink)
    linked = commands.execute(
        _sync(
            fixture,
            save_id=UUID("dddddddd-4444-4444-8444-dddddddddddd"),
            expected_head=UUID(str(first.result["committed_revision_id"])),
            path="krita/page-link.kra",
            layer_tag=layer_tag,
            previous=save_id,
        )
    )
    assert linked.phase == "failed"
    assert linked.error_code == "invalid_data"


def test_lost_acknowledgement_replays_the_committed_revision(tmp_path: Path) -> None:
    fixture = publish_api_fixture(tmp_path)
    commands = _commands(fixture)
    kra = fixture.workspace.root / "krita" / "page-002.kra"
    kra.write_bytes(b"artist-owned-kra-bytes")
    save_id = UUID("dddddddd-6666-4666-8666-dddddddddddd")
    layer_tag = UUID("eeeeeeee-6666-4666-8666-eeeeeeeeeeee")
    command = _sync(
        fixture,
        save_id=save_id,
        expected_head=fixture.revision_id,
        path="krita/page-002.kra",
        layer_tag=layer_tag,
    )
    committed = commands.execute(command)
    assert committed.phase == "succeeded", committed.error_code
    revision_id = UUID(str(committed.result["committed_revision_id"]))

    # Simulate process loss after the native commit but before the receipt was
    # marked succeeded, then replay the exact same saved intent.
    LocalApiRequestRepository(fixture.workspace).set_phase(save_id, "running", stage="recovering")
    replayed = commands.execute(command)
    assert replayed.phase == "succeeded", replayed.error_code
    assert replayed.result is not None
    assert replayed.result["committed_revision_id"] == str(revision_id)
