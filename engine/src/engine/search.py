"""Search across a project's chapters (SQLite FTS5, migration 10).

- An English query searches the source text: whole words, each word also as a
  prefix ("walk" finds "walked"), case and Latin accents ignored.
- An Arabic query searches the displayed translation (final text, else the machine
  draft). Both sides are folded by ``fold_ar``: diacritics and tatweel removed,
  أ إ آ ٱ → ا, ؤ → و, ئ → ي, ى → ي, ة → ه. The trigram index finds a word inside a
  longer one, so «الشرطي» also finds «والشرطي» and «بالشرطي».
- "Quoted words" are searched as a phrase. Every word or phrase must occur.

The language is detected from the query (any Arabic letter → Arabic). Results are
in reading order, with the ranges to highlight in the original texts.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Literal

Lang = Literal["en", "ar"]
DEFAULT_LIMIT = 200
TRIGRAM = 3  # shorter Arabic terms can't use the trigram index (LIKE scan instead)

# harakat, Quranic marks, superscript alef, tatweel: dropped when folding
_DROP = re.compile("[ؐ-ًؚ-ٰٟۖ-ۭـ]")
_FOLD = str.maketrans(
    "أإآٱؤئىة",  # أ إ آ ٱ ؤ ئ ى ة
    "ااااوييه",  # ا ا ا ا و ي ي ه
)
_ARABIC_LETTER = re.compile("[ء-يٱ-ۓ]")
_TERM = re.compile(r'"([^"]+)"|(\S+)')
_EDGE_PUNCT = re.compile(r"^[^\w]+|[^\w]+$")


def fold_ar(text: str | None) -> str:
    """Arabic folded for search (see module doc). Registered in SQLite as
    ``lt_fold_ar`` by ``db.connect``."""
    if not text:
        return ""
    return _DROP.sub("", text).translate(_FOLD)


def fold_with_positions(text: str) -> tuple[str, list[int]]:
    """``fold_ar(text)`` and, for each of its characters, the index in ``text``."""
    out: list[str] = []
    positions: list[int] = []
    for i, ch in enumerate(text):
        if _DROP.match(ch):
            continue
        out.append(ch.translate(_FOLD))
        positions.append(i)
    return "".join(out), positions


def detect_lang(query: str) -> Lang:
    return "ar" if _ARABIC_LETTER.search(query) else "en"


def terms(query: str) -> list[str]:
    """Words and "quoted phrases" of a query, without surrounding punctuation."""
    found = []
    for phrase, word in _TERM.findall(query):
        text = " ".join(phrase.split()) if phrase else _EDGE_PUNCT.sub("", word)
        if text:
            found.append(text)
    return found


def _quote(text: str) -> str:
    return '"' + text.replace('"', '""') + '"'


@dataclass(frozen=True)
class Hit:
    segment_id: int
    chapter_id: int
    chapter_number: int  # 1-based, visible chapters
    chapter_title: str
    position: int  # 0-based position in the chapter
    kind: str
    status: str
    source: str
    translation: str
    source_marks: tuple[tuple[int, int], ...]  # [start, end) ranges to highlight
    translation_marks: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class Results:
    query: str
    lang: Lang
    total: int
    hits: tuple[Hit, ...]


def _merge(ranges: list[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return tuple(merged)


def marks_ar(text: str, words: list[str]) -> tuple[tuple[int, int], ...]:
    """Ranges of ``text`` where the folded ``words`` occur (diacritics attached to
    the last letter are included)."""
    folded, positions = fold_with_positions(text)
    ranges = []
    for w in words:
        needle = fold_ar(w)
        if not needle:
            continue
        for m in re.finditer(re.escape(needle), folded):
            start = positions[m.start()]
            end = positions[m.end() - 1] + 1
            while end < len(text) and _DROP.match(text[end]):
                end += 1
            ranges.append((start, end))
    return _merge(ranges)


def marks_en(text: str, words: list[str]) -> tuple[tuple[int, int], ...]:
    """Ranges of ``text`` matching ``words`` as in the index: whole words from
    their start, a single word also as a prefix."""
    ranges = []
    for w in words:
        parts = [re.escape(p) for p in re.findall(r"\w+", w)]
        if not parts:
            continue
        body = r"\W+".join(parts)
        tail = r"\w*" if len(parts) == 1 else r"(?!\w)"
        for m in re.finditer(rf"(?<!\w){body}{tail}", text, re.IGNORECASE):
            ranges.append(m.span())
    return _merge(ranges)


def _en_match(words: list[str]) -> str:
    """FTS5 query: every term; single words as prefixes, phrases exactly."""
    out = []
    for w in words:
        tokens = re.findall(r"\w+", w)
        if not tokens:
            continue
        phrase = _quote(" ".join(tokens))
        out.append(phrase + "*" if len(tokens) == 1 else phrase)
    return " AND ".join(out)


def search(
    conn: sqlite3.Connection,
    project_id: int,
    query: str,
    *,
    lang: Lang | None = None,
    chapter_id: int | None = None,
    limit: int = DEFAULT_LIMIT,
) -> Results:
    """Visible segments of ``project_id`` (optionally one chapter) matching
    ``query``, in reading order; at most ``limit`` hits, with the total count."""
    lang = lang or detect_lang(query)
    words = terms(query)
    where = [
        "c.project_id = ?",
        "s.deleted_at IS NULL",
        "c.deleted_at IS NULL",
    ]
    params: list[object] = [project_id]
    if lang == "en":
        match = _en_match(words)
        if not match:
            return Results(query, lang, 0, ())
        table = "search_en"
        where.insert(0, "search_en MATCH ?")
        params.insert(0, match)
    else:
        folded = [f for f in (fold_ar(w) for w in words) if f.strip()]
        if not folded:
            return Results(query, lang, 0, ())
        table = "search_ar"
        long = [f for f in folded if len(f) >= TRIGRAM]
        if long:
            where.insert(0, "search_ar MATCH ?")
            params.insert(0, " AND ".join(_quote(f) for f in long))
        for short in (f for f in folded if len(f) < TRIGRAM):
            where.append("f.ar LIKE ? ESCAPE '\\'")
            escaped = short.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params.append(f"%{escaped}%")
    if chapter_id is not None:
        where.append("s.chapter_id = ?")
        params.append(chapter_id)
    base = (
        f"FROM {table} f JOIN segments s ON s.id = f.rowid "
        f"JOIN chapters c ON c.id = s.chapter_id WHERE {' AND '.join(where)}"
    )
    total = conn.execute(f"SELECT COUNT(*) {base}", params).fetchone()[0]
    rows = conn.execute(
        "SELECT s.id, s.chapter_id, c.title, s.position, s.kind, s.status, s.source_text, "
        f"COALESCE(s.final_text, s.machine_text, '') AS shown {base} "
        "ORDER BY c.position, s.position LIMIT ?",
        [*params, limit],
    ).fetchall()
    numbers = {
        r[0]: n
        for n, r in enumerate(
            conn.execute(
                "SELECT id FROM chapters WHERE project_id = ? AND deleted_at IS NULL "
                "ORDER BY position",
                (project_id,),
            ),
            start=1,
        )
    }
    hits = tuple(
        Hit(
            segment_id=r["id"],
            chapter_id=r["chapter_id"],
            chapter_number=numbers.get(r["chapter_id"], 0),
            chapter_title=r["title"],
            position=r["position"],
            kind=r["kind"],
            status=r["status"],
            source=r["source_text"],
            translation=r["shown"],
            source_marks=marks_en(r["source_text"], words) if lang == "en" else (),
            translation_marks=marks_ar(r["shown"], words) if lang == "ar" else (),
        )
        for r in rows
    )
    return Results(query, lang, total, hits)
