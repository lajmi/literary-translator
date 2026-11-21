"""Command-line interface: ``uv run engine <command> ...``."""

from __future__ import annotations

import argparse
import asyncio
import re
import shutil
import sys
import time
import unicodedata
from collections import Counter
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from engine import cli_learning, compare, db, importing, ocr, pipeline
from engine.api import purge_trash
from engine.cli_export import add_export_parsers
from engine.cli_learning import add_learning_parsers
from engine.config import Settings, SettingsError, settings_path
from engine.fileio import ImageError, UnsupportedFileError
from engine.memory import csvio, extract, learning, store
from engine.memory.context import build_context, load_memory
from engine.memory.examples import make_finder
from engine.memory.postchapter import after_chapter
from engine.memory.summary import SummaryError, summarize_chapter
from engine.translator.ollama_client import OllamaClient, OllamaError
from engine.translator.segmenter import DEFAULT_MAX_PARAGRAPHS, Segment


def _settings(args: argparse.Namespace) -> Settings:
    """Settings file + environment, overridden by command-line flags."""
    s = Settings.load()
    return Settings(
        ollama_url=args.ollama_url or s.ollama_url,
        model=args.model or s.model,
        num_ctx=getattr(args, "num_ctx", None) or s.num_ctx,
        context_budget=getattr(args, "context_budget", None) or s.context_budget,
        db_path=Path(args.db) if args.db else s.db_path,
    )


def _positive_int(value: str) -> int:
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return n


def _die(msg: str) -> int:
    print(f"error: {msg}", file=sys.stderr)
    return 1


def cmd_new_project(args: argparse.Namespace, settings: Settings) -> int:
    with closing(db.connect(settings.resolved_db_path)) as conn:
        p = db.create_project(conn, args.title)
    print(f"Created project {p.id}: {p.title}")
    return 0


def cmd_projects(args: argparse.Namespace, settings: Settings) -> int:
    with closing(db.connect(settings.resolved_db_path)) as conn:
        for p in db.list_projects(conn):
            print(f"{p.id}\t{p.title}")
            for ch in db.list_chapters(conn, p.id):
                print(f"  chapter {ch.id}\t{ch.title}")
    return 0


def _on_tile(t: ocr.Tile) -> None:
    where = f"tile {t.index + 1}/{t.count} (rows {t.top}-{t.bottom})" if t.count > 1 else "image"
    print(
        f"OCR {where}: {t.result.eval_count} tokens, {t.result.tokens_per_second:.1f} tok/s",
        file=sys.stderr,
        flush=True,
    )


def cmd_import(args: argparse.Namespace, settings: Settings) -> int:
    """Import one or more files (natural filename order) as chapters."""
    if args.vision_model:
        settings = replace(settings, vision_model=args.vision_model)
    items = [importing.ImportItem(Path(f).name, path=Path(f)) for f in args.files]
    try:
        importing.check_items(items)
    except (FileNotFoundError, UnsupportedFileError, ImageError) as exc:
        return _die(str(exc))

    async def run(conn) -> tuple[list[dict], int]:
        client = None
        if importing.needs_vision(items):
            client = ocr.vision_client(settings)
            await client.check()
            print(f"Reading images with {settings.vision_model}...", file=sys.stderr)
        created: list[dict] = []
        errors = 0
        async for ev in importing.import_files(
            conn,
            args.project_id,
            items,
            args.mode,
            client,
            importing.images_dir(settings),
            args.title,
            on_tile=_on_tile,
        ):
            if ev["event"] == "file" and len(items) > 1:
                print(f"[{ev['index']}/{ev['total']}] {ev['name']}", file=sys.stderr)
            elif ev["event"] == "page":
                print(f"  page {ev['page']}: {ev['method']}", file=sys.stderr)
            elif ev["event"] == "error":
                errors += 1
                print(f"error: {ev['name']}: {ev['detail']}", file=sys.stderr)
            elif ev["event"] == "chapter":
                created.append(ev)
        return created, errors

    with closing(db.connect(settings.resolved_db_path)) as conn:
        if db.get_project(conn, args.project_id) is None:
            return _die(f"project {args.project_id} not found")
        try:
            created, errors = asyncio.run(run(conn))
        except OllamaError as exc:
            return _die(str(exc))
        for ch in created:
            kinds = Counter(s.kind for s in db.list_segments(conn, ch["id"]))
            summary = f"{kinds['dialogue']} dialogue, {kinds['narration']} narration"
            if kinds["heading"]:
                summary += f", {kinds['heading']} heading"
            print(
                f"Imported chapter {ch['id']} '{ch['title']}': "
                f"{ch['segment_count']} segments ({summary})"
            )
    return 0 if created and not errors else 1


def cmd_chapters(args: argparse.Namespace, settings: Settings) -> int:
    with closing(db.connect(settings.resolved_db_path)) as conn:
        try:
            if args.action == "list":
                if db.get_project(conn, args.project) is None:
                    return _die(f"project {args.project} not found")
                for r in db.list_chapter_rows(conn, args.project):
                    done = r.counts.get("approved", 0)
                    print(
                        f"{r.number}\t{r.id}\t{r.title}\t{r.source_type or '-'}\t"
                        f"{done}/{r.total} approved\tadded {r.created_at}"
                    )
            elif args.action == "delete":
                db.delete_chapter(conn, args.chapter_id)
                print(f"chapter {args.chapter_id} moved to the trash ({db.TRASH_DAYS} days)")
            else:
                ch = db.restore_chapter(conn, args.chapter_id)
                print(f"restored chapter {ch.id} '{ch.title}'")
        except KeyError as exc:
            return _die(str(exc.args[0]))
    return 0


def cmd_trash(args: argparse.Namespace, settings: Settings) -> int:
    if args.action == "purge":
        n = purge_trash(settings, args.days)
        print(
            f"trash emptied of chapters deleted more than {args.days} days ago "
            f"({n} page images removed; history kept)"
        )
        return 0
    with closing(db.connect(settings.resolved_db_path)) as conn:
        if db.get_project(conn, args.project) is None:
            return _die(f"project {args.project} not found")
        for t in db.list_trash(conn, args.project):
            print(f"{t.id}\t{t.title}\tdeleted {t.deleted_at}\t{t.days_left} days left")
    return 0


async def _translate(args: argparse.Namespace, settings: Settings) -> int:
    client = OllamaClient(
        base_url=settings.ollama_url, model=settings.model, num_ctx=settings.num_ctx
    )
    await client.check()
    started = time.perf_counter()
    with closing(db.connect(settings.resolved_db_path)) as conn:
        chapter = db.get_chapter(conn, args.chapter_id)
        if chapter is None:
            return _die(f"chapter {args.chapter_id} not found")
        finder = None if args.no_examples else make_finder(conn, settings, chapter.project_id)
        async for ev in pipeline.translate_chapter(
            conn,
            client,
            args.chapter_id,
            retranslate=args.retranslate,
            batch_size=args.batch_size,
            use_memory=not args.no_memory,
            context_budget=settings.context_budget,
            finder=finder,
        ):
            if ev.event == "start":
                print(
                    f"Translating {ev.total} segments with {settings.model} "
                    f"(num_ctx {settings.num_ctx})...",
                    file=sys.stderr,
                )
                if finder is not None:
                    print(
                        f"Examples: {len(finder.index)} approved segments indexed "
                        f"({settings.embed_model}, threshold {settings.example_threshold})",
                        file=sys.stderr,
                    )
                if ev.total == 0:
                    print("Nothing to do (use --retranslate to redo).", file=sys.stderr)
            elif ev.event == "token" and not args.quiet:
                print(ev.text, end="", flush=True)
            elif ev.event == "segment" and ev.skipped:
                print(f"[#{ev.position} copied as-is: {ev.text!r}]", file=sys.stderr)
            elif ev.event == "failed":
                print(f"\n[#{ev.position} FAILED: {ev.error}]", file=sys.stderr, flush=True)
            elif ev.event == "segment" and (ev.warnings or ev.gender):
                notes = [f"glossary warning: {', '.join(ev.warnings)}"] if ev.warnings else []
                notes += [f"gender warning: {', '.join(ev.gender)}"] if ev.gender else []
                print(f"\n[#{ev.position} {'; '.join(notes)}]", file=sys.stderr, flush=True)
            elif ev.event == "group":
                note = " (paragraph-by-paragraph fallback)" if ev.fallback else ""
                print(
                    f"\n[{ev.done}/{ev.total}] {ev.eval_tokens} tokens, "
                    f"{ev.tokens_per_second:.1f} tok/s{note}\n",
                    file=sys.stderr,
                    flush=True,
                )
            elif ev.event == "done":
                wall = time.perf_counter() - started
                print(
                    f"Done: {ev.done}/{ev.total} segments, {ev.failed} failed, "
                    f"{ev.glossary_warnings} with glossary warnings, "
                    f"{ev.gender_warnings} with gender warnings ({ev.retries} retries), "
                    f"{ev.requests} requests, {ev.eval_tokens} tokens generated in "
                    f"{ev.seconds:.1f}s ({ev.tokens_per_second:.1f} tok/s); wall time {wall:.1f}s",
                    file=sys.stderr,
                )
                if finder is not None and finder.error:
                    print(f"Examples were switched off: {finder.error}", file=sys.stderr)
                if ev.failed:
                    print(
                        "Some segments failed; run `translate` again to retry them.",
                        file=sys.stderr,
                    )
                    return 2
                if ev.total:
                    await _after_chapter(conn, client, args)
    return 0


async def _after_chapter(conn, client: OllamaClient, args: argparse.Namespace) -> None:
    """Suggest new names/terms and summarise once the chapter is fully translated."""
    if args.no_extract and args.no_summary:
        return
    print("Updating novel memory (suggestions, summary)...", file=sys.stderr)
    after = await after_chapter(
        conn,
        client,
        args.chapter_id,
        extract=not args.no_extract,
        summarize=not args.no_summary,
    )
    if after.extract:
        _print_extract(after.extract, db.get_chapter(conn, args.chapter_id).project_id)
    if after.summary:
        print(f"Summary saved ({len(after.summary.summary_ar.split())} words).", file=sys.stderr)
    for note in after.notes:
        print(note, file=sys.stderr)


def _print_extract(result: extract.ExtractResult, project_id: int) -> None:
    if result.error:
        print(f"Suggestions skipped: model reply unusable ({result.error})", file=sys.stderr)
        return
    print(
        f"{len(result.candidates)} candidates, {len(result.stored)} new suggestion(s)"
        + (f", {result.skipped_items} invalid item(s) ignored" if result.skipped_items else "")
        + (f"; review with: engine suggestions {project_id}" if result.stored else ""),
        file=sys.stderr,
    )


def cmd_summarize(args: argparse.Namespace, settings: Settings) -> int:
    async def run() -> int:
        client = OllamaClient(
            base_url=settings.ollama_url, model=settings.model, num_ctx=settings.num_ctx
        )
        with closing(db.connect(settings.resolved_db_path)) as conn:
            if db.get_chapter(conn, args.chapter_id) is None:
                return _die(f"chapter {args.chapter_id} not found")
            if args.show:
                saved = store.get_summary(conn, args.chapter_id)
                print(saved.summary_ar if saved else "(no summary yet)")
                return 0
            await client.check()
            summary = await summarize_chapter(conn, client, args.chapter_id)
        print(summary.summary_ar)
        print(
            f"({len(summary.summary_ar.split())} words, {summary.generated_by_model})",
            file=sys.stderr,
        )
        return 0

    try:
        return asyncio.run(run())
    except (OllamaError, SummaryError) as exc:
        return _die(str(exc))


def cmd_extract(args: argparse.Namespace, settings: Settings) -> int:
    async def run() -> int:
        client = OllamaClient(
            base_url=settings.ollama_url, model=settings.model, num_ctx=settings.num_ctx
        )
        await client.check()
        with closing(db.connect(settings.resolved_db_path)) as conn:
            ch = db.get_chapter(conn, args.chapter_id)
            if ch is None:
                return _die(f"chapter {args.chapter_id} not found")
            result = await extract.extract_chapter(conn, client, ch.id)
            _print_extract(result, ch.project_id)
        return 0

    try:
        return asyncio.run(run())
    except OllamaError as exc:
        return _die(str(exc))


def _parse_suggestion_id(value: str) -> tuple[str, int]:
    m = re.fullmatch(r"([cgl])(\d+)", value.strip().lower())
    if not m:
        raise argparse.ArgumentTypeError(
            "expected an id like c12 (character), g7 (glossary) or l3 (learned from edits)"
        )
    kind = {"c": "characters", "g": "glossary", "l": "learned"}[m.group(1)]
    return kind, int(m.group(2))


def cmd_suggestions(args: argparse.Namespace, settings: Settings) -> int:
    with closing(db.connect(settings.resolved_db_path)) as conn:
        if db.get_project(conn, args.project_id) is None:
            return _die(f"project {args.project_id} not found")
        chars = store.list_entries(conn, "characters", args.project_id, "suggested")
        terms = store.list_entries(conn, "glossary", args.project_id, "suggested")
        learned = learning.list_learned(conn, args.project_id, "suggested")
    if not chars and not terms and not learned:
        print("No pending suggestions.")
        return 0
    for c in chars:
        gender = {"male": "ذكر", "female": "أنثى"}.get(c.gender, "?")
        print(f"c{c.id}\tcharacter\t{c.name_en} → {c.name_ar}\t({c.gender} / {gender})")
    for t in terms:
        print(f"g{t.id}\t{t.category}\t{t.term_en} → {t.term_ar}")
    for item in learned:
        print(f"l{item.id}\tlearned {item.kind}\t{cli_learning.describe(item)}")
    print(
        "\nApprove: engine approve <id> [--ar ...] [--gender ...]   Reject: engine reject <id>",
        file=sys.stderr,
    )
    return 0


def _set_status(args: argparse.Namespace, settings: Settings, status: str) -> int:
    kind, entry_id = args.id
    if kind == "learned":
        if getattr(args, "gender", None):
            return _die("--gender applies to characters only")
        with closing(db.connect(settings.resolved_db_path)) as conn:
            if status == "approved":
                return cli_learning.approve_learned(
                    conn, entry_id, args.ar, keep_old=getattr(args, "keep_old", False)
                )
            return cli_learning.reject_learned(conn, entry_id)
    changes: dict = {"status": status}
    if status == "approved":
        if args.ar:
            changes["name_ar" if kind == "characters" else "term_ar"] = args.ar
        if getattr(args, "gender", None):
            if kind != "characters":
                return _die("--gender applies to characters only")
            changes["gender"] = args.gender
    with closing(db.connect(settings.resolved_db_path)) as conn:
        try:
            entry = store.update(conn, kind, entry_id, **changes)
        except KeyError as exc:
            return _die(str(exc.args[0]))
        except store.InvalidEntryError as exc:
            return _die(str(exc))
    label = (
        f"{entry.name_en} → {entry.name_ar} ({entry.gender})"
        if kind == "characters"
        else f"{entry.term_en} → {entry.term_ar}"
    )
    print(f"{status}: {label}")
    return 0


# --- memory management: glossary / characters / phrasebook / style ---------------

# CLI flag -> entry field, per kind
MEMORY_FLAGS: dict[str, dict[str, str]] = {
    "characters": {
        "en": "name_en", "ar": "name_ar", "gender": "gender", "alias": "aliases",
        "description": "description", "notes": "notes", "status": "status",
    },
    "glossary": {
        "en": "term_en", "ar": "term_ar", "category": "category", "alias": "aliases",
        "case_sensitive": "case_sensitive", "notes": "notes", "status": "status",
    },
    "phrasebook": {"en": "phrase_en", "ar": "phrase_ar", "variant": "variants", "notes": "notes"},
    "style": {"rule": "rule_ar", "position": "position"},
}  # fmt: skip


def _add_memory_field_args(p: argparse.ArgumentParser, kind: str) -> None:
    if kind == "style":
        p.add_argument("--rule", help="the rule, in Arabic")
        p.add_argument("--position", type=_positive_int, help="1-based order")
        return
    p.add_argument("--en", help="English form (the matching key)")
    p.add_argument("--ar", help="approved Arabic form")
    p.add_argument("--notes")
    if kind == "characters":
        p.add_argument("--gender", choices=store.GENDERS)
        p.add_argument("--alias", action="append", metavar="EN=AR", help="repeatable")
        p.add_argument("--description", help="one line")
    if kind == "glossary":
        p.add_argument("--category", choices=store.CATEGORIES)
        p.add_argument(
            "--alias", action="append", metavar="AR", help="other accepted Arabic form, repeatable"
        )
        p.add_argument("--case-sensitive", action=argparse.BooleanOptionalAction, default=None)
    if kind in ("characters", "glossary"):
        p.add_argument("--status", choices=store.STATUSES)
    if kind == "phrasebook":
        p.add_argument("--variant", action="append", help="inflected form, repeatable")


def _memory_fields(kind: str, args: argparse.Namespace) -> dict:
    fields: dict = {}
    for flag, name in MEMORY_FLAGS[kind].items():
        value = getattr(args, flag, None)
        if value is None:
            continue
        if name == "aliases":
            value = csvio._parse_cell("aliases", "|".join(value), kind)
        elif name == "variants":
            value = tuple(value)
        fields[name] = value
    return fields


def _memory_scope(args: argparse.Namespace, kind: str) -> int | None:
    if getattr(args, "global_scope", False):
        if args.project is not None:
            raise store.InvalidEntryError("use either --project or --global, not both")
        if kind not in store.GLOBAL_KINDS:
            raise store.InvalidEntryError(f"{kind} entries always belong to a project")
        return None
    if args.project is None:
        hint = " (or --global)" if kind in store.GLOBAL_KINDS else ""
        raise store.InvalidEntryError(f"give --project N{hint}")
    return args.project


def _format_entry(e: store.Entry) -> str:
    scope = "global" if e.project_id is None else f"project {e.project_id}"
    if isinstance(e, store.Character):
        aliases = ", ".join(f"{a.en}={a.ar}" for a in e.aliases)
        extra = f"\taliases: {aliases}" if aliases else ""
        return f"{e.id}\t{e.status}\t{e.name_en} → {e.name_ar}\t{e.gender}{extra}"
    if isinstance(e, store.Term):
        cs = "\tcase-sensitive" if e.case_sensitive else ""
        also = f"\talso: {', '.join(e.aliases)}" if e.aliases else ""
        return f"{e.id}\t{e.status}\t{e.category}\t{e.term_en} → {e.term_ar}{also}{cs}"
    if isinstance(e, store.Phrase):
        variants = f"\t({', '.join(e.variants)})" if e.variants else ""
        return f"{e.id}\t{scope}\t{e.phrase_en} → {e.phrase_ar}{variants}"
    return f"{e.id}\t{scope}\t{e.position}. {e.rule_ar}"


def cmd_memory(args: argparse.Namespace, settings: Settings) -> int:
    kind, action = args.kind, args.action
    try:
        with closing(db.connect(settings.resolved_db_path)) as conn:
            if action in ("list", "add", "export", "import"):
                scope = _memory_scope(args, kind)
                if scope is not None and db.get_project(conn, scope) is None:
                    return _die(f"project {scope} not found")
            if action == "list":
                if getattr(args, "effective", False) and scope is not None:
                    entries = (
                        store.effective_phrasebook(conn, scope)
                        if kind == "phrasebook"
                        else store.effective_style_rules(conn, scope)
                    )
                else:
                    entries = store.list_entries(conn, kind, scope, getattr(args, "status", None))
                for e in entries:
                    print(_format_entry(e))
                if not entries:
                    print("(none)", file=sys.stderr)
            elif action == "add":
                entry = store.add(conn, store.from_dict(kind, scope, _memory_fields(kind, args)))
                print(f"added {_format_entry(entry)}")
            elif action == "edit":
                fields = _memory_fields(kind, args)
                if not fields:
                    return _die("nothing to change")
                entry = store.update(conn, kind, args.id, **fields)
                print(f"updated {_format_entry(entry)}")
            elif action == "delete":
                store.delete(conn, kind, args.id)
                print(f"deleted {kind} entry {args.id}")
            elif action == "export":
                n = csvio.export_csv(conn, kind, scope, Path(args.file))
                print(f"exported {n} {kind} entries to {Path(args.file).resolve()}")
            elif action == "import":
                r = csvio.import_csv(conn, kind, scope, Path(args.file))
                print(f"imported {kind}: {r.added} added, {r.updated} updated")
    except csvio.CsvImportError as exc:
        return _die("import cancelled, nothing changed:\n  " + "\n  ".join(exc.errors))
    except store.InvalidEntryError as exc:
        return _die(str(exc))
    except KeyError as exc:
        return _die(str(exc.args[0]))
    except FileNotFoundError as exc:
        return _die(f"file not found: {exc.filename}")
    return 0


def _scoped(actions, kind: str, name: str, help_: str) -> argparse.ArgumentParser:
    """Sub-command taking -p/--project (and --global for phrasebook/style)."""
    ap = actions.add_parser(name, help=help_)
    ap.add_argument("-p", "--project", type=int, help="project id")
    if kind in store.GLOBAL_KINDS:
        ap.add_argument(
            "--global",
            dest="global_scope",
            action="store_true",
            help="the global scope shared by all novels",
        )
    return ap


def _add_memory_parsers(sub) -> None:
    helps = {
        "characters": "characters of a novel (names, aliases, gender)",
        "glossary": "terms, places, titles and items of a novel",
        "phrasebook": "recurring expressions; global or per novel",
        "style": "ordered style rules; global or per novel",
    }
    for kind in store.KINDS:
        kp = sub.add_parser(kind, help=helps[kind])
        actions = kp.add_subparsers(dest="action", required=True)

        ap = _scoped(actions, kind, "list", "list entries")
        if kind in ("characters", "glossary"):
            ap.add_argument("--status", choices=store.STATUSES)
        else:
            ap.add_argument("--effective", action="store_true", help="global + project merged")
        ap = _scoped(actions, kind, "add", "add an entry")
        _add_memory_field_args(ap, kind)
        ap = actions.add_parser("edit", help="change fields of an entry")
        ap.add_argument("id", type=int)
        _add_memory_field_args(ap, kind)
        ap = actions.add_parser("delete", help="delete an entry")
        ap.add_argument("id", type=int)
        ap = _scoped(actions, kind, "export", "write entries to a CSV file (UTF-8, header row)")
        ap.add_argument("file")
        ap = _scoped(actions, kind, "import", "add/update entries from a CSV file (all-or-nothing)")
        ap.add_argument("file")
        kp.set_defaults(func=cmd_memory, kind=kind)


SEED_DIR = Path(__file__).resolve().parents[2] / "seeds"  # engine/seeds in a checkout
SEED_FILES = {"style": "style_rules.csv", "phrasebook": "phrasebook.csv"}


def cmd_seed(args: argparse.Namespace, settings: Settings) -> int:
    """Load global style rules and phrasebook from the seeds directory."""
    seed_dir = Path(args.dir) if args.dir else SEED_DIR
    with closing(db.connect(settings.resolved_db_path)) as conn:
        for kind, name in SEED_FILES.items():
            path = seed_dir / name
            if not path.is_file():
                print(f"{kind}: {path} not found, skipped", file=sys.stderr)
                continue
            existing = store.list_entries(conn, kind, None)
            if existing and not args.force:
                print(
                    f"{kind}: {len(existing)} global entries already present, skipped "
                    "(use --force to import anyway)",
                    file=sys.stderr,
                )
                continue
            try:
                r = csvio.import_csv(conn, kind, None, path)
            except csvio.CsvImportError as exc:
                return _die(f"{path}: nothing imported:\n  " + "\n  ".join(exc.errors))
            print(f"{kind}: {r.added} added, {r.updated} updated from {path.name}")
    return 0


def cmd_approve(args: argparse.Namespace, settings: Settings) -> int:
    return _set_status(args, settings, "approved")


def cmd_reject(args: argparse.Namespace, settings: Settings) -> int:
    return _set_status(args, settings, "rejected")


def cmd_translate(args: argparse.Namespace, settings: Settings) -> int:
    try:
        return asyncio.run(_translate(args, settings))
    except OllamaError as exc:
        return _die(str(exc))


async def _compare(args: argparse.Namespace, settings: Settings) -> int:
    with closing(db.connect(settings.resolved_db_path)) as conn:
        ch = db.get_chapter(conn, args.chapter_id)
        if ch is None:
            return _die(f"chapter {args.chapter_id} not found")
        rows = [r for r in db.list_segments(conn, ch.id) if r.position >= args.start]
        memory = None
        if not args.no_memory:
            prev = db.previous_chapter(conn, ch.id)
            memory = load_memory(conn, ch.project_id, prev.id if prev else None)
        modes = [m for m, on in ((False, args.without_examples), (True, args.with_examples)) if on]
        modes = modes or [memory is not None]  # default: as `translate` would run
        if True in modes and memory is None:
            return _die("--with-examples needs the novel memory (drop --no-memory)")
        # the chapter's own approved segments must not be its examples
        finder = make_finder(conn, settings, ch.project_id, exclude_chapters=[ch.id])
    if args.limit:
        rows = rows[: args.limit]
    if not rows:
        return _die("no segments in the selected range")
    segments = [Segment(r.position, r.source_text, r.kind) for r in rows]  # type: ignore[arg-type]
    finals = {r.position: r.final_text or r.machine_text for r in rows if r.status == "approved"}
    finals = {p: t for p, t in finals.items() if t}
    models = args.models or [settings.model]

    def client_for(model: str) -> OllamaClient:
        return OllamaClient(base_url=settings.ollama_url, model=model, num_ctx=settings.num_ctx)

    def on_event(run: compare.Run, ev: pipeline.Progress) -> None:
        if ev.event == "start":
            print(
                f"[{run.label}] {run.model}, batch {run.batch_size}: {ev.total} segments",
                file=sys.stderr,
            )
        elif ev.event == "group":
            print(
                f"[{run.label}] {ev.done + ev.failed}/{ev.total}  {ev.tokens_per_second:.1f} tok/s",
                file=sys.stderr,
                flush=True,
            )
        elif ev.event == "failed":
            print(f"[{run.label}] #{ev.position} failed: {ev.error}", file=sys.stderr)

    runs = await compare.run_comparison(
        segments,
        models,
        args.batch_size,
        client_for,
        on_event,
        memory=memory,
        context_budget=settings.context_budget,
        examples_modes=modes,
        finder=finder,
    )
    memory_note = (
        f"{len(memory.characters)} characters, {len(memory.terms)} terms, "
        f"{len(memory.phrases)} phrases, {len(memory.style_rules)} style rules, "
        f"previous summary {'yes' if memory.previous_summary else 'no'}, "
        f"budget {settings.context_budget} tokens"
        if memory
        else ""
    )
    sample = client_for(models[0])
    report = compare.render_markdown(
        compare.Comparison(
            chapter_title=ch.title,
            chapter_id=ch.id,
            segments=segments,
            runs=runs,
            num_ctx=sample.num_ctx,
            temperature=sample.temperature,
            memory_note=memory_note,
            finals=finals,
            examples_note=(
                f"{len(finder.index)} approved segments indexed, this chapter's own hidden "
                f"({settings.embed_model}), threshold {settings.example_threshold}"
                + (f"; error: {finder.error}" if finder.error else "")
                if True in modes
                else ""
            ),
        )
    )
    out = Path(args.out or f"compare-ch{ch.id}-{datetime.now():%Y%m%d-%H%M%S}.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8", newline="\n")
    for r in runs:
        rate = r.edit_rate(finals)
        print(
            f"{r.label}: {r.model} batch {r.batch_size}"
            f"{' with examples' if r.examples else ''}: "
            + (f"edit rate vs approved {rate:.1%}, " if rate is not None else "")
            + f"{r.requests} requests, "
            f"{r.fallback_batches} fallbacks, {len(r.errors)} failed, "
            f"{r.tokens_per_second:.1f} tok/s, wall {r.wall_seconds:.1f}s",
            file=sys.stderr,
        )
    print(f"Report written to {out.resolve()}")
    return 0


def cmd_compare(args: argparse.Namespace, settings: Settings) -> int:
    try:
        return asyncio.run(_compare(args, settings))
    except OllamaError as exc:
        return _die(str(exc))


def _display_width(text: str) -> int:
    return sum(
        0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1
        for c in text
    )


def _wrap(text: str, width: int) -> list[str]:
    """Greedy word wrap using display width (Arabic diacritics take no columns)."""
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}" if current else word
        if current and _display_width(candidate) > width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines or [""]


def cmd_context(args: argparse.Namespace, settings: Settings) -> int:
    """Print exactly what memory would be injected for one batch of a chapter."""
    with closing(db.connect(settings.resolved_db_path)) as conn:
        ch = db.get_chapter(conn, args.chapter_id)
        if ch is None:
            return _die(f"chapter {args.chapter_id} not found")
        rows = db.list_segments(conn, ch.id)
        prev = db.previous_chapter(conn, ch.id)
        memory = load_memory(conn, ch.project_id, prev.id if prev else None)
        finder = make_finder(conn, settings, ch.project_id)
    segments = [Segment(r.position, r.source_text, r.kind) for r in rows]  # type: ignore[arg-type]
    batches = pipeline.plan_batches(segments, batch_size=args.batch_size)
    if not 1 <= args.batch <= len(batches):
        return _die(f"batch must be between 1 and {len(batches)}")
    batch = batches[args.batch - 1]
    ids = {r.position: r.id for r in rows}
    examples = asyncio.run(pipeline.chapter_examples(finder, ids)(batch))
    if finder.error:
        print(f"(examples unavailable: {finder.error})", file=sys.stderr)
    block = build_context(memory, [s.text for s in batch], settings.context_budget, examples)
    print(
        f"Chapter {ch.id}, batch {args.batch}/{len(batches)}: segments "
        f"#{batch[0].index}-#{batch[-1].index}; ~{block.tokens} tokens "
        f"(budget {settings.context_budget})"
        + (f"; dropped: {', '.join(block.dropped)}" if block.dropped else "")
        + ("; OVER BUDGET (characters/style rules are never dropped)" if block.over_budget else ""),
        file=sys.stderr,
    )
    print(block.text or "(nothing to inject)")
    return 0


def cmd_show(args: argparse.Namespace, settings: Settings) -> int:
    with closing(db.connect(settings.resolved_db_path)) as conn:
        ch = db.get_chapter(conn, args.chapter_id)
        if ch is None:
            return _die(f"chapter {args.chapter_id} not found")
        segs = db.list_segments(conn, ch.id)
    total = args.width or shutil.get_terminal_size((120, 24)).columns
    col = max(20, (total - 3) // 2)
    print(f"Chapter {ch.id}: {ch.title}")
    flagged = [s for s in segs if s.glossary_warning]
    if flagged:
        print(f"{len(flagged)} segment(s) with glossary warnings")
    gendered = [s for s in segs if s.gender_warning]
    if gendered:
        print(f"{len(gendered)} segment(s) with gender warnings")
    print("=" * (col * 2 + 3))
    for s in segs:
        ar = s.final_text or s.machine_text or (f"[failed: {s.error}]" if s.error else "—")
        left, right = _wrap(s.source_text, col), _wrap(ar, col)
        print(f"#{s.position} {s.kind} · {s.status}")
        for i in range(max(len(left), len(right))):
            en = left[i] if i < len(left) else ""
            a = right[i] if i < len(right) else ""
            print(f"{en}{' ' * (col - _display_width(en))} │ {a}")
        if s.glossary_warning:
            print(f"⚠ missing: {', '.join(s.glossary_warning)}")
        if s.gender_warning:
            print(f"⚠ gender: {', '.join(s.gender_warning)}")
        print("-" * (col * 2 + 3))
    return 0


def cmd_settings(args: argparse.Namespace, settings: Settings) -> int:
    path = settings_path()
    print(f"Settings file: {path} ({'found' if path.is_file() else 'not found, using defaults'})")
    print(f"model        = {settings.model}")
    print(f"vision_model = {settings.vision_model}")
    print(f"num_ctx      = {settings.num_ctx}")
    print(f"context_budget = {settings.context_budget}")
    print(f"embed_model  = {settings.embed_model}")
    print(f"example_threshold = {settings.example_threshold}")
    print(f"ollama_url   = {settings.ollama_url}")
    print(f"db_path      = {settings.resolved_db_path}")
    return 0


def cmd_serve(args: argparse.Namespace, settings: Settings) -> int:
    import uvicorn

    from engine.api import create_app

    # Localhost only: the engine is a private backend for the desktop app.
    uvicorn.run(create_app(settings), host="127.0.0.1", port=args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="engine", description=__doc__)
    parser.add_argument("--db", help="SQLite file (default: per-user data dir, or $LT_DB_PATH)")
    parser.add_argument("--model", help="Ollama model (default: settings file, else gemma3:12b)")
    parser.add_argument("--ollama-url", help="Ollama URL (default: http://localhost:11434)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("new-project", help="create a project")
    p.add_argument("title")
    p.set_defaults(func=cmd_new_project)

    p = sub.add_parser("projects", help="list projects and chapters")
    p.set_defaults(func=cmd_projects)

    p = sub.add_parser(
        "import",
        help="import .txt/.docx/.png files as chapters (images read by a vision model)",
    )
    p.add_argument("project_id", type=int)
    p.add_argument("files", nargs="+", help="files, taken in natural filename order")
    p.add_argument(
        "--mode",
        choices=("chapter_per_file", "one_chapter"),
        default="chapter_per_file",
        help="one chapter per file (default) or all files as one chapter",
    )
    p.add_argument("--title", help="chapter title (default: detected heading, else file name)")
    p.add_argument("--vision-model", help="model used to read images (default: settings)")
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("chapters", help="list, delete (to the trash) or restore chapters")
    ca = p.add_subparsers(dest="action", required=True)
    cp = ca.add_parser("list", help="chapters of a project")
    cp.add_argument("-p", "--project", type=int, required=True)
    for action in ("delete", "restore"):
        cp = ca.add_parser(action, help=f"{action} a chapter")
        cp.add_argument("chapter_id", type=int)
    p.set_defaults(func=cmd_chapters)

    p = sub.add_parser("trash", help="deleted chapters (kept 30 days, then purged)")
    ta = p.add_subparsers(dest="action", required=True)
    tp = ta.add_parser("list", help="chapters in a project's trash")
    tp.add_argument("-p", "--project", type=int, required=True)
    tp = ta.add_parser("purge", help="empty the trash of old deletions (history is kept)")
    tp.add_argument("--days", type=int, default=30)
    p.set_defaults(func=cmd_trash)

    p = sub.add_parser("translate", help="machine-translate a chapter (streams output)")
    p.add_argument("chapter_id", type=int)
    p.add_argument("--retranslate", action="store_true", help="redo already-drafted segments")
    p.add_argument("--quiet", action="store_true", help="only show progress, not tokens")
    p.add_argument(
        "--batch-size",
        type=_positive_int,
        default=DEFAULT_MAX_PARAGRAPHS,
        help=f"max paragraphs per model request (default {DEFAULT_MAX_PARAGRAPHS})",
    )
    p.add_argument(
        "--num-ctx",
        type=_positive_int,
        help="model context window in tokens (default: settings file, else 8192)",
    )
    p.add_argument("--no-memory", action="store_true", help="don't inject novel memory")
    p.add_argument("--context-budget", type=_positive_int, help="memory token budget (default 800)")
    p.add_argument(
        "--no-examples", action="store_true", help="don't inject approved translations as examples"
    )
    p.add_argument(
        "--no-extract", action="store_true", help="don't suggest new names/terms afterwards"
    )
    p.add_argument(
        "--no-summary", action="store_true", help="don't summarise the chapter afterwards"
    )
    p.set_defaults(func=cmd_translate)

    p = sub.add_parser("summarize", help="write the short Arabic summary of a chapter")
    p.add_argument("chapter_id", type=int)
    p.add_argument("--show", action="store_true", help="print the saved summary only")
    p.set_defaults(func=cmd_summarize)

    p = sub.add_parser("extract", help="suggest new names/terms found in a chapter")
    p.add_argument("chapter_id", type=int)
    p.set_defaults(func=cmd_extract)

    p = sub.add_parser("suggestions", help="list suggested characters/terms awaiting review")
    p.add_argument("project_id", type=int)
    p.set_defaults(func=cmd_suggestions)

    p = sub.add_parser("approve", help="approve a suggestion (optionally correcting it)")
    p.add_argument("id", type=_parse_suggestion_id, help="e.g. c12, g7 or l3")
    p.add_argument("--ar", help="corrected Arabic form")
    p.add_argument("--gender", choices=("male", "female", "unknown"), help="characters only")
    p.add_argument(
        "--keep-old",
        action="store_true",
        help="learned update of an entry: keep the old Arabic form as an accepted alternative",
    )
    p.set_defaults(func=cmd_approve)

    p = sub.add_parser("reject", help="reject a suggestion (it won't be suggested again)")
    p.add_argument("id", type=_parse_suggestion_id, help="e.g. c12, g7 or l3")
    p.set_defaults(func=cmd_reject)

    add_learning_parsers(sub)
    add_export_parsers(sub)

    p = sub.add_parser(
        "compare",
        help="compare models/batch sizes on a chapter; writes a Markdown report (DB untouched)",
    )
    p.add_argument("chapter_id", type=int)
    p.add_argument(
        "--models", nargs="+", metavar="MODEL", help="models to compare (default: --model)"
    )
    p.add_argument(
        "--batch-size",
        nargs="+",
        type=_positive_int,
        default=[DEFAULT_MAX_PARAGRAPHS],
        metavar="N",
        help="one or more batch sizes, e.g. --batch-size 12 1 3 "
        f"(default {DEFAULT_MAX_PARAGRAPHS})",
    )
    p.add_argument("--start", type=int, default=0, help="first segment position (default 0)")
    p.add_argument("--limit", type=_positive_int, help="number of segments (default: all)")
    p.add_argument("--out", help="report path (default: compare-ch<ID>-<timestamp>.md)")
    p.add_argument(
        "--num-ctx",
        type=_positive_int,
        help="model context window in tokens (default: settings file, else 8192)",
    )
    p.add_argument("--no-memory", action="store_true", help="don't inject novel memory")
    p.add_argument("--context-budget", type=_positive_int, help="memory token budget (default 800)")
    p.add_argument(
        "--with-examples",
        action="store_true",
        help="run with examples from other chapters (both flags: one run of each)",
    )
    p.add_argument("--without-examples", action="store_true", help="run without examples")
    p.set_defaults(func=cmd_compare)

    p = sub.add_parser("context", help="print the novel memory injected for one batch (debug)")
    p.add_argument("chapter_id", type=int)
    p.add_argument("--batch", type=_positive_int, default=1, help="batch number (default 1)")
    p.add_argument(
        "--batch-size",
        type=_positive_int,
        default=DEFAULT_MAX_PARAGRAPHS,
        help=f"paragraphs per request, as for translate (default {DEFAULT_MAX_PARAGRAPHS})",
    )
    p.add_argument("--context-budget", type=_positive_int, help="token budget (default 800)")
    p.set_defaults(func=cmd_context)

    p = sub.add_parser("show", help="print a chapter EN / AR side by side")
    p.add_argument("chapter_id", type=int)
    p.add_argument("--width", type=int, help="total width in columns")
    p.set_defaults(func=cmd_show)

    _add_memory_parsers(sub)

    p = sub.add_parser("seed", help="load global style rules and phrasebook from engine/seeds")
    p.add_argument("--dir", help="seed directory (default: engine/seeds)")
    p.add_argument("--force", action="store_true", help="import even if entries exist")
    p.set_defaults(func=cmd_seed)

    p = sub.add_parser("settings", help="show the settings file location and effective values")
    p.set_defaults(func=cmd_settings)

    p = sub.add_parser("serve", help="run the HTTP API on 127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(func=cmd_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    # Windows consoles may default to a legacy code page; Arabic needs UTF-8.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    try:
        settings = _settings(args)
    except SettingsError as exc:
        return _die(str(exc))
    return args.func(args, settings)


if __name__ == "__main__":
    sys.exit(main())
