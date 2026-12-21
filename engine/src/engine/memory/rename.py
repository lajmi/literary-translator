"""Apply a changed name or term to a novel's existing translations.

When the user changes an approved Arabic form in the memory (الشرطي العجوز → الكهل),
new translations use it at once; this module rewrites the paragraphs already
translated, after the user saw a preview.

Matching works on the text folded for search (``search.fold_ar``: no diacritics,
أ/إ/آ → ا, ة → ه…), so «الشُّرطيُّ» matches «الشرطي». A form matches as a whole word,
with Arabic clitics in front: و/ف then ب/ك/ل («وبالشرطي»), the article (a form without
it also matches «ال» + form; the article is kept), and ل + ال contracted to «لل»
(«للشرطي» → «للكهل», or «لكهل» when the new form has no article). Clitics and the
rest of the paragraph are left exactly as written; only the form itself is replaced,
by the new form as typed (without diacritics of the old one).

Every rewritten paragraph gets a revision: a human text (final_text) as a "user"
revision with its status unchanged; a machine draft as a "model" revision with model
``MODEL_LABEL``, so the learning code sees the renamed draft as the starting point.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from engine import db
from engine.search import _DROP, fold_ar, fold_with_positions

MODEL_LABEL = "memory-rename"
SNIPPET = 45  # characters of context around the first change, each side

_LETTER = "ء-يٱ-ۓA-Za-z0-9"


def _pattern(old: str) -> tuple[re.Pattern[str], bool] | None:
    folded = " ".join(fold_ar(old).split())
    if not folded:
        return None
    has_article = folded.startswith("ال") and len(folded) > 2
    body = folded[2:] if has_article else folded
    body_re = r"\s+".join(re.escape(w) for w in body.split(" "))
    article = r"(?P<art>ال|(?<=ل)ل)" if has_article else r"(?P<art>ال|(?<=ل)ل)?"
    return (
        re.compile(
            rf"(?<![{_LETTER}])(?P<pre>[وف]?[بكل]?){article}(?P<body>{body_re})(?![{_LETTER}])"
        ),
        has_article,
    )


def _new_form(new: str, article: str, old_has_article: bool) -> str:
    """The replacement for article + form, matching the clitics in front of it."""
    new_has_article = new.startswith("ال") and len(new) > 2
    if article == "ل":  # «لل» + form: the ل of the article after the preposition ل
        if new_has_article:
            return "ل" + new[2:]
        return new if old_has_article else "ل" + new  # keep a grammatical article
    if article == "ال" and not old_has_article and not new_has_article:
        return "ال" + new  # «الشرطي» for the form «شرطي»: keep the article
    return new


def _spans(text: str, old: str, new: str) -> list[tuple[int, int, str]]:
    """(start, end, replacement) of each occurrence of ``old`` in ``text``."""
    compiled = _pattern(old)
    new = new.strip()
    if compiled is None or not text or not new:
        return []
    pattern, old_has_article = compiled
    folded, positions = fold_with_positions(text)
    spans = []
    for m in pattern.finditer(folded):
        start_f = m.start("art") if m.group("art") else m.start("body")
        start = positions[start_f]
        end = positions[m.end("body") - 1] + 1
        while end < len(text) and _DROP.match(text[end]):  # diacritics on the last letter
            end += 1
        spans.append((start, end, _new_form(new, m.group("art") or "", old_has_article)))
    return spans


def replace_form(text: str, old: str, new: str) -> tuple[str, int]:
    """``text`` with every occurrence of ``old`` replaced by ``new``, and the count."""
    spans = _spans(text, old, new)
    out = text
    for start, end, replacement in reversed(spans):
        out = out[:start] + replacement + out[end:]
    return out, len(spans)


@dataclass(frozen=True)
class Change:
    segment_id: int
    chapter_id: int
    chapter_title: str
    position: int
    before: str
    after: str
    count: int
    human: bool  # the shown text is a human final text (else a machine draft)
    first: tuple[int, int, str]  # the first occurrence in ``before`` and its replacement


def find_changes(conn: sqlite3.Connection, project_id: int, old: str, new: str) -> list[Change]:
    """What renaming ``old`` → ``new`` would change in the project's visible
    paragraphs, in reading order. Nothing is written."""
    if not old.strip() or not new.strip() or fold_ar(old).strip() == fold_ar(new).strip():
        return []
    rows = conn.execute(
        "SELECT s.id, s.chapter_id, c.title, s.position, s.final_text, s.machine_text "
        "FROM segments s JOIN chapters c ON c.id = s.chapter_id "
        "WHERE c.project_id = ? AND c.deleted_at IS NULL AND s.deleted_at IS NULL "
        "AND COALESCE(s.final_text, s.machine_text, '') <> '' "
        "ORDER BY c.position, s.position",
        (project_id,),
    ).fetchall()
    changes = []
    for r in rows:
        human = r["final_text"] is not None
        before = r["final_text"] if human else r["machine_text"]
        spans = _spans(before, old, new)
        if spans:
            after, _ = replace_form(before, old, new)
            changes.append(
                Change(
                    r["id"], r["chapter_id"], r["title"], r["position"],
                    before, after, len(spans), human, spans[0],
                )
            )  # fmt: skip
    return changes


def apply_changes(conn: sqlite3.Connection, changes: list[Change]) -> None:
    """Write the changes in one transaction, each with its revision. A paragraph
    edited meanwhile (its text is no longer ``before``) is left alone."""
    with db.write_transaction(conn):
        for ch in changes:
            column = "final_text" if ch.human else "machine_text"
            cur = conn.execute(
                f"UPDATE segments SET {column} = ?, updated_at = datetime('now') "
                f"WHERE id = ? AND {column} = ? AND deleted_at IS NULL",
                (ch.after, ch.segment_id, ch.before),
            )
            if cur.rowcount:
                source, model = ("user", None) if ch.human else ("model", MODEL_LABEL)
                db.add_revision(conn, ch.segment_id, ch.before, ch.after, source, model)


def snippet(change: Change) -> dict:
    """The text around the first change, before and after (for the preview)."""
    start, end, replacement = change.first
    text = change.before
    lead = text[max(0, start - SNIPPET) : start]
    tail = text[end : end + SNIPPET]
    dots_l = "…" if start > SNIPPET else ""
    dots_r = "…" if end + SNIPPET < len(text) else ""
    return {
        "segment_id": change.segment_id,
        "chapter_id": change.chapter_id,
        "chapter_title": change.chapter_title,
        "position": change.position,
        "before": f"{dots_l}{lead}{text[start:end]}{tail}{dots_r}",
        "after": f"{dots_l}{lead}{replacement}{tail}{dots_r}",
        "old": text[start:end],
        "new": replacement,
    }
