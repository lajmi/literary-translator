"""Import one or more files as chapters (API and CLI).

Supported: .txt, .docx, .png (vision model), .pdf (text layer, or the vision
model for pages with too little text), and images the app has converted to PNG
(JPG/WebP). Files are taken in natural filename order ("page2" before
"page10"). Mode "one_chapter" concatenates them into one chapter;
"chapter_per_file" makes one chapter per file.

Every page of an image or PDF is stored as a PNG (``<data dir>/images``) and
recorded in ``chapter_sources`` so the app can show the original page.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from engine import db, ocr
from engine.config import Settings
from engine.fileio import UnsupportedFileError, load_chapter
from engine.fileio.importer import OTHER_IMAGE_SUFFIXES
from engine.fileio.pdf import read_pdf
from engine.fileio.png import png_info
from engine.translator.ollama_client import OllamaClient
from engine.translator.segmenter import segment_chapter

Mode = Literal["one_chapter", "chapter_per_file"]
SOURCE_TYPE = {".txt": "txt", ".docx": "docx", ".png": "image", ".pdf": "pdf"}
MIN_PAGE_LETTERS = 40  # a PDF page with fewer extracted letters is read by the vision model
PDF_OCR_MAX_RATIO = 1.0  # tile PDF pages taller than wide (book pages) for the vision model
_SENTENCE_END = re.compile(r"""[.!?…"'”’»)\]]\s*$""")


@dataclass(frozen=True)
class ImportItem:
    """A file by path, or an image already converted to PNG by the app."""

    name: str
    path: Path | None = None
    png: bytes | None = None

    @property
    def suffix(self) -> str:
        return ".png" if self.png is not None else Path(self.name).suffix.lower()


@dataclass
class Page:
    original_name: str
    png: bytes | None
    method: str  # text | ocr


@dataclass
class FileText:
    item: ImportItem
    text: str
    pages: list[Page] = field(default_factory=list)

    @property
    def source_type(self) -> str:
        return SOURCE_TYPE[self.item.suffix]


def images_dir(settings: Settings) -> Path:
    """Page images of imported chapters, next to the database."""
    return settings.resolved_db_path.parent / "images"


def natural_key(name: str) -> list[Any]:
    """Sort key so that "ch2" < "ch10" (case-insensitive)."""
    return [int(t) if t.isdigit() else t.casefold() for t in re.split(r"(\d+)", Path(name).name)]


def check_items(items: Sequence[ImportItem]) -> None:
    """Raise before any work starts if a file is missing or unsupported."""
    for it in items:
        if it.suffix in OTHER_IMAGE_SUFFIXES:
            raise UnsupportedFileError(
                f"{it.name}: convert {it.name} to PNG first "
                "(the desktop app converts JPG/WebP automatically)"
            )
        if it.suffix not in SOURCE_TYPE:
            raise UnsupportedFileError(
                f"{it.name}: unsupported type; use .txt, .docx, .png, .pdf "
                "(JPG/WebP are converted to PNG by the app)"
            )
        if it.png is None and (it.path is None or not it.path.is_file()):
            raise FileNotFoundError(f"No such file: {it.path or it.name}")
        if it.suffix == ".png":  # reject broken images before contacting the model
            png_info(it.png if it.png is not None else it.path.read_bytes())  # type: ignore[union-attr]


def needs_vision(items: Sequence[ImportItem]) -> bool:
    return any(it.suffix in (".png", ".pdf") for it in items)


def join_pages(texts: Sequence[str]) -> str:
    """Join page texts; a page ending mid-sentence continues on the next page."""
    out = ""
    for text in (t.strip() for t in texts):
        if not text:
            continue
        if out and not _SENTENCE_END.search(out) and text[:1].islower():
            out += " " + text
        else:
            out = f"{out}\n\n{text}" if out else text
    return out


async def read_item(
    item: ImportItem,
    client: OllamaClient | None,
    events: list[dict],
    on_tile: Callable[[ocr.Tile], None] | None = None,
) -> FileText:
    """Text and pages of one file. Progress events are appended to ``events``."""
    if item.suffix in (".txt", ".docx"):
        _, text = load_chapter(item.path)  # type: ignore[arg-type]
        return FileText(item, text)
    if item.suffix == ".png":
        data = item.png if item.png is not None else item.path.read_bytes()  # type: ignore[union-attr]
        text = await ocr.transcribe_png(client, data, on_tile=on_tile)  # type: ignore[arg-type]
        events.append({"event": "page", "name": item.name, "page": 1, "method": "ocr"})
        return FileText(item, text, [Page(item.name, data, "ocr")])
    # PDF
    pages: list[Page] = []
    texts: list[str] = []
    for page in read_pdf(item.path):  # type: ignore[arg-type]
        letters = sum(ch.isalpha() for ch in page.text)
        if letters >= MIN_PAGE_LETTERS:
            texts.append(page.text)
            pages.append(Page(item.name, page.png, "text"))
        else:  # scanned page (or nearly empty): read it like a screenshot
            text = await ocr.transcribe_png(
                client,  # type: ignore[arg-type]
                page.png,
                max_ratio=PDF_OCR_MAX_RATIO,
                on_tile=on_tile,
            )
            texts.append(text)
            pages.append(Page(item.name, page.png, "ocr"))
        events.append(
            {"event": "page", "name": item.name, "page": page.number, "method": pages[-1].method}
        )
    return FileText(item, join_pages(texts), pages)


def store_chapter(
    conn: sqlite3.Connection,
    project_id: int,
    title: str | None,
    files: Sequence[FileText],
    images_dir: Path,
) -> tuple[db.Chapter, int]:
    """Create one chapter from ``files`` (in order) and store their pages.
    Returns the chapter and its number of segments."""
    text = join_pages([f.text for f in files])
    segments = segment_chapter(text)
    if not segments:
        raise ValueError(f"{', '.join(f.item.name for f in files)}: no text found")
    default = segments[0].text if segments[0].kind == "heading" else Path(files[0].item.name).stem
    types = {f.source_type for f in files}
    source_type = types.pop() if len(types) == 1 else "mixed"
    chapter = db.create_chapter(conn, project_id, title or default, segments, source_type)
    sources: list[db.ChapterSource] = []
    # one source entry per page (images, PDF pages) or per text file
    pages = [p for f in files for p in (f.pages or [Page(f.item.name, None, "text")])]
    for n, page in enumerate(pages, start=1):
        name = None
        if page.png is not None:
            images_dir.mkdir(parents=True, exist_ok=True)
            name = f"chapter-{chapter.id}-p{n}.png"
            (images_dir / name).write_bytes(page.png)
        sources.append(db.ChapterSource(n, page.original_name, name, page.method))
    db.add_chapter_sources(conn, chapter.id, sources)
    if sources and sources[0].file_name:  # keeps GET /chapters/{id}/image working
        db.set_chapter_image(conn, chapter.id, sources[0].file_name)
    return chapter, len(segments)


async def import_files(
    conn: sqlite3.Connection,
    project_id: int,
    items: Sequence[ImportItem],
    mode: Mode,
    client: OllamaClient | None,
    images_dir: Path,
    title: str | None = None,
    on_tile: Callable[[ocr.Tile], None] | None = None,
) -> AsyncIterator[dict]:
    """Import ``items`` and yield progress events:
    file, page, chapter (created), error (one file failed; others continue), done."""
    ordered = sorted(items, key=lambda it: natural_key(it.name))
    read: list[FileText] = []
    created: list[dict] = []
    for i, item in enumerate(ordered, start=1):
        yield {"event": "file", "index": i, "total": len(ordered), "name": item.name}
        events: list[dict] = []
        try:
            content = await read_item(item, client, events, on_tile)
        except Exception as exc:  # one bad file must not lose the others
            for ev in events:
                yield ev
            yield {"event": "error", "name": item.name, "detail": str(exc)}
            continue
        for ev in events:
            yield ev
        if mode == "chapter_per_file":
            try:
                chapter, n = store_chapter(conn, project_id, None, [content], images_dir)
            except ValueError as exc:
                yield {"event": "error", "name": item.name, "detail": str(exc)}
                continue
            created.append({"id": chapter.id, "title": chapter.title, "segment_count": n})
            yield {"event": "chapter", **created[-1]}
        else:
            read.append(content)
    if mode == "one_chapter" and read:
        try:
            chapter, n = store_chapter(conn, project_id, title, read, images_dir)
            created.append({"id": chapter.id, "title": chapter.title, "segment_count": n})
            yield {"event": "chapter", **created[-1]}
        except ValueError as exc:
            yield {"event": "error", "name": "", "detail": str(exc)}
    yield {"event": "done", "chapters": created}
