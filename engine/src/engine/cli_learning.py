"""CLI commands for learning from edits (Phase 5): ``embed``, ``stats``, ``learn``.

Learned suggestions are approved or rejected with ``engine approve l<id>`` /
``engine reject l<id>`` (see ``cli.py``).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from contextlib import closing

from engine import db
from engine.config import Settings
from engine.memory import learning, store
from engine.memory.examples import MAX_VECTORS, EmbedReport, embed_client, embed_pending
from engine.translator.ollama_client import OllamaError


def _die(msg: str) -> int:
    print(f"error: {msg}", file=sys.stderr)
    return 1


def cmd_embed(args: argparse.Namespace, settings: Settings) -> int:
    """Embed the approved segments that have no (current) vector yet."""

    def progress(done: int, total: int) -> None:
        print(f"\r{done}/{total}", end="", file=sys.stderr, flush=True)

    async def run(conn) -> EmbedReport:
        client = embed_client(settings)
        return await embed_pending(conn, client, args.project, on_progress=progress)

    with closing(db.connect(settings.resolved_db_path)) as conn:
        if args.project is not None and db.get_project(conn, args.project) is None:
            return _die(f"project {args.project} not found")
        try:
            report = asyncio.run(run(conn))
        except OllamaError as exc:
            return _die(str(exc))
        total = conn.execute("SELECT COUNT(*) FROM segment_embeddings").fetchone()[0]
    if report.embedded:
        print(file=sys.stderr)
    print(
        f"Embedded {report.embedded} segment(s) with {settings.embed_model} on the CPU in "
        f"{report.seconds:.1f}s ({report.per_second:.1f}/s); {total} vectors stored."
    )
    if total > MAX_VECTORS:
        print(
            f"Note: more than {MAX_VECTORS} vectors; example search in pure Python is getting "
            "slow (sqlite-vec would help).",
            file=sys.stderr,
        )
    return 0


def cmd_stats(args: argparse.Namespace, settings: Settings) -> int:
    """Edit rate per chapter: the falling line that shows learning works."""
    with closing(db.connect(settings.resolved_db_path)) as conn:
        if db.get_project(conn, args.project) is None:
            return _die(f"project {args.project} not found")
        stats = learning.chapter_stats(conn, args.project)
    print("#\tapproved\tunchanged\tedit rate\ttitle")
    for s in stats:
        rate = "—" if s.edit_rate is None else f"{s.edit_rate:.1%}"
        share = "—" if s.unchanged_share is None else f"{s.unchanged_share:.0%}"
        print(f"{s.number}\t{s.approved}\t{s.unchanged} ({share})\t{rate}\t{s.title}")
    approved = sum(s.approved for s in stats)
    unchanged = sum(s.unchanged for s in stats)
    if approved:
        print(
            f"\n{approved} approved segment(s), {unchanged} ({unchanged / approved:.0%}) "
            "approved without changes.",
            file=sys.stderr,
        )
    return 0


def cmd_learn(args: argparse.Namespace, settings: Settings) -> int:
    """Recompute learned suggestions from the approved edits and list them."""
    with closing(db.connect(settings.resolved_db_path)) as conn:
        if db.get_project(conn, args.project) is None:
            return _die(f"project {args.project} not found")
        items = learning.analyse(conn, args.project, min_count=args.min_count)
        pairs = {p.segment_id: p for p in learning.edit_pairs(conn, project_id=args.project)}
    if not items:
        print("No learned suggestions (a substitution must appear in "
              f"{args.min_count} or more approved segments).")  # fmt: skip
        return 0
    for item in items:
        print(f"l{item.id}\t{item.kind}\t{describe(item)}")
        if args.examples:
            for sid in item.examples[:3]:
                if sid in pairs:
                    print(f"\t  EN: {pairs[sid].source_text[:120]}")
    print(
        "\nApprove: engine approve l<id> [--ar ...] [--keep-old]   Reject: engine reject l<id>",
        file=sys.stderr,
    )
    return 0


def describe(item: learning.Learned) -> str:
    """One line: the substitution, or for an update the entry and its two forms."""
    if item.kind == "update":
        what = "character" if item.target_kind == "characters" else "term"
        return (
            f"update {what} {item.target_en}: «{item.target_old}» → «{item.target_new}» "
            f"(×{item.count}; --keep-old keeps «{item.target_old}» accepted)"
        )
    en = f"{item.en} ← " if item.en else ""
    return f"{en}«{item.machine_ar}» → «{item.final_ar}» (×{item.count})"


def approve_learned(conn, learned_id: int, ar: str | None, keep_old: bool = False) -> int:
    try:
        entry = learning.approve(conn, learned_id, ar=ar, keep_old=keep_old)
    except KeyError as exc:
        return _die(str(exc.args[0]))
    except store.InvalidEntryError as exc:
        return _die(f"{exc} (edit it in the app, or add it with `engine glossary add`)")
    print(f"approved: {store.kind_of(entry)} {store.to_dict(entry)}")
    return 0


def reject_learned(conn, learned_id: int) -> int:
    try:
        item = learning.reject(conn, learned_id)
    except KeyError as exc:
        return _die(str(exc.args[0]))
    print(f"rejected: «{item.machine_ar}» → «{item.final_ar}»")
    return 0


def add_learning_parsers(sub) -> None:
    p = sub.add_parser("embed", help="embed approved segments for example retrieval (CPU)")
    p.add_argument("-p", "--project", type=int, help="project id (default: all projects)")
    p.set_defaults(func=cmd_embed)

    p = sub.add_parser("stats", help="edit rate per chapter (falling = learning works)")
    p.add_argument("-p", "--project", type=int, required=True)
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("learn", help="suggestions learned from your edits (glossary/phrase/style)")
    p.add_argument("-p", "--project", type=int, required=True)
    p.add_argument("--min-count", type=int, default=learning.MIN_COUNT, help="default 3")
    p.add_argument("--examples", action="store_true", help="show example sources")
    p.set_defaults(func=cmd_learn)
