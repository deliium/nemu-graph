"""Exclusive publication of API-staged artist-media input documents."""

from __future__ import annotations

import hashlib
from pathlib import Path
from uuid import uuid4

import pytest

from nemu_graph.errors import WorkflowConflictError
from nemu_graph.repositories.concept_media_inputs import publish_concept_media_input
from nemu_graph.repositories.workspace import Workspace


def test_media_input_is_published_once_and_reused_exactly(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    command_id = uuid4()
    data = b'{"schema_version":1}\n'

    first = publish_concept_media_input(workspace, command_id, data)
    assert first.relative == f"visual_bible/inputs/{command_id}-media.json"
    assert first.sha256 == hashlib.sha256(data).hexdigest()
    assert first.reused is False
    assert (tmp_path / first.relative).read_bytes() == data

    second = publish_concept_media_input(workspace, command_id, data)
    assert second.relative == first.relative
    assert second.sha256 == first.sha256
    assert second.reused is True
    assert (tmp_path / first.relative).read_bytes() == data


def test_media_input_never_replaces_preexisting_or_changed_bytes(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    command_id = uuid4()
    relative = f"visual_bible/inputs/{command_id}-media.json"
    target = tmp_path / relative
    target.parent.mkdir(parents=True)
    target.write_bytes(b"artist-owned")

    with pytest.raises(WorkflowConflictError):
        publish_concept_media_input(workspace, command_id, b"different")
    assert target.read_bytes() == b"artist-owned"

    stable_id = uuid4()
    first = publish_concept_media_input(workspace, stable_id, b"first")
    with pytest.raises(WorkflowConflictError):
        publish_concept_media_input(workspace, stable_id, b"second")
    assert (tmp_path / first.relative).read_bytes() == b"first"
