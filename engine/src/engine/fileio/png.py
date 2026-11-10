"""Minimal PNG reader/writer (standard library only) for cutting images into
horizontal strips.

Only whole rows are copied, so pixel formats are never converted: every bit
depth and colour type (greyscale, RGB, palette, with/without alpha) is kept
as-is. Interlaced (Adam7) PNGs are not supported.
"""

from __future__ import annotations

import struct
import zlib
from collections.abc import Sequence
from dataclasses import dataclass, replace

SIGNATURE = b"\x89PNG\r\n\x1a\n"
_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}  # colour type -> samples per pixel
# Chunks that describe how to interpret pixels; copied into every strip.
_COPY_CHUNKS = (b"PLTE", b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"sBIT")


class ImageError(ValueError):
    """Not a PNG, a corrupt PNG, or a PNG variant this module can't handle."""


@dataclass(frozen=True)
class PngInfo:
    width: int
    height: int
    bit_depth: int
    color_type: int
    interlace: int

    @property
    def row_bytes(self) -> int:
        return (self.width * _CHANNELS[self.color_type] * self.bit_depth + 7) // 8

    @property
    def filter_bpp(self) -> int:
        """Bytes per complete pixel, as used by PNG filters (at least 1)."""
        return max(1, _CHANNELS[self.color_type] * self.bit_depth // 8)


def _chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    if not data.startswith(SIGNATURE):
        raise ImageError("not a PNG file")
    chunks = []
    pos = len(SIGNATURE)
    while pos + 8 <= len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        ctype = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        if len(body) != length:
            raise ImageError("truncated PNG")
        chunks.append((ctype, body))
        pos += 12 + length
        if ctype == b"IEND":
            break
    if not chunks or chunks[0][0] != b"IHDR":
        raise ImageError("PNG has no IHDR header")
    return chunks


def png_info(data: bytes) -> PngInfo:
    """Image header (size, format) without decoding pixels."""
    width, height, depth, ctype, _comp, _filt, interlace = struct.unpack(
        ">IIBBBBB", _chunks(data)[0][1][:13]
    )
    if ctype not in _CHANNELS:
        raise ImageError(f"unknown PNG colour type {ctype}")
    if width == 0 or height == 0:
        raise ImageError("PNG has zero size")
    return PngInfo(width, height, depth, ctype, interlace)


def _add_bytes(a: bytes, b: bytes) -> bytes:
    """Byte-wise (a + b) mod 256 using big-int arithmetic (fast "Up" filter)."""
    n = len(a)
    x, y = int.from_bytes(a, "big"), int.from_bytes(b, "big")
    low7 = int.from_bytes(b"\x7f" * n, "big")
    high = int.from_bytes(b"\x80" * n, "big")
    return (((x & low7) + (y & low7)) ^ ((x ^ y) & high)).to_bytes(n, "big")


def _unfilter(raw: bytes, info: PngInfo) -> list[bytes]:
    """Reverse PNG per-row filters, returning the raw bytes of every row."""
    n, bpp = info.row_bytes, info.filter_bpp
    if len(raw) < (n + 1) * info.height:
        raise ImageError("PNG pixel data is truncated")
    rows: list[bytes] = []
    prev = bytes(n)
    pos = 0
    for _ in range(info.height):
        ftype = raw[pos]
        line = raw[pos + 1 : pos + 1 + n]
        pos += n + 1
        if ftype == 0:  # None
            cur: bytes | bytearray = line
        elif ftype == 2:  # Up
            cur = _add_bytes(line, prev)
        elif ftype == 1:  # Sub
            cur = bytearray(line)
            for i in range(bpp, n):
                cur[i] = (cur[i] + cur[i - bpp]) & 0xFF
        elif ftype == 3:  # Average
            cur = bytearray(line)
            for i in range(bpp):
                cur[i] = (cur[i] + (prev[i] >> 1)) & 0xFF
            for i in range(bpp, n):
                cur[i] = (cur[i] + ((cur[i - bpp] + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            cur = bytearray(line)
            for i in range(bpp):
                cur[i] = (cur[i] + prev[i]) & 0xFF
            for i in range(bpp, n):
                a, b, c = cur[i - bpp], prev[i], prev[i - bpp]
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                cur[i] = (cur[i] + pred) & 0xFF
        else:
            raise ImageError(f"invalid PNG filter type {ftype}")
        prev = bytes(cur)
        rows.append(prev)
    return rows


def _chunk(ctype: bytes, body: bytes) -> bytes:
    return (
        struct.pack(">I", len(body))
        + ctype
        + body
        + struct.pack(">I", zlib.crc32(ctype + body) & 0xFFFFFFFF)
    )


def encode_png(
    info: PngInfo, rows: Sequence[bytes], extra_chunks: Sequence[tuple[bytes, bytes]] = ()
) -> bytes:
    """Write ``rows`` (raw, unfiltered) as a PNG with ``info``'s pixel format."""
    ihdr = struct.pack(">IIBBBBB", info.width, len(rows), info.bit_depth, info.color_type, 0, 0, 0)
    idat = zlib.compress(b"".join(b"\x00" + r for r in rows), 6)
    return (
        SIGNATURE
        + _chunk(b"IHDR", ihdr)
        + b"".join(_chunk(t, b) for t, b in extra_chunks)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


def decode_rows(data: bytes) -> tuple[PngInfo, list[bytes]]:
    """Header and raw (unfiltered) rows of a non-interlaced PNG."""
    info = png_info(data)
    if info.interlace:
        raise ImageError("interlaced PNGs are not supported; re-save the image without interlacing")
    idat = b"".join(body for ctype, body in _chunks(data) if ctype == b"IDAT")
    try:
        raw = zlib.decompress(idat)
    except zlib.error as exc:
        raise ImageError(f"corrupt PNG pixel data ({exc})") from exc
    return info, _unfilter(raw, info)


def split_png(data: bytes, ranges: Sequence[tuple[int, int]]) -> list[bytes]:
    """Cut a PNG into horizontal strips; ``ranges`` are (top, bottom) row spans."""
    info, rows = decode_rows(data)
    extra = [(t, b) for t, b in _chunks(data) if t in _COPY_CHUNKS]
    strips = []
    for top, bottom in ranges:
        if not 0 <= top < bottom <= info.height:
            raise ValueError(f"invalid row range {top}-{bottom} for height {info.height}")
        strips.append(encode_png(replace(info, height=bottom - top), rows[top:bottom], extra))
    return strips
