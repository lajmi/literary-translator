"""CLI commands ``export`` and ``search`` (Phase 6)."""

from __future__ import annotations

import argparse
import sys
from contextlib import closing
from pathlib import Path

from engine import db, search
from engine.config import Settings
from engine.export import FORMATS, UNREVIEWED, ExportError, collect, default_file_name, export


def _die(msg: str) -> int:
    print(f"error: {msg}", file=sys.stderr)
    return 1


def cmd_export(args: argparse.Namespace, settings: Settings) -> int:
    """Write a novel or a chapter range as TXT, DOCX or EPUB."""
    with closing(db.connect(settings.resolved_db_path)) as conn:
        try:
            book = collect(conn, args.project, args.first, args.last, args.unreviewed)
            total = len(db.list_chapters(conn, args.project))
            first, last = book.chapters[0].number, book.chapters[-1].number
            out = (
                Path(args.out)
                if args.out
                else Path(default_file_name(book, args.format, first, last, total))
            )
            if out.is_dir():
                out = out / default_file_name(book, args.format, first, last, total)
            report = export(
                conn,
                args.project,
                args.format,
                out,
                first=args.first,
                last=args.last,
                unreviewed=args.unreviewed,
            )
        except ExportError as exc:
            return _die(str(exc))
    print(f"Wrote {out} ({args.format}): chapters {report.first}–{report.last}, "
          f"{report.paragraphs} paragraphs.")  # fmt: skip
    notes = []
    if report.unreviewed:
        notes.append(f"{report.unreviewed} unreviewed (marked)" if args.unreviewed == "mark"
                     else f"{report.unreviewed} unreviewed")  # fmt: skip
    if report.omitted:
        notes.append(f"{report.omitted} unreviewed left out")
    if report.untranslated:
        notes.append(f"{report.untranslated} not translated yet")
    if notes:
        print("Note: " + "; ".join(notes) + ".", file=sys.stderr)
    return 0


def _highlight(text: str, marks) -> str:
    out, at = [], 0
    for start, end in marks:
        out += [text[at:start], "[", text[start:end], "]"]
        at = end
    return "".join([*out, text[at:]])


def cmd_search(args: argparse.Namespace, settings: Settings) -> int:
    with closing(db.connect(settings.resolved_db_path)) as conn:
        if db.get_project(conn, args.project) is None:
            return _die(f"project {args.project} not found")
        results = search.search(conn, args.project, args.query, limit=args.limit)
    for h in results.hits:
        text = (
            _highlight(h.source, h.source_marks)
            if results.lang == "en"
            else _highlight(h.translation, h.translation_marks)
        )
        print(
            f"ch {h.chapter_number} §{h.position + 1}\tseg {h.segment_id}\t{' '.join(text.split())}"
        )
    shown = len(results.hits)
    more = f" (showing {shown})" if shown < results.total else ""
    side = "English source" if results.lang == "en" else "Arabic translation"
    print(f"\n{results.total} match(es) in the {side}{more}.", file=sys.stderr)
    return 0


def add_export_parsers(sub) -> None:
    p = sub.add_parser("export", help="export the novel or a chapter range (txt, docx, epub)")
    p.add_argument("-p", "--project", type=int, required=True)
    p.add_argument("--format", choices=FORMATS, required=True)
    p.add_argument("--from", dest="first", type=int, help="first chapter number (1-based)")
    p.add_argument("--to", dest="last", type=int, help="last chapter number (inclusive)")
    p.add_argument("--out", help="output file or folder (default: <title>.<format> here)")
    p.add_argument(
        "--unreviewed",
        choices=UNREVIEWED,
        default="mark",
        help="paragraphs nobody approved or edited: mark (default), plain, or omit",
    )
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("search", help="search a project (English source or Arabic translation)")
    p.add_argument("-p", "--project", type=int, required=True)
    p.add_argument("query", help='words (all must match), "a phrase" in quotes')
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_search)
