"""Working-map annotation round-trip and repair-state tests."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "krita"))

from nemugraph.working_map import (  # noqa: E402
    LayerRecord,
    WorkingMapError,
    WorkingMapV1,
    decode_working_map,
    encode_working_map,
)

DOC = str(uuid4())
PROJECT = str(uuid4())
PAGE = str(uuid4())
REVISION = str(uuid4())
GROUP = str(uuid4())
LEAF = str(uuid4())


def _map(layers=None) -> WorkingMapV1:
    return WorkingMapV1(
        document_id=DOC,
        project_id=PROJECT,
        page_id=PAGE,
        creative_revision_id=REVISION,
        structural_manifest_id="1" * 64,
        structural_page_id=str(uuid4()),
        export_id="2" * 64,
        canvas_width=1600,
        canvas_height=2400,
        artist_save_id=str(uuid4()),
        layers=tuple(
            layers
            or [
                LayerRecord(
                    tag_id=GROUP,
                    node_uuid=GROUP,
                    owner="artist",
                    kind="group",
                    display_label="Panel 1",
                ),
                LayerRecord(
                    tag_id=LEAF,
                    node_uuid=LEAF,
                    creative_panel_id=str(uuid4()),
                    owner="artist",
                    kind="layer",
                    parent_uuid=GROUP,
                    display_label="Ink",
                ),
            ]
        ),
    )


def test_round_trip_and_bounded_canonical_bytes() -> None:
    original = _map()
    data = encode_working_map(original)
    decoded = decode_working_map(data)
    assert decoded == original
    assert data.endswith(b"\n") is False
    assert json.loads(data.decode("utf-8"))["schema_version"] == 1


def test_duplicate_tags_and_missing_parent_fail_closed() -> None:
    duplicate = _map(
        [
            LayerRecord(tag_id=GROUP, node_uuid=GROUP, kind="group", display_label="a"),
            LayerRecord(tag_id=GROUP, node_uuid=LEAF, kind="layer", display_label="b"),
        ]
    )
    with pytest.raises(WorkingMapError) as error:
        encode_working_map(duplicate)
    assert error.value.code == "duplicate_tag"

    orphan = _map(
        [
            LayerRecord(
                tag_id=LEAF,
                node_uuid=LEAF,
                kind="layer",
                parent_uuid=GROUP,
                display_label="b",
            )
        ]
    )
    with pytest.raises(WorkingMapError) as parent:
        encode_working_map(orphan)
    assert parent.value.code == "parent_missing"


def test_foreign_version_and_unknown_fields_are_rejected() -> None:
    payload = json.loads(encode_working_map(_map()).decode("utf-8"))
    payload["schema_version"] = 2
    with pytest.raises(WorkingMapError) as version:
        decode_working_map(json.dumps(payload).encode("utf-8"))
    assert version.value.code == "unsupported_version"

    payload = json.loads(encode_working_map(_map()).decode("utf-8"))
    payload["unexpected"] = True
    with pytest.raises(WorkingMapError) as unknown:
        decode_working_map(json.dumps(payload).encode("utf-8"))
    assert unknown.value.code == "unsupported_field"


def test_duplicate_native_uuid_fails_closed() -> None:
    duplicate = _map(
        [
            LayerRecord(tag_id=GROUP, node_uuid=LEAF, kind="group", display_label="a"),
            LayerRecord(tag_id=LEAF, node_uuid=LEAF, kind="layer", display_label="b"),
        ]
    )
    with pytest.raises(WorkingMapError) as error:
        encode_working_map(duplicate)
    assert error.value.code == "duplicate_node"
