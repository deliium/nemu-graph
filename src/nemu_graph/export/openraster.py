"""Baseline OpenRaster encoding with an independent layer map sidecar."""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from xml.etree import ElementTree as ET

from nemu_graph.domain.page_composition import (
    ComposedLayerV1,
    ComposedPageV1,
    PageLayerMapRowV1,
)
from nemu_graph.errors import PageCompositionError
from nemu_graph.export.page_previews import encode_thumbnail

_MIMETYPE = "image/openraster"
_STACK_VERSION = "0.0.4"
_ZIP_TIME = (1980, 1, 1, 0, 0, 0)
_NS = ""


@dataclass(frozen=True, slots=True)
class EncodedOpenRaster:
    """One ORA archive plus its depth-first sidecar rows."""

    ora: bytes
    rows: tuple[PageLayerMapRowV1, ...]


def _source(layer: ComposedLayerV1) -> str:
    return f"data/{layer.layer_id}.png"


def _stack_element(layer: ComposedLayerV1) -> ET.Element:
    element = ET.Element(
        "stack",
        {
            "name": layer.name,
            "isolation": "isolate",
            "composite-op": "svg:src-over",
            "opacity": "1.0",
            "visibility": "visible" if layer.visible else "hidden",
        },
    )
    return element


def _layer_element(layer: ComposedLayerV1) -> ET.Element:
    return ET.Element(
        "layer",
        {
            "name": layer.name,
            "src": _source(layer),
            "x": str(layer.x),
            "y": str(layer.y),
            "composite-op": "svg:src-over",
            "opacity": "1.0",
            "visibility": "visible" if layer.visible else "hidden",
        },
    )


def _build_tree(composed: ComposedPageV1) -> tuple[ET.Element, list[ComposedLayerV1], int]:
    image = ET.Element(
        "image",
        {
            "version": _STACK_VERSION,
            "w": str(composed.width),
            "h": str(composed.height),
            "xres": "72",
            "yres": "72",
        },
    )
    root = ET.SubElement(image, "stack")
    groups: dict[str, ET.Element] = {}
    ordered: list[ComposedLayerV1] = []
    seen: set[str] = set()
    layers = 0
    for layer in composed.layers:
        key = str(layer.layer_id)
        if key in seen:
            raise PageCompositionError(
                "internal_layer",
                "page export logical layer is duplicated",
                role=layer.role,
            )
        seen.add(key)
        if layer.kind == "group":
            if layer.parent_id is not None:
                raise PageCompositionError(
                    "internal_layer",
                    "page export group nesting is unsupported",
                    role=layer.role,
                )
            element = _stack_element(layer)
            root.append(element)
            groups[str(layer.layer_id)] = element
            ordered.append(layer)
            continue
        if layer.parent_id is None or str(layer.parent_id) not in groups:
            raise PageCompositionError(
                "internal_layer",
                "page export raster layer has no group",
                role=layer.role,
            )
        if layer.png is None:
            raise PageCompositionError(
                "internal_layer",
                "page export raster layer has no bytes",
                role=layer.role,
            )
        groups[str(layer.parent_id)].append(_layer_element(layer))
        ordered.append(layer)
        layers += 1
    if layers == 0:
        raise PageCompositionError(
            "internal_layer",
            "page export OpenRaster stack is empty",
        )
    return image, ordered, layers


def _zip_info(name: str, *, stored: bool) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=_ZIP_TIME)
    info.compress_type = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    info.create_system = 3
    info.flag_bits = 0
    return info


def encode_openraster(
    composed: ComposedPageV1,
    merged_png: bytes,
) -> EncodedOpenRaster:
    """Encode a baseline ``.ora`` archive and its ordered sidecar rows."""

    image, ordered, _layers = _build_tree(composed)
    xml_bytes = ET.tostring(image, encoding="utf-8", xml_declaration=True)
    thumbnail = encode_thumbnail(merged_png)

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", allowZip64=False) as archive:
        archive.writestr(_zip_info("mimetype", stored=True), _MIMETYPE.encode("ascii"))
        archive.writestr(_zip_info("stack.xml", stored=False), xml_bytes)
        for layer in ordered:
            if layer.kind != "layer":
                continue
            assert layer.png is not None
            archive.writestr(_zip_info(_source(layer), stored=True), layer.png)
        archive.writestr(_zip_info("Thumbnails/thumbnail.png", stored=True), thumbnail)
        archive.writestr(_zip_info("mergedimage.png", stored=True), merged_png)

    rows: list[PageLayerMapRowV1] = []
    for layer in ordered:
        rows.append(
            PageLayerMapRowV1(
                id=layer.layer_id,
                parent_id=layer.parent_id,
                kind=layer.kind,
                role=layer.role,
                owner=layer.owner,
                panel_id=layer.panel_id,
                text_id=layer.text_id,
                overlay_id=layer.overlay_id,
                name=layer.name,
                src=None if layer.kind == "group" else _source(layer),
            )
        )
    return EncodedOpenRaster(ora=buffer.getvalue(), rows=tuple(rows))


__all__ = ["EncodedOpenRaster", "encode_openraster"]
