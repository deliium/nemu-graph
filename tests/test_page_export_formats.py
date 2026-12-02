"""OpenRaster, PNG and PDF structural and byte-level checks."""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib
from io import BytesIO
from pathlib import Path

import pytest
import support
from PIL import Image

from nemu_graph.domain.page_composition import PAGE_EXPORT_MEDIA_TYPES
from nemu_graph.errors import PageCompositionError
from nemu_graph.export.openraster import encode_openraster
from nemu_graph.repositories.page_exports import PageExportRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.transport.workflow_runtime import export_pages, export_structural_nemu


def _published(tmp_path: Path):
    ctx = support.publish_structural_direction_fixture(tmp_path, "chapter-story-plan-sfx.md")
    root = ctx["workspace"].root
    structural = export_structural_nemu(root, direction_id=ctx["direction_id"], preset="compact")
    support.write_page_export_request(ctx["workspace"])
    result = export_pages(
        root,
        structural_manifest_id=structural.manifest_id,
        inputs_path="scripts/page-export.json",
    )
    repository = PageExportRepository(Workspace(root))
    manifest, _path = repository.read_verified(result.export_id)
    return root, result, manifest, repository


def _members(page) -> dict[str, object]:
    return {member.kind: member for member in page.members}


def _member_bytes(root: Path, page, kind: str) -> bytes:
    member = _members(page)[kind]
    base = "pages/layered/page-composition" if kind == "ora" else "pages/exported/page-composition"
    suffix = "ora" if kind == "ora" else ("json" if kind in {"layers", "text"} else kind)
    return (root / base / str(page.page_id) / f"{member.sha256}.{suffix}").read_bytes()


def _stack_layers(xml: bytes) -> list[dict[str, object]]:
    root = ET.fromstring(xml)
    stack = root.find("stack")
    assert stack is not None and len(stack.attrib) == 0
    rows: list[dict[str, object]] = []

    def walk(element, visible: bool) -> None:
        for child in element:
            if child.tag == "stack":
                walk(
                    child,
                    visible and child.attrib.get("visibility", "visible") == "visible",
                )
            else:
                rows.append(
                    {
                        "name": child.attrib["name"],
                        "src": child.attrib["src"],
                        "x": int(child.attrib["x"]),
                        "y": int(child.attrib["y"]),
                        "visible": visible
                        and child.attrib.get("visibility", "visible") == "visible",
                    }
                )

    walk(stack, True)
    return rows


def _recompose(xml: bytes, archive: zipfile.ZipFile, width: int, height: int) -> Image.Image:
    canvas = Image.new("RGBA", (width, height), (255, 255, 255, 255))
    rows = _stack_layers(xml)
    for row in reversed(rows):
        if not row["visible"]:
            continue
        with Image.open(BytesIO(archive.read(str(row["src"])))) as opened:
            opened.load()
            image = opened.convert("RGBA")
        canvas.alpha_composite(image, (int(row["x"]), int(row["y"])))
    return canvas.convert("RGB")


def _xref_object_offsets(pdf: bytes) -> list[int]:
    start = int(re.findall(rb"startxref\n(\d+)\n%%EOF\n$", pdf)[-1])
    table = pdf[start:].split(b"\n")
    count = int(table[1].split()[1])
    offsets = []
    for line in table[3 : 3 + count - 1]:
        offsets.append(int(line.split()[0]))
    return offsets


def _pdf_image_stream(pdf: bytes) -> bytes:
    offsets = _xref_object_offsets(pdf)
    image = pdf[offsets[4] :]
    assert image.startswith(b"5 0 obj\n")
    start = image.index(b"stream\n") + len(b"stream\n")
    length = int(re.search(rb"/Length (\d+)", image[:start]).group(1))
    return image[start : start + length]


def test_openraster_structure_matches_png_and_map(tmp_path: Path) -> None:
    root, _result, manifest, repository = _published(tmp_path)
    page = manifest.pages[2]
    members = _members(page)
    ora = _member_bytes(root, page, "ora")
    png = _member_bytes(root, page, "png")
    layer_map = repository.read_page_map(page.page_id, members["layers"])
    text = repository.read_page_text(page.page_id, members["text"])
    assert layer_map.ora_sha256 == hashlib.sha256(ora).hexdigest()
    assert [row.id for row in layer_map.rows]
    assert {row.role for row in layer_map.rows} >= {
        "sfx",
        "balloons_and_captions",
        "panel_borders",
        "structural_guides",
        "paper",
    }

    with zipfile.ZipFile(BytesIO(ora)) as archive:
        names = archive.namelist()
        assert names[0] == "mimetype"
        assert archive.read("mimetype") == b"image/openraster"
        assert names[1] == "stack.xml"
        assert names[-2:] == ["Thumbnails/thumbnail.png", "mergedimage.png"]
        assert archive.read("mergedimage.png") == png
        for info in archive.infolist():
            assert info.compress_type == zipfile.ZIP_STORED or info.filename == "stack.xml"
            assert info.date_time == (1980, 1, 1, 0, 0, 0)
        xml = archive.read("stack.xml")
        root_node = ET.fromstring(xml)
        assert root_node.attrib == {
            "version": "0.0.4",
            "w": "960",
            "h": "1440",
            "xres": "72",
            "yres": "72",
        }
        rows = _stack_layers(xml)
        leaf_rows = [row for row in layer_map.rows if row.kind == "layer"]
        assert len(rows) == len(leaf_rows)
        assert {str(row["src"]) for row in rows} == {row.src for row in leaf_rows}
        assert {str(row["name"]) for row in rows} == {row.name for row in leaf_rows}
        for name in (row["src"] for row in rows):
            normalized = name if isinstance(name, str) else name.decode()
            assert archive.read(normalized)
        with Image.open(BytesIO(archive.read("Thumbnails/thumbnail.png"))) as thumb:
            assert thumb.width <= 256 and thumb.height <= 256
            assert thumb.size == (171, 256)
        recomposed = _recompose(xml, archive, 960, 1440)
    preview = Image.open(BytesIO(png)).convert("RGB")
    assert list(recomposed.tobytes()) == list(preview.tobytes())
    assert [item.text for item in text.items] == ["ザアア", "「また明日」"]
    assert text.page_id == page.page_id


def test_pdf_stream_is_exact_and_xref_is_valid(tmp_path: Path) -> None:
    root, _result, manifest, _repository = _published(tmp_path)
    for page in manifest.pages:
        pdf = _member_bytes(root, page, "pdf")
        offsets = _xref_object_offsets(pdf)
        assert offsets == sorted(offsets)
        for index, offset in enumerate(offsets, start=1):
            assert pdf[offset:].startswith(f"{index} 0 obj\n".encode("ascii"))
        png = _member_bytes(root, page, "png")
        rgb = Image.open(BytesIO(png)).convert("RGB").tobytes()
        assert zlib.decompress(_pdf_image_stream(pdf)) == rgb
        assert b"/MediaBox [0 0 960 1440]" in pdf
        assert b"/Interpolate false" in pdf


def test_repeat_export_is_byte_identical(tmp_path: Path) -> None:
    root, first, manifest, _repository = _published(tmp_path)
    structural = export_structural_nemu(
        root,
        direction_id=manifest.direction_id,
        preset="compact",
    )
    second = export_pages(
        root,
        structural_manifest_id=structural.manifest_id,
        inputs_path="scripts/page-export.json",
    )
    assert first.export_id == second.export_id
    assert first.manifest_path == second.manifest_path
    for page in manifest.pages:
        for member in page.members:
            assert _member_bytes(root, page, member.kind)


def test_malformed_output_tree_is_rejected_before_encoding(tmp_path: Path) -> None:
    _root, _result, manifest, _repository = _published(tmp_path)
    from dataclasses import replace

    from nemu_graph.composition.page_raster import compose_page
    from nemu_graph.transport.page_export_runtime import load_page_composition_inputs

    root = _root
    session = load_page_composition_inputs(
        root,
        structural_manifest_id=manifest.structural_manifest_id,
        inputs_path="scripts/page-export.json",
    )
    composition, assets = session.load_page(1)
    composed = compose_page(composition, assets)
    png = _member_bytes(root, manifest.pages[0], "png")
    duplicated = replace(composed, layers=(composed.layers[0], composed.layers[0]))
    with pytest.raises(PageCompositionError):
        encode_openraster(duplicated, png)


def test_media_types_are_exact() -> None:
    assert PAGE_EXPORT_MEDIA_TYPES == {
        "ora": "image/openraster",
        "png": "image/png",
        "pdf": "application/pdf",
        "layers": "application/json",
        "text": "application/json",
    }
