"""PDF pages: extracted text and a rendered PNG of each page.

Uses pypdfium2 (Google's PDFium in a prebuilt wheel for Linux, Windows and
macOS; no compiler, no Pillow). Rendered pixels are written as PNG with our own
stdlib encoder (``fileio.png``).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from statistics import quantiles

import pypdfium2 as pdfium

from engine.fileio.png import PngInfo, encode_png

RENDER_SCALE = 2.0  # 144 dpi: readable for the vision model and on screen
_END = re.compile(r"""[.!?…:;"'”’»)\]]\s*$""")
_PAGE_NUMBER = re.compile(r"^\s*(?:page\s*)?\d{1,4}\s*$", re.IGNORECASE)


class PdfError(ValueError):
    """Not a readable PDF (corrupt or encrypted)."""


@dataclass(frozen=True)
class PdfPageContent:
    number: int  # 1-based
    text: str  # extracted text, paragraphs separated by blank lines ("" if none)
    png: bytes  # the rendered page


def render_png(page: pdfium.PdfPage, scale: float = RENDER_SCALE) -> bytes:
    bitmap = page.render(scale=scale, rev_byteorder=True)  # RGB(A), top row first
    channels = bitmap.n_channels
    color_type = {3: 2, 4: 6}[channels]
    raw = bytes(bitmap.buffer)
    row_bytes = bitmap.width * channels
    rows = [raw[y * bitmap.stride : y * bitmap.stride + row_bytes] for y in range(bitmap.height)]
    return encode_png(PngInfo(bitmap.width, bitmap.height, 8, color_type, 0), rows)


def text_to_paragraphs(text: str) -> str:
    """Rebuild paragraphs from a PDF page's hard-wrapped lines.

    A line ends a paragraph if it is blank, or clearly shorter than the page's
    typical line and ends with sentence punctuation. Hyphenated line breaks are
    joined; lone page numbers are dropped.
    """
    lines = [ln.strip() for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    lines = [ln for ln in lines if not _PAGE_NUMBER.match(ln)]
    lengths = [len(ln) for ln in lines if ln]
    if not lengths:
        return ""
    typical = quantiles(lengths, n=10)[-1] if len(lengths) >= 2 else lengths[0]
    paragraphs: list[str] = []
    current = ""
    for line in lines:
        if not line:
            if current:
                paragraphs.append(current)
                current = ""
            continue
        if current.endswith("-") and line[:1].islower():
            current = current[:-1] + line
        else:
            current = f"{current} {line}" if current else line
        if len(line) < 0.75 * typical and _END.search(line):
            paragraphs.append(current)
            current = ""
    if current:
        paragraphs.append(current)
    return "\n\n".join(paragraphs)


def read_pdf(source: Path | bytes) -> Iterator[PdfPageContent]:
    """Each page's extracted text (as paragraphs) and its rendering."""
    try:
        doc = pdfium.PdfDocument(str(source) if isinstance(source, Path) else source)
    except pdfium.PdfiumError as exc:
        raise PdfError(f"cannot open PDF: {exc}") from exc
    try:
        for i in range(len(doc)):
            page = doc[i]
            textpage = page.get_textpage()
            text = text_to_paragraphs(textpage.get_text_bounded())
            png = render_png(page)
            textpage.close()
            page.close()
            yield PdfPageContent(i + 1, text, png)
    finally:
        doc.close()
