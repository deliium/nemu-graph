"""Deterministic JSON codec and v1-to-v2 migration (IO-free)."""

from __future__ import annotations

import hashlib
import json
import math
from uuid import uuid5

from pydantic import BaseModel, ValidationError

from nemu_graph.domain.project import (
    Chapter,
    Dialogue,
    Page,
    Panel,
    Project,
    ReadingOrder,
)
from nemu_graph.domain.revisions import ProjectDescriptor
from nemu_graph.domain.storyboard import Storyboard
from nemu_graph.domain.values import DomainModel, SourceProvenance

_EVENT_ROOT = "/"


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    raise ValueError(f"unsupported constant: {value}")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite number")
    return number


def _check_surrogates(value: object) -> None:
    if isinstance(value, str):
        for character in value:
            if 0xD800 <= ord(character) <= 0xDFFF:
                raise ValueError("unpaired surrogate")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _check_surrogates(key)
            _check_surrogates(item)
        return
    if isinstance(value, list):
        for item in value:
            _check_surrogates(item)


def decode_json_object(data: bytes) -> dict[str, object]:
    """Decode one strict UTF-8 JSON object.

    Duplicate keys, non-finite numbers, unpaired surrogates, and non-object
    roots are rejected so no key can be silently shadowed.
    """

    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("document is not valid UTF-8") from None
    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
        )
    except (json.JSONDecodeError, ValueError):
        raise ValueError("document is not valid JSON") from None
    if not isinstance(parsed, dict):
        raise ValueError("document root must be an object")
    _check_surrogates(parsed)
    return parsed


def encode_json(model: BaseModel) -> bytes:
    """Encode a validated model as canonical UTF-8 JSON with one trailing LF."""

    payload = model.model_dump(mode="json")
    _check_surrogates(payload)
    try:
        text = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError):
        raise ValueError("document could not be encoded") from None
    try:
        return (text + "\n").encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("document contains an unpaired surrogate") from None


def validated_for_write(model: DomainModel) -> DomainModel:
    """Re-validate a model through its Python dump before serialization.

    Pydantic's JSON dump can turn a non-finite float into ``null`` and does not
    re-run nested validators. Dumping to Python and revalidating catches values
    mutated after construction and keeps serialization on validated data.
    """

    try:
        data = model.model_dump(mode="python", round_trip=True, warnings="error")
        return type(model).model_validate(data)
    except (ValidationError, ValueError, TypeError):
        raise ValueError("model failed write validation") from None


def encode_project(project: Project) -> bytes:
    """Serialize a validated v2 project document."""

    validated = validated_for_write(project)
    if not isinstance(validated, Project):
        raise ValueError("project validation produced another type")
    return encode_json(validated)


def decode_project(data: bytes, descriptor: ProjectDescriptor) -> Project:
    """Read v1 or v2 bytes and return a validated v2 project.

    V1 input is migrated in memory only. V2 input must already name the
    descriptor's project ID.
    """

    payload = decode_json_object(data)
    version = payload.get("schema_version")
    if type(version) is not int:
        raise ValueError("schema_version: unsupported")

    if version == 1:
        try:
            storyboard = Storyboard.model_validate(payload)
        except ValidationError:
            raise ValueError("v1 storyboard is invalid") from None
        return _migrate_v1(storyboard, data, descriptor)

    if version == 2:
        try:
            project = Project.model_validate(payload)
        except ValidationError:
            raise ValueError("v2 project is invalid") from None
        if project.id != descriptor.project_id:
            raise ValueError("project id does not match descriptor")
        return project

    raise ValueError("schema_version: unsupported")


def _legacy_provenance(digest: str, anchor: str) -> SourceProvenance:
    return SourceProvenance(
        kind="legacy_v1",
        source_sha256=digest,
        anchor=anchor,
    )


def _migrate_v1(
    storyboard: Storyboard,
    data: bytes,
    descriptor: ProjectDescriptor,
) -> Project:
    digest = hashlib.sha256(data).hexdigest()
    root = _legacy_provenance(digest, _EVENT_ROOT)
    chapter_id = uuid5(descriptor.project_id, "nemu:storyboard:v1:chapter")

    pages: list[Page] = []
    for page_index, page in enumerate(storyboard.pages):
        panels: list[Panel] = []
        for panel_index, panel in enumerate(page.panels):
            anchor = f"/pages/{page_index}/panels/{panel_index}"
            dialogue: list[Dialogue] = []
            for dialogue_index, text in enumerate(panel.dialogue):
                dialogue.append(
                    Dialogue(
                        id=uuid5(
                            panel.id,
                            f"nemu:storyboard:v1:dialogue:{dialogue_index}",
                        ),
                        source=_legacy_provenance(
                            digest,
                            f"{anchor}/dialogue/{dialogue_index}",
                        ),
                        text=text,
                        kind="unspecified",
                    )
                )
            panels.append(
                Panel(
                    id=panel.id,
                    source=_legacy_provenance(digest, anchor),
                    intent=panel.description,
                    dialogue=tuple(dialogue),
                )
            )
        pages.append(
            Page(
                id=page.id,
                source=_legacy_provenance(digest, f"/pages/{page_index}"),
                panels=tuple(panels),
                reading_order=ReadingOrder(
                    direction="rtl",
                    panel_ids=tuple(panel.id for panel in page.panels),
                ),
            )
        )

    chapter = Chapter(
        id=chapter_id,
        source=root,
        title=storyboard.title,
        scenes=(),
        pages=tuple(pages),
    )
    return Project(
        schema_version=2,
        id=descriptor.project_id,
        source=root,
        title=descriptor.title,
        locale="ja-JP",
        chapters=(chapter,),
    )
