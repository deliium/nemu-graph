"""Bounded PNG header contract for concept snapshots and fixture output."""

from __future__ import annotations

import struct
import zlib

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_CONCEPT_PNG_BYTES = 16 * 1024 * 1024
MAX_CONCEPT_DIMENSION = 4096
_DEPTHS = {0: {1, 2, 4, 8, 16}, 2: {8, 16}, 3: {1, 2, 4, 8}, 4: {8, 16}, 6: {8, 16}}


def concept_png_dimensions(data: bytes) -> tuple[int, int]:
    """Validate framing and IHDR without decoding depicted content."""

    if not 33 <= len(data) <= MAX_CONCEPT_PNG_BYTES or not data.startswith(PNG_SIGNATURE):
        raise ValueError("png: framing")
    if data[8:16] != b"\x00\x00\x00\rIHDR":
        raise ValueError("png: missing_ihdr")
    width, height, depth, color, compression, filtering, interlacing = struct.unpack(
        ">IIBBBBB", data[16:29]
    )
    if (
        not 1 <= width <= MAX_CONCEPT_DIMENSION
        or not 1 <= height <= MAX_CONCEPT_DIMENSION
        or depth not in _DEPTHS.get(color, set())
        or compression != 0
        or filtering != 0
        or interlacing not in (0, 1)
        or zlib.crc32(data[12:29]) != int.from_bytes(data[29:33], "big")
    ):
        raise ValueError("png: invalid_ihdr")
    return width, height
