"""Build the compact Arabic memory block injected into the system prompt.

``load_memory`` reads the approved entries of one project (DB). Everything else
is pure: ``find_matches`` finds which entries occur in a batch's source text and
``build_context`` renders them under a hard token budget.

Budget trimming order when the block is too long: the previous-chapter summary,
then phrasebook hits (least frequent first), then glossary terms (least frequent
first). Characters and style rules are never dropped; if they alone exceed the
budget the block is returned anyway with ``over_budget=True``.
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field

from engine import db
from engine.memory import store
from engine.memory.matching import count_name, count_phrase, count_term
from engine.memory.store import Character, Phrase, Term

DEFAULT_BUDGET = 800  # tokens
CHARS_PER_TOKEN = 3  # rough estimate for mixed Arabic/English text

_GENDER_AR = {
    "male": "ذكر: استعمل معه صيغ المذكّر",
    "female": "أنثى: استعمل معها صيغ المؤنّث",
}


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN) if text else 0


@dataclass(frozen=True)
class Memory:
    """Approved memory of one project, ready for matching."""

    characters: tuple[Character, ...] = ()
    terms: tuple[Term, ...] = ()
    phrases: tuple[Phrase, ...] = ()
    style_rules: tuple[str, ...] = ()
    previous_summary: str = ""


@dataclass(frozen=True)
class CharacterHit:
    character: Character
    forms: tuple[tuple[str, str], ...]  # (en, ar) forms found in the batch
    count: int


@dataclass(frozen=True)
class TermHit:
    term: Term
    count: int


@dataclass(frozen=True)
class PhraseHit:
    phrase: Phrase
    count: int


@dataclass(frozen=True)
class Matches:
    characters: tuple[CharacterHit, ...] = ()
    terms: tuple[TermHit, ...] = ()
    phrases: tuple[PhraseHit, ...] = ()


@dataclass(frozen=True)
class ContextBlock:
    text: str
    tokens: int
    matches: Matches
    dropped: tuple[str, ...] = field(default_factory=tuple)  # e.g. "summary", "term:Aspect"
    over_budget: bool = False


def load_memory(
    conn: sqlite3.Connection, project_id: int, previous_chapter_id: int | None = None
) -> Memory:
    """Approved characters/terms of ``project_id``, its effective phrasebook and
    style rules, and the summary of ``previous_chapter_id`` (if any)."""
    summary = ""
    if previous_chapter_id is not None:
        chapter = db.get_chapter(conn, previous_chapter_id)
        if chapter is not None and chapter.project_id == project_id:  # never cross projects
            saved = store.get_summary(conn, previous_chapter_id)
            summary = saved.summary_ar if saved else ""
    return Memory(
        characters=tuple(store.list_entries(conn, "characters", project_id, "approved")),  # type: ignore[arg-type]
        terms=tuple(store.list_entries(conn, "glossary", project_id, "approved")),  # type: ignore[arg-type]
        phrases=tuple(store.effective_phrasebook(conn, project_id)),
        style_rules=tuple(r.rule_ar for r in store.effective_style_rules(conn, project_id)),
        previous_summary=summary,
    )


def find_matches(memory: Memory, texts: Sequence[str]) -> Matches:
    """Entries occurring in ``texts``, most frequent first."""
    chars = []
    for c in memory.characters:
        found = [(en, ar, count_name(en, texts)) for en, ar in c.forms()]
        found = [f for f in found if f[2]]
        if found:
            chars.append(
                CharacterHit(c, tuple((en, ar) for en, ar, _ in found), sum(n for *_, n in found))
            )
    terms = [
        TermHit(t, n) for t in memory.terms if (n := count_term(t.term_en, t.case_sensitive, texts))
    ]
    phrases = [PhraseHit(p, n) for p in memory.phrases if (n := count_phrase(p.forms(), texts))]

    def by_count(hits):
        return tuple(sorted(hits, key=lambda h: -h.count))

    return Matches(by_count(chars), by_count(terms), by_count(phrases))


def _character_line(hit: CharacterHit) -> str:
    c = hit.character
    line = f"- {c.name_en} ← {c.name_ar}"
    if c.gender in _GENDER_AR:
        line += f" ({_GENDER_AR[c.gender]})"
    aliases = [f"{en} ← {ar}" for en, ar in hit.forms if en != c.name_en]
    if aliases:
        line += "؛ ويُسمّى أيضًا: " + "، ".join(aliases)
    return line


def render(matches: Matches, style_rules: Sequence[str], summary: str) -> str:
    """The Arabic block for the system prompt (empty string if nothing to say)."""
    sections = []
    if matches.characters:
        sections.append(
            "الشخصيات (اكتب أسماءها كما هي هنا حرفيًا، وطابق الضمائر والأفعال مع جنس كل شخصية):\n"
            + "\n".join(_character_line(h) for h in matches.characters)
        )
    if matches.terms:
        sections.append(
            "المصطلحات والأماكن (استعمل هذه الترجمات حرفيًا):\n"
            + "\n".join(f"- {h.term.term_en} ← {h.term.term_ar}" for h in matches.terms)
        )
    if matches.phrases:
        sections.append(
            "تعابير مفضّلة:\n"
            + "\n".join(f"- {h.phrase.phrase_en} ← {h.phrase.phrase_ar}" for h in matches.phrases)
        )
    if style_rules:
        sections.append("قواعد الأسلوب:\n" + "\n".join(f"- {r}" for r in style_rules))
    if summary:
        sections.append(f"ملخّص الفصل السابق (للسياق فقط، لا تترجمه):\n{summary}")
    if not sections:
        return ""
    return "ذاكرة الرواية:\n\n" + "\n\n".join(sections)


def build_context(
    memory: Memory, texts: Sequence[str], budget: int = DEFAULT_BUDGET
) -> ContextBlock:
    """Render the memory relevant to ``texts`` within ``budget`` tokens."""
    matches = find_matches(memory, texts)
    summary = memory.previous_summary
    terms = list(matches.terms)
    phrases = list(matches.phrases)
    dropped: list[str] = []

    def current() -> str:
        return render(
            Matches(matches.characters, tuple(terms), tuple(phrases)), memory.style_rules, summary
        )

    text = current()
    while estimate_tokens(text) > budget:
        if summary:
            summary = ""
            dropped.append("summary")
        elif phrases:
            dropped.append(f"phrase:{phrases.pop().phrase.phrase_en}")  # least frequent last
        elif terms:
            dropped.append(f"term:{terms.pop().term.term_en}")
        else:
            break  # only characters and style rules left: never dropped
        text = current()
    final = Matches(matches.characters, tuple(terms), tuple(phrases))
    return ContextBlock(
        text, estimate_tokens(text), final, tuple(dropped), estimate_tokens(text) > budget
    )
