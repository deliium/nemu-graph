"""Tagged ORA/working-document mappings and artist ownership tests."""

from __future__ import annotations

from uuid import UUID

import pytest
from pydantic import ValidationError
from support import (
    PAGE_1,
    PAGE_2,
    PAGE_ARTIFACT_ID,
    PANEL_LEFT,
    PANEL_PAGE_2,
    REVISION_ID,
    asset_manifest,
    page_artifact,
    two_page_project,
)
from support import (
    project as build_project,
)

from nemu_graph.domain.editor_map import (
    EditorMap,
    LayerBinding,
    OraLink,
    PageEditorMapping,
    WorkingDocument,
    validate_editor_map,
    validate_editor_transition,
)
from nemu_graph.domain.values import VersionRef

TAG_GROUP = UUID("d0000000-0000-4000-8000-000000000001")
TAG_LAYER = UUID("d0000000-0000-4000-8000-000000000002")
ARTIST_TOKEN = UUID("e0000000-0000-4000-8000-000000000001")
ARTIST_TOKEN_2 = UUID("e0000000-0000-4000-8000-000000000002")

PROJECT = two_page_project()
ASSETS = asset_manifest(PROJECT)


def _group(
    tag: UUID = TAG_GROUP,
    *,
    panel_id: UUID = PANEL_LEFT,
    owner: str = "generated",
    parent: UUID | None = None,
) -> LayerBinding:
    return LayerBinding(
        panel_id=panel_id,
        tag_id=tag,
        target_kind="group",
        owner=owner,  # type: ignore[arg-type]
        parent_tag_id=parent,
    )


def _layer(
    tag: UUID = TAG_LAYER,
    *,
    panel_id: UUID = PANEL_LEFT,
    owner: str = "generated",
    parent: UUID | None = TAG_GROUP,
) -> LayerBinding:
    return LayerBinding(
        panel_id=panel_id,
        tag_id=tag,
        target_kind="layer",
        owner=owner,  # type: ignore[arg-type]
        parent_tag_id=parent,
    )


def _ora(
    *,
    page_artifact_id: UUID = PAGE_ARTIFACT_ID,
    version: int = 1,
    layers: tuple[LayerBinding, ...] | None = None,
) -> OraLink:
    return OraLink(
        page_artifact=VersionRef(id=page_artifact_id, version=version),
        layers=(_group(), _layer()) if layers is None else layers,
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
        layers=(
            (
                _group(owner="artist"),
                _layer(owner="artist", parent=TAG_GROUP),
            )
            if layers is None
            else layers
        ),
    )


def _map(
    *pages: PageEditorMapping,
    revision_id: UUID = REVISION_ID,
) -> EditorMap:
    return EditorMap(
        schema_version=1,
        project_id=PROJECT.id,
        revision_id=revision_id,
        pages=pages,
    )


def _page(
    *,
    page_id: UUID = PAGE_1,
    ora: OraLink | None = None,
    working: WorkingDocument | None = None,
) -> PageEditorMapping:
    return PageEditorMapping(page_id=page_id, ora=_ora() if ora is None else ora, working=working)


def test_ora_only_and_full_mapping_are_valid() -> None:
    validate_editor_map(PROJECT, ASSETS, _map(_page()))
    validate_editor_map(PROJECT, ASSETS, _map(_page(working=_working())))


def test_duplicate_tags_pages_and_working_paths_are_rejected() -> None:
    with pytest.raises(ValidationError):
        PageEditorMapping(page_id=PAGE_1, ora=_ora(layers=(_group(), _group())))

    with pytest.raises(ValidationError):
        _map(_page(), _page())

    second = PageEditorMapping(
        page_id=PAGE_2,
        working=_working(
            path="krita/PAGE-001.kra",
            layers=(
                _group(panel_id=PANEL_PAGE_2),
                _layer(panel_id=PANEL_PAGE_2, parent=TAG_GROUP),
            ),
        ),
    )
    with pytest.raises(ValueError):
        validate_editor_map(PROJECT, ASSETS, _map(_page(working=_working()), second))


def test_binding_and_ora_must_belong_to_the_mapped_page() -> None:
    wrong_panel = _page(ora=_ora(layers=(_group(panel_id=PANEL_PAGE_2),)))
    with pytest.raises(ValueError):
        validate_editor_map(PROJECT, ASSETS, _map(wrong_panel))

    page_two_assets = asset_manifest(PROJECT, pages=(page_artifact(PAGE_2),))
    with pytest.raises(ValueError):
        validate_editor_map(PROJECT, page_two_assets, _map(_page()))


def test_parent_must_exist_be_a_group_and_share_ownership() -> None:
    with pytest.raises(ValidationError):
        PageEditorMapping(page_id=PAGE_1, ora=_ora(layers=(_layer(parent=UUID(int=0)),)))

    with pytest.raises(ValidationError):
        PageEditorMapping(
            page_id=PAGE_1,
            ora=_ora(layers=(_layer(TAG_LAYER, parent=None), _group(TAG_GROUP, parent=TAG_LAYER))),
        )

    with pytest.raises(ValidationError):
        PageEditorMapping(
            page_id=PAGE_1,
            working=_working(
                layers=(
                    _group(owner="artist"),
                    _layer(owner="generated", parent=TAG_GROUP),
                )
            ),
        )


def test_parent_cycles_are_rejected() -> None:
    with pytest.raises(ValidationError):
        PageEditorMapping(
            page_id=PAGE_1,
            working=_working(
                layers=(
                    _group(TAG_GROUP, owner="artist", parent=TAG_LAYER),
                    _group(TAG_LAYER, owner="artist", parent=TAG_GROUP),
                )
            ),
        )


def test_ora_bindings_cannot_be_artist_owned() -> None:
    with pytest.raises(ValidationError):
        PageEditorMapping(
            page_id=PAGE_1,
            ora=_ora(layers=(_group(owner="artist"),)),
        )


def test_generated_transition_preserves_working_metadata() -> None:
    before = _map(_page(working=_working()))
    after = _map(
        _page(
            ora=_ora(version=1, layers=(_group(),)),
            working=_working(),
        )
    )
    validate_editor_transition(PROJECT, ASSETS, before, after, "generated")

    changed = _map(_page(working=_working(token=ARTIST_TOKEN_2)))
    with pytest.raises(ValueError):
        validate_editor_transition(PROJECT, ASSETS, before, changed, "generated")

    detached = _map(_page(working=None))
    with pytest.raises(ValueError):
        validate_editor_transition(PROJECT, ASSETS, before, detached, "generated")

    introduced = _map(_page(working=_working()))
    with pytest.raises(ValueError):
        validate_editor_transition(PROJECT, ASSETS, None, introduced, "generated")


def test_artist_may_claim_or_edit_only_with_a_new_revision_token() -> None:
    before = _map(
        _page(
            working=_working(
                layers=(
                    _group(owner="generated"),
                    _layer(owner="generated", parent=TAG_GROUP),
                )
            )
        )
    )
    claimed = _map(
        _page(
            working=_working(
                token=ARTIST_TOKEN_2,
                layers=(
                    _group(owner="artist"),
                    _layer(owner="artist", parent=TAG_GROUP),
                ),
            )
        )
    )
    validate_editor_transition(PROJECT, ASSETS, before, claimed, "artist")

    stale = _map(
        _page(
            working=_working(
                layers=(
                    _group(owner="artist"),
                    _layer(owner="artist", parent=TAG_GROUP),
                )
            )
        )
    )
    with pytest.raises(ValueError):
        validate_editor_transition(PROJECT, ASSETS, before, stale, "artist")


def test_artist_may_advance_the_token_for_an_external_save() -> None:
    before = _map(_page(working=_working()))
    after = _map(_page(working=_working(token=ARTIST_TOKEN_2)))

    validate_editor_transition(PROJECT, ASSETS, before, after, "artist")


def test_protected_artist_binding_cannot_be_demoted_or_reparented() -> None:
    before = _map(_page(working=_working()))
    demoted = _map(
        _page(
            working=_working(
                token=ARTIST_TOKEN_2,
                layers=(
                    _group(owner="artist"),
                    LayerBinding(
                        panel_id=PANEL_LEFT,
                        tag_id=TAG_LAYER,
                        target_kind="group",
                        owner="artist",
                        parent_tag_id=TAG_GROUP,
                    ),
                ),
            )
        )
    )
    with pytest.raises(ValueError):
        validate_editor_transition(PROJECT, ASSETS, before, demoted, "artist")

    raised = _map(
        _page(
            working=_working(
                token=ARTIST_TOKEN_2,
                layers=(
                    _group(owner="artist"),
                    _layer(owner="artist", parent=None),
                ),
            )
        )
    )
    with pytest.raises(ValueError):
        validate_editor_transition(PROJECT, ASSETS, before, raised, "artist")


def test_artist_may_introduce_a_working_document_but_not_detach_it() -> None:
    before = _map(_page())
    introduced = _map(_page(working=_working()))
    validate_editor_transition(PROJECT, ASSETS, before, introduced, "artist")

    with pytest.raises(ValueError):
        validate_editor_transition(PROJECT, ASSETS, introduced, _map(_page()), "artist")


def test_dropping_a_page_is_rejected() -> None:
    before = _map(_page(), _page(page_id=PAGE_2))
    after = _map(_page())

    with pytest.raises(ValueError):
        validate_editor_transition(PROJECT, ASSETS, before, after, "artist")


def test_working_path_must_be_a_krita_file() -> None:
    for path in ["krita/page.kra.txt", "page.kra", "krita/page.ora", "scripts/page.kra"]:
        with pytest.raises(ValidationError):
            WorkingDocument(path=path, artist_revision_id=ARTIST_TOKEN)


def test_project_ids_must_match() -> None:
    other = build_project().model_copy(update={"id": UUID("99999999-9999-4999-8999-999999999999")})
    with pytest.raises(ValueError):
        validate_editor_map(other, ASSETS, _map(_page()))
