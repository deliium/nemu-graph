"""Deterministic lossless PNG and one-page PDF encoders for a composed page."""

from __future__ import annotations

import zlib
from io import BytesIO
from typing import Any

from nemu_graph.domain.page_composition import ComposedPageV1

_PDF_COMPRESSION = 6
_PNG_COMPRESSION = 6


def _pillow() -> Any:
    from PIL import Image

    return Image


def encode_rgb_png(composite_rgb: bytes, width: int, height: int) -> bytes:
    """Encode the canonical opaque composite with fixed Pillow options."""

    Image = _pillow()
    image = Image.frombytes("RGB", (width, height), composite_rgb)
    output = BytesIO()
    image.save(output, format="PNG", optimize=False, compress_level=_PNG_COMPRESSION)
    return output.getvalue()


def encode_thumbnail(merged_png: bytes) -> bytes:
    """Encode a bounded, non-upscaled thumbnail from the merged composite."""

    Image = _pillow()
    with Image.open(BytesIO(merged_png)) as opened:
        opened.load()
        image = opened.convert("RGB")
        if image.width > 256 or image.height > 256:
            image.thumbnail((256, 256), resample=Image.Resampling.LANCZOS)
        output = BytesIO()
        image.save(output, format="PNG", optimize=False, compress_level=_PNG_COMPRESSION)
        return output.getvalue()


def _pdf_stream(dictionary: str, data: bytes) -> bytes:
    return (
        f"<< {dictionary} /Length {len(data)} >>\nstream\n".encode("ascii") + data + b"\nendstream"
    )


def encode_page_pdf(composite_rgb: bytes, width: int, height: int) -> bytes:
    """Encode one opaque RGB page as a deterministic PDF 1.4 document."""

    image_stream = zlib.compress(composite_rgb, _PDF_COMPRESSION)
    content = f"q\n{width} 0 0 {height} 0 0 cm\n/Im0 Do\nQ\n".encode("ascii")
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] "
            "/Resources << /XObject << /Im0 5 0 R >> >> /Contents 4 0 R >>"
        ).encode("ascii"),
        _pdf_stream("", content),
        _pdf_stream(
            (
                "/Type /XObject /Subtype /Image "
                f"/Width {width} /Height {height} "
                "/ColorSpace /DeviceRGB /BitsPerComponent 8 "
                "/Filter /FlateDecode /Interpolate false"
            ),
            image_stream,
        ),
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for index, body in enumerate(objects, start=1):
        offsets.append(len(output))
        output += f"{index} 0 obj\n".encode("ascii")
        output += body
        output += b"\nendobj\n"
    xref = len(output)
    output += f"xref\n0 {len(objects) + 1}\n".encode("ascii")
    output += b"0000000000 65535 f \n"
    for offset in offsets:
        output += f"{offset:010d} 00000 n \n".encode("ascii")
    output += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    ).encode("ascii")
    return bytes(output)


def encode_page_previews(composed: ComposedPageV1) -> tuple[bytes, bytes]:
    """Return the canonical PNG and one-page PDF for one composed page."""

    png = encode_rgb_png(composed.composite_rgb, composed.width, composed.height)
    pdf = encode_page_pdf(composed.composite_rgb, composed.width, composed.height)
    return png, pdf


__all__ = ["encode_page_pdf", "encode_page_previews", "encode_rgb_png", "encode_thumbnail"]
