"""Build the compact Arabic memory block injected into the system prompt.

``load_memory`` reads the approved entries of one project (DB). Everything else
is pure: ``find_matches`` finds which entries occur in a batch's source text and
``build_context`` renders them under a hard token budget.

Budget trimming order when the block is too long: the previous-chapter summary,
then examples of approved translations (least similar first), then phrasebook
hits (least frequent first), then glossary terms (least frequent first).
Characters and style rules are never dropped; if they alone exceed the budget
the block is returned anyway with ``over_budget=True``.
"""

from __future__ import annotations

import math
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field

from engine import db
from engine.memory import store
from engine.memory.examples import Example
from engine.memory.matching import count_phrase, drop_nested, name_spans, term_spans
from engine.memory.store import Character, Phrase, Term

DEFAULT_BUDGET = 800  # tokens
CHARS_PER_TOKEN = 3  # rough estimate for mixed Arabic/English text


def gender_note(gender: str, name_ar: str) -> str:
    """Explicit gender rule with one corrected example, built from real mistakes of
    gemma3:12b («نظرت ساني», «كانت سني … متأثرةً» for a male character)."""
    if gender == "male":
        return (
            f"ذكر. ✗ نظرت {name_ar} / كانت {name_ar} متأثرةً ✓ نظر {name_ar} / كان {name_ar} متأثرًا"
        )
    if gender == "female":
        return (
            f"أنثى. ✗ نظر {name_ar} / كان {name_ar} متأثرًا ✓ نظرت {name_ar} / كانت {name_ar} متأثرةً"
        )
    return ""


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
    examples: tuple[Example, ...] = ()  # examples kept in the block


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
    """Entries occurring in ``texts``, most frequent first. A name/term match
    lying inside a longer name/term match is ignored (longest match wins)."""
    found: list = []
    for c in memory.characters:
        for en, ar in c.forms():
            found += [(span, (c, en, ar)) for span in name_spans(en, texts)]
    for t in memory.terms:
        found += [(span, t) for span in term_spans(t.term_en, t.case_sensitive, texts)]
    char_forms: dict[int, dict[tuple[str, str], int]] = {}
    char_by_key: dict[int, Character] = {}
    term_counts: dict[int, int] = {}
    term_by_key: dict[int, Term] = {}
    for _span, owner in drop_nested(found):
        if isinstance(owner, tuple):
            c, en, ar = owner
            char_by_key[id(c)] = c
            forms = char_forms.setdefault(id(c), {})
            forms[(en, ar)] = forms.get((en, ar), 0) + 1
        else:
            term_by_key[id(owner)] = owner
            term_counts[id(owner)] = term_counts.get(id(owner), 0) + 1
    chars = [
        CharacterHit(
            char_by_key[k],
            tuple(f for f in char_by_key[k].forms() if f in forms),  # name first, then aliases
            sum(forms.values()),
        )
        for k, forms in char_forms.items()
    ]
    terms = [TermHit(term_by_key[k], n) for k, n in term_counts.items()]
    phrases = [PhraseHit(p, n) for p in memory.phrases if (n := count_phrase(p.forms(), texts))]

    def by_count(hits):
        return tuple(sorted(hits, key=lambda h: -h.count))

    return Matches(by_count(chars), by_count(terms), by_count(phrases))


def _term_line(t: Term) -> str:
    line = f"- {t.term_en} ← {t.term_ar}"
    return line + f" (وأيضًا: {'، '.join(t.aliases)})" if t.aliases else line


_ADAPT_GENDER = re.compile(r"adapt\s+gender", re.IGNORECASE)
_FEMALE_FORM = re.compile(r"female\s*:\s*([^;]+)", re.IGNORECASE)


def _phrase_line(p: Phrase) -> str:
    """Phrase with gender guidance taken from its note: "adapt gender to subject"
    (the Arabic is masculine; adapt it), or an explicit "female: …" form."""
    line = f"- {p.phrase_en} ← {p.phrase_ar}"
    if _ADAPT_GENDER.search(p.notes):
        line += " (بصيغة المذكّر؛ طابِقها مع جنس الفاعل)"
    elif m := _FEMALE_FORM.search(p.notes):
        line += f" (للمؤنّث: {m.group(1).strip()})"
    return line


def _character_line(hit: CharacterHit) -> str:
    c = hit.character
    line = f"- {c.name_en} ← {c.name_ar}"
    note = gender_note(c.gender, c.name_ar)
    if note:
        line += f" — {note}"
    # one Arabic form per English alias: the first (approved) one; later forms with
    # the same English are accepted alternatives, not shown to the model
    shown = {c.name_en.casefold()}
    aliases = []
    for en, ar in hit.forms:
        if en.casefold() not in shown:
            shown.add(en.casefold())
            aliases.append(f"{en} ← {ar}")
    if aliases:
        line += "؛ ويُسمّى أيضًا: " + "، ".join(aliases)
    return line


def _example_lines(examples: Sequence[Example]) -> str:
    def flat(text: str) -> str:
        return " ".join(text.split())

    return "\n".join(f"- {flat(e.source)}\n  ← {flat(e.target)}" for e in examples)


def render(
    matches: Matches, style_rules: Sequence[str], summary: str, examples: Sequence[Example] = ()
) -> str:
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
            + "\n".join(_term_line(h.term) for h in matches.terms)
        )
    if matches.phrases:
        sections.append(
            "تعابير مفضّلة:\n" + "\n".join(_phrase_line(h.phrase) for h in matches.phrases)
        )
    if style_rules:
        sections.append("قواعد الأسلوب:\n" + "\n".join(f"- {r}" for r in style_rules))
    if examples:
        sections.append(
            "أمثلة من ترجمات اعتمدها المترجم لفقرات مشابهة (اقتدِ بأسلوبها ومفرداتها، "
            "ولا تترجمها):\n" + _example_lines(examples)
        )
    if summary:
        sections.append(f"ملخّص الفصل السابق (للسياق فقط، لا تترجمه):\n{summary}")
    if not sections:
        return ""
    return "ذاكرة الرواية:\n\n" + "\n\n".join(sections)


def build_context(
    memory: Memory,
    texts: Sequence[str],
    budget: int = DEFAULT_BUDGET,
    examples: Sequence[Example] = (),
) -> ContextBlock:
    """Render the memory relevant to ``texts`` within ``budget`` tokens, with
    ``examples`` (approved translations of similar paragraphs, most similar first)."""
    matches = find_matches(memory, texts)
    summary = memory.previous_summary
    terms = list(matches.terms)
    phrases = list(matches.phrases)
    kept = list(examples)
    dropped: list[str] = []

    def current() -> str:
        return render(
            Matches(matches.characters, tuple(terms), tuple(phrases)),
            memory.style_rules,
            summary,
            kept,
        )

    text = current()
    while estimate_tokens(text) > budget:
        if summary:
            summary = ""
            dropped.append("summary")
        elif kept:
            dropped.append(f"example:{kept.pop().segment_id}")  # least similar last
        elif phrases:
            dropped.append(f"phrase:{phrases.pop().phrase.phrase_en}")  # least frequent last
        elif terms:
            dropped.append(f"term:{terms.pop().term.term_en}")
        else:
            break  # only characters and style rules left: never dropped
        text = current()
    final = Matches(matches.characters, tuple(terms), tuple(phrases))
    return ContextBlock(
        text,
        estimate_tokens(text),
        final,
        tuple(dropped),
        estimate_tokens(text) > budget,
        tuple(kept),
    )
