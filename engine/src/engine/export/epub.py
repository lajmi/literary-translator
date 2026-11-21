"""EPUB 3 export, written with the standard library (zipfile), right-to-left.

Layout of the file:

    mimetype                      first entry, stored uncompressed
    META-INF/container.xml        points to the package document
    OEBPS/content.opf             metadata (language ar), manifest, spine
                                  (page-progression-direction="rtl")
    OEBPS/nav.xhtml               EPUB 3 table of contents
    OEBPS/toc.ncx                 EPUB 2 table of contents (older readers)
    OEBPS/style.css               dir/text styles and the embedded Amiri
    OEBPS/fonts/*.woff            Amiri (Arabic + Latin subsets, 400/700), OFL
    OEBPS/title.xhtml             title page
    OEBPS/chapter-NNN.xhtml       one file per chapter

Every XHTML document has ``xml:lang="ar" dir="rtl"``. The identifier is a UUID
derived from the project, so re-exports of the same novel are the same book for
readers.
"""

from __future__ import annotations

import uuid
import zipfile
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from xml.sax.saxutils import escape

from engine.export import MARK, Block, Book, ChapterOut

FONT_FILES = (
    "amiri-arabic-400-normal.woff",
    "amiri-latin-400-normal.woff",
    "amiri-arabic-700-normal.woff",
    "amiri-latin-700-normal.woff",
)
FONT_MEDIA_TYPE = "font/woff"

CSS = """
html, body { direction: rtl; }
body { font-family: "Amiri", serif; line-height: 1.9; text-align: justify; margin: 0 4%; }
h1, h2 { font-weight: 700; text-align: center; line-height: 1.5; }
h1 { font-size: 1.6em; margin: 2em 0 1.2em; page-break-after: avoid; }
h2 { font-size: 1.25em; margin: 1.5em 0 0.8em; }
p { margin: 0 0 0.55em; text-indent: 1.2em; }
p.scene-break { text-align: center; text-indent: 0; margin: 1.2em 0; letter-spacing: 0.3em; }
p.unreviewed { color: #555555; }
p.missing { color: #777777; text-align: center; text-indent: 0; }
span.mark { font-size: 0.7em; border: 1px solid #999999; border-radius: 0.3em;
            padding: 0 0.3em; margin-left: 0.4em; text-indent: 0; }
.title-page { text-align: center; margin-top: 30%; }
.title-page h1 { font-size: 2.2em; margin: 0 0 0.6em; }
.title-page p { text-align: center; text-indent: 0; color: #444444; }
nav ol { list-style: none; padding: 0; }
"""


def book_id(book: Book) -> str:
    return str(
        uuid.uuid5(uuid.NAMESPACE_URL, f"literary-translator:{book.project_id}:{book.created_at}")
    )


def _text(text: str) -> str:
    """Escaped text with line breaks kept."""
    return "<br/>".join(escape(line) for line in text.split("\n"))


def _xhtml(title: str, body: str, extra_ns: str = "") -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"'
        f'{extra_ns} xml:lang="ar" lang="ar" dir="rtl">\n<head>\n<meta charset="UTF-8"/>\n'
        f"<title>{escape(title)}</title>\n"
        '<link rel="stylesheet" type="text/css" href="style.css"/>\n</head>\n'
        f"<body>\n{body}\n</body>\n</html>\n"
    )


def _block(block: Block) -> str:
    if block.kind == "scene_break":
        return f'<p class="scene-break">{_text(block.text)}</p>'
    if block.kind == "heading":
        return f"<h2>{_text(block.text)}</h2>"
    if block.kind == "missing":
        return f'<p class="missing">{_text(block.text)}</p>'
    if block.unreviewed:
        return f'<p class="unreviewed"><span class="mark">{MARK}</span>{_text(block.text)}</p>'
    return f"<p>{_text(block.text)}</p>"


def chapter_file(chapter: ChapterOut) -> str:
    return f"chapter-{chapter.number:03d}.xhtml"


def _chapter(chapter: ChapterOut) -> str:
    body = "\n".join(_block(b) for b in chapter.blocks)
    return _xhtml(
        chapter.title,
        f'<section epub:type="chapter" role="doc-chapter">\n'
        f"<h1>{_text(chapter.title)}</h1>\n{body}\n</section>",
    )


def _title_page(book: Book) -> str:
    lines = [f"<h1>{escape(book.title)}</h1>"]
    if book.original_title:
        lines.append(f'<p lang="en" dir="ltr">{escape(book.original_title)}</p>')
    if book.author:
        lines.append(f"<p>{escape(book.author)}</p>")
    body = (
        '<section epub:type="titlepage" class="title-page">\n' + "\n".join(lines) + "\n</section>"
    )
    return _xhtml(book.title, body)


def _nav(book: Book) -> str:
    items = "\n".join(
        f'<li><a href="{chapter_file(c)}">{escape(c.title)}</a></li>' for c in book.chapters
    )
    return _xhtml(
        "المحتويات",
        f'<nav epub:type="toc" id="toc" role="doc-toc">\n<h1>المحتويات</h1>\n<ol>\n{items}\n</ol>\n'
        "</nav>",
    )


def _ncx(book: Book, identifier: str) -> str:
    points = "\n".join(
        f'<navPoint id="nav-{c.number}" playOrder="{i}"><navLabel><text>{escape(c.title)}</text>'
        f'</navLabel><content src="{chapter_file(c)}"/></navPoint>'
        for i, c in enumerate(book.chapters, start=1)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1" xml:lang="ar">\n'
        f'<head><meta name="dtb:uid" content="urn:uuid:{identifier}"/>'
        '<meta name="dtb:depth" content="1"/><meta name="dtb:totalPageCount" content="0"/>'
        '<meta name="dtb:maxPageNumber" content="0"/></head>\n'
        f"<docTitle><text>{escape(book.title)}</text></docTitle>\n"
        f"<navMap>\n{points}\n</navMap>\n</ncx>\n"
    )


def _opf(book: Book, identifier: str, modified: str) -> str:
    meta = [
        f'<dc:identifier id="book-id">urn:uuid:{identifier}</dc:identifier>',
        f"<dc:title>{escape(book.title)}</dc:title>",
        "<dc:language>ar</dc:language>",
        f'<meta property="dcterms:modified">{modified}</meta>',
    ]
    if book.author:
        meta.append(f"<dc:creator>{escape(book.author)}</dc:creator>")
    if book.original_title:
        meta.append(f'<dc:source xml:lang="en">{escape(book.original_title)}</dc:source>')
    manifest = [
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
        '<item id="css" href="style.css" media-type="text/css"/>',
        '<item id="title" href="title.xhtml" media-type="application/xhtml+xml"/>',
    ]
    manifest += [
        f'<item id="font-{i}" href="fonts/{name}" media-type="{FONT_MEDIA_TYPE}"/>'
        for i, name in enumerate(FONT_FILES, start=1)
    ]
    manifest += [
        f'<item id="ch-{c.number}" href="{chapter_file(c)}" media-type="application/xhtml+xml"/>'
        for c in book.chapters
    ]
    spine = ['<itemref idref="title"/>', '<itemref idref="nav" linear="no"/>']
    spine += [f'<itemref idref="ch-{c.number}"/>' for c in book.chapters]
    nl = "\n  "
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" '
        'unique-identifier="book-id" xml:lang="ar" dir="rtl">\n'
        f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n  {nl.join(meta)}\n</metadata>\n'
        f"<manifest>\n  {nl.join(manifest)}\n</manifest>\n"
        f'<spine toc="ncx" page-progression-direction="rtl">\n  {nl.join(spine)}\n</spine>\n'
        "</package>\n"
    )


CONTAINER = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
    '<rootfiles><rootfile full-path="OEBPS/content.opf" '
    'media-type="application/oebps-package+xml"/></rootfiles>\n</container>\n'
)


def write_epub(book: Book, path: Path, modified: datetime | None = None) -> None:
    identifier = book_id(book)
    stamp = (modified or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fonts = resources.files("engine.export") / "fonts"
    css = (fonts / "fonts.css").read_text(encoding="utf-8") + CSS
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", zipfile.ZIP_STORED)

        def put(name: str, data: str | bytes) -> None:
            z.writestr(name, data, zipfile.ZIP_DEFLATED)

        put("META-INF/container.xml", CONTAINER)
        put("OEBPS/content.opf", _opf(book, identifier, stamp))
        put("OEBPS/nav.xhtml", _nav(book))
        put("OEBPS/toc.ncx", _ncx(book, identifier))
        put("OEBPS/style.css", css)
        put("OEBPS/title.xhtml", _title_page(book))
        for name in FONT_FILES:
            z.writestr(f"OEBPS/fonts/{name}", (fonts / name).read_bytes(), zipfile.ZIP_STORED)
        for chapter in book.chapters:
            put(f"OEBPS/{chapter_file(chapter)}", _chapter(chapter))
