"""Plain-text export: UTF-8, LF line endings, paragraphs separated by a blank line."""

from __future__ import annotations

from pathlib import Path

from engine.export import MARK, Book


def render_txt(book: Book) -> str:
    lines = [book.title]
    byline = " — ".join(x for x in (book.original_title, book.author) if x)
    if byline:
        lines.append(byline)
    for chapter in book.chapters:
        lines += ["", "", chapter.title, ""]
        for block in chapter.blocks:
            marked = block.unreviewed and block.kind != "missing"
            lines += [f"[{MARK}] {block.text}" if marked else block.text, ""]
    return "\n".join(lines).rstrip("\n") + "\n"


def write_txt(book: Book, path: Path) -> None:
    path.write_text(render_txt(book), encoding="utf-8", newline="\n")
