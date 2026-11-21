"""Export a novel (or a range of chapters) as TXT, DOCX or EPUB.

``collect`` turns the database into a format-independent ``Book``; the writers in
``txt``, ``docx`` and ``epub`` only lay it out. The text of a paragraph is its
final text, else the machine draft. Rules:

- A paragraph is *reviewed* if a human approved or edited it. The others are
  "unreviewed" and handled by ``unreviewed``: ``mark`` (default) includes them
  with a visible marker, ``plain`` includes them as is, ``omit`` leaves them out.
  Untranslated paragraphs (pending/failed, no text) are shown as a marked gap
  with ``mark`` and left out otherwise.
- A chapter's leading heading segment becomes its title (its translation, else
  the chapter title). Later headings stay headings.
- Scene breaks (``***``, ``* * *``: no letters) are kept as written.
- Text is never rewritten: « » dialogue and line breaks are preserved.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from engine import db
from engine.translator.segmenter import is_translatable

Format = Literal["txt", "docx", "epub"]
FORMATS: tuple[str, ...] = ("txt", "docx", "epub")
Unreviewed = Literal["mark", "plain", "omit"]
UNREVIEWED: tuple[str, ...] = ("mark", "plain", "omit")
REVIEWED_STATUSES = ("approved", "edited")
MARK = "غير مُراجَع"  # shown before unreviewed paragraphs
MISSING = "[فقرة لم تُترجَم بعد]"  # placeholder for untranslated paragraphs ("mark")

BlockKind = Literal["paragraph", "heading", "scene_break", "missing"]


class ExportError(ValueError):
    """Invalid export request (unknown project, empty range, bad format)."""


@dataclass(frozen=True)
class Block:
    kind: BlockKind
    text: str
    dialogue: bool = False
    unreviewed: bool = False  # include a visible marker


@dataclass(frozen=True)
class ChapterOut:
    number: int  # 1-based among visible chapters
    title: str
    blocks: tuple[Block, ...]


@dataclass(frozen=True)
class Book:
    project_id: int
    title: str
    author: str
    original_title: str
    created_at: str
    chapters: tuple[ChapterOut, ...]


@dataclass
class Report:
    path: Path | None = None
    chapters: int = 0
    paragraphs: int = 0  # paragraphs written (including unreviewed ones)
    unreviewed: int = 0  # unreviewed paragraphs written
    omitted: int = 0  # unreviewed paragraphs left out
    untranslated: int = 0  # paragraphs with no translation yet
    first: int = 0
    last: int = 0
    warnings: list[str] = field(default_factory=list)


def collect(
    conn: sqlite3.Connection,
    project_id: int,
    first: int | None = None,
    last: int | None = None,
    unreviewed: Unreviewed = "mark",
    report: Report | None = None,
) -> Book:
    """The visible chapters ``first``..``last`` (1-based, inclusive; default all)
    of a project, ready to write. Counts go to ``report``."""
    if unreviewed not in UNREVIEWED:
        raise ExportError(f"unreviewed must be one of {UNREVIEWED}")
    project = db.get_project(conn, project_id)
    if project is None:
        raise ExportError(f"project {project_id} not found")
    chapters = db.list_chapters(conn, project_id)
    if not chapters:
        raise ExportError("the project has no chapters")
    first = 1 if first is None else first
    last = len(chapters) if last is None else last
    if not 1 <= first <= last <= len(chapters):
        raise ExportError(f"chapter range must be within 1..{len(chapters)} (got {first}..{last})")
    report = report if report is not None else Report()
    report.first, report.last = first, last
    out = []
    for number in range(first, last + 1):
        chapter = chapters[number - 1]
        out.append(_chapter(conn, chapter, number, unreviewed, report))
    report.chapters = len(out)
    return Book(
        project.id,
        project.title,
        project.author,
        project.original_title,
        project.created_at,
        tuple(out),
    )


def _chapter(
    conn: sqlite3.Connection,
    chapter: db.Chapter,
    number: int,
    unreviewed: Unreviewed,
    report: Report,
) -> ChapterOut:
    title = chapter.title
    blocks: list[Block] = []
    for i, seg in enumerate(db.list_segments(conn, chapter.id)):
        text = (seg.final_text if seg.final_text is not None else seg.machine_text) or ""
        if not is_translatable(seg.source_text):
            if seg.source_text.strip():
                blocks.append(Block("scene_break", seg.source_text.strip()))
            continue
        reviewed = seg.status in REVIEWED_STATUSES
        if seg.kind == "heading" and i == 0:
            if text.strip() and (reviewed or unreviewed != "omit"):
                title = text.strip()
            continue
        if not text.strip():
            report.untranslated += 1
            if unreviewed == "mark":
                blocks.append(Block("missing", MISSING, unreviewed=True))
            continue
        if not reviewed and unreviewed == "omit":
            report.omitted += 1
            continue
        if seg.kind == "heading":
            blocks.append(Block("heading", text.strip()))
            continue
        marked = not reviewed and unreviewed == "mark"
        blocks.append(Block("paragraph", text.strip(), seg.kind == "dialogue", marked))
        report.paragraphs += 1
        report.unreviewed += not reviewed
    return ChapterOut(number, title, tuple(blocks))


def default_file_name(book: Book, fmt: str, first: int, last: int, total: int) -> str:
    """``<title>.<fmt>``, with the chapter range if it isn't the whole novel;
    characters that are invalid in Windows/Linux file names are replaced."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", book.title).strip(" .") or "novel"
    if (first, last) != (1, total):
        name += f" ({first}-{last})" if first != last else f" ({first})"
    return f"{name}.{fmt}"


def export(
    conn: sqlite3.Connection,
    project_id: int,
    fmt: Format,
    path: Path,
    *,
    first: int | None = None,
    last: int | None = None,
    unreviewed: Unreviewed = "mark",
) -> Report:
    """Write chapters ``first``..``last`` of a project to ``path`` in ``fmt``."""
    if fmt not in FORMATS:
        raise ExportError(f"format must be one of {FORMATS}")
    report = Report(path=Path(path))
    book = collect(conn, project_id, first, last, unreviewed, report)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "txt":
        from engine.export.txt import write_txt

        write_txt(book, path)
    elif fmt == "docx":
        from engine.export.word import write_docx

        write_docx(book, path)
    else:
        from engine.export.epub import write_epub

        write_epub(book, path)
    return report
