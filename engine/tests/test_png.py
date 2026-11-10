import random
import struct
import zlib
from dataclasses import replace

import pytest

from engine.fileio.png import (
    SIGNATURE,
    ImageError,
    PngInfo,
    _chunk,
    decode_rows,
    encode_png,
    png_info,
    split_png,
)


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else (b if pb <= pc else c)


def _filter_row(ftype: int, row: bytes, prev: bytes, bpp: int) -> bytes:
    """Reference PNG filter (spec section 9), independent of the decoder."""
    out = bytearray()
    for i, x in enumerate(row):
        a = row[i - bpp] if i >= bpp else 0
        b = prev[i]
        c = prev[i - bpp] if i >= bpp else 0
        pred = [0, a, b, (a + b) // 2, _paeth(a, b, c)][ftype]
        out.append((x - pred) & 0xFF)
    return bytes(out)


def make_png(info: PngInfo, rows: list[bytes], filters: list[int], extra=()) -> bytes:
    """Encode with chosen filter types per row (the engine itself only writes type 0)."""
    bpp = info.filter_bpp
    prev = bytes(info.row_bytes)
    data = b""
    for row, f in zip(rows, filters, strict=True):
        data += bytes([f]) + _filter_row(f, row, prev, bpp)
        prev = row
    ihdr = struct.pack(
        ">IIBBBBB", info.width, info.height, info.bit_depth, info.color_type, 0, 0, 0
    )
    return (
        SIGNATURE
        + _chunk(b"IHDR", ihdr)
        + b"".join(_chunk(t, b) for t, b in extra)
        + _chunk(b"IDAT", zlib.compress(data))
        + _chunk(b"IEND", b"")
    )


def random_rows(info: PngInfo, seed: int = 1) -> list[bytes]:
    rnd = random.Random(seed)
    return [bytes(rnd.randrange(256) for _ in range(info.row_bytes)) for _ in range(info.height)]


@pytest.mark.parametrize(
    "info",
    [
        PngInfo(7, 9, 8, 6, 0),  # RGBA
        PngInfo(5, 6, 8, 2, 0),  # RGB
        PngInfo(9, 4, 8, 0, 0),  # grey
        PngInfo(6, 5, 8, 4, 0),  # grey + alpha
        PngInfo(4, 5, 16, 2, 0),  # 16-bit RGB
        PngInfo(13, 4, 1, 0, 0),  # 1-bit grey (row not byte aligned)
        PngInfo(5, 3, 4, 3, 0),  # 4-bit palette
    ],
)
@pytest.mark.parametrize("ftype", [0, 1, 2, 3, 4])
def test_decode_every_filter_and_format(info, ftype):
    rows = random_rows(info)
    _, decoded = decode_rows(make_png(info, rows, [ftype] * info.height))
    assert decoded == rows


def test_mixed_filters():
    info = PngInfo(11, 10, 8, 6, 0)
    rows = random_rows(info, seed=7)
    _, decoded = decode_rows(make_png(info, rows, [i % 5 for i in range(10)]))
    assert decoded == rows


def test_split_roundtrip_keeps_format_and_palette():
    info = PngInfo(6, 20, 8, 3, 0)
    rows = random_rows(info)
    plte = (b"PLTE", bytes(range(256)) * 3)
    trns = (b"tRNS", b"\x00\x80")
    data = make_png(info, rows, [4] * 20, extra=[plte, trns, (b"tEXt", b"k\x00v")])
    strips = split_png(data, [(0, 8), (6, 14), (12, 20)])
    for strip, (top, bottom) in zip(strips, [(0, 8), (6, 14), (12, 20)], strict=True):
        s_info, s_rows = decode_rows(strip)
        assert s_info == replace(info, height=bottom - top)
        assert s_rows == rows[top:bottom]
        assert b"PLTE" in strip and b"tRNS" in strip
        assert b"tEXt" not in strip  # only pixel-relevant chunks are copied


def test_encode_png_is_valid():
    info = PngInfo(3, 2, 8, 0, 0)
    data = encode_png(info, [b"\x00\x7f\xff", b"\x01\x02\x03"])
    assert decode_rows(data) == (info, [b"\x00\x7f\xff", b"\x01\x02\x03"])


def test_info_without_decoding():
    info = PngInfo(1250, 4000, 8, 6, 0)
    header = SIGNATURE + _chunk(
        b"IHDR", struct.pack(">IIBBBBB", 1250, 4000, 8, 6, 0, 0, 0)
    )  # no pixel data at all
    assert png_info(header) == info


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"\xff\xd8\xff\xe0 jpeg", "not a PNG"),
        (SIGNATURE + b"\x00\x00\x00\x0dIHDR", "truncated"),
    ],
)
def test_bad_files(data, message):
    with pytest.raises(ImageError, match=message):
        png_info(data)


def test_interlaced_rejected():
    ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 0, 0, 0, 1)
    data = (
        SIGNATURE
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(b""))
        + _chunk(b"IEND", b"")
    )
    with pytest.raises(ImageError, match="interlaced"):
        decode_rows(data)


def test_bad_range():
    info = PngInfo(2, 4, 8, 0, 0)
    data = make_png(info, random_rows(info), [0] * 4)
    with pytest.raises(ValueError):
        split_png(data, [(2, 9)])
