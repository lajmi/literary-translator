"""Learning from the user's edits (Phase 5).

The revisions table is the source of truth. For every approved segment,
``edit_pairs`` reconstructs the machine draft the user actually started from and
the approved text; from those pairs this module derives:

- per-chapter statistics (``chapter_stats``): character edit rate and the share
  of segments approved unchanged — a falling edit rate means learning works;
- learned suggestions (``analyse``): word/phrase substitutions the user made in
  at least ``MIN_COUNT`` segments, proposed as a glossary term, a phrasebook
  entry or a style rule. They are never approved automatically.
  A substitution inside an approved character/term form («الشرطي العجوز» →
  «الشرطي الكهل») is proposed as an update of that entry instead (kind
  ``update``): a new entry would be undone by the consistency check, which keeps
  forcing the approved form. The old form can be kept as an accepted alternative.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Literal

from engine.memory import store
from engine.memory.matching import name_spans, term_spans

MIN_COUNT = 3  # segments with the same substitution before it is suggested
MAX_PHRASE_WORDS = 4  # longer rewrites are not systematic substitutions
LearnedKind = Literal["glossary", "phrasebook", "style", "update"]
KINDS: tuple[str, ...] = ("glossary", "phrasebook", "style", "update")


# --- edit pairs ------------------------------------------------------------------


@dataclass(frozen=True)
class EditPair:
    segment_id: int
    chapter_id: int
    project_id: int
    source_text: str
    machine_text: str  # the draft the user started from
    final_text: str  # the approved text

    @property
    def changed(self) -> bool:
        return " ".join(self.machine_text.split()) != " ".join(self.final_text.split())


def _machine_draft(revisions: Sequence[sqlite3.Row], fallback: str | None) -> str | None:
    """Replay a segment's text revisions and return the machine text that was on
    screen when the user's edits began.

    A model revision changes what is shown only if it replaced the shown text (its
    ``before`` is what was shown): re-translating a chapter rewrites
    ``machine_text`` but leaves a human final text on screen."""
    shown: str | None = None
    draft: str | None = None
    first_user_before: str | None = None
    for r in revisions:
        if r["source"] == "model":
            if shown is None or r["before"] == shown:
                shown = draft = r["after"]
        else:
            if first_user_before is None:
                first_user_before = r["before"]
            shown = r["after"]
    if draft is not None:
        return draft
    # history from before model drafts were recorded: the text the first edit replaced
    return first_user_before if first_user_before is not None else fallback


def edit_pairs(
    conn: sqlite3.Connection,
    *,
    project_id: int | None = None,
    chapter_id: int | None = None,
    changed_only: bool = True,
) -> list[EditPair]:
    """(machine draft → approved text, source) of approved, visible segments, in
    order. Pairs whose machine text was empty are always left out; unchanged ones
    too unless ``changed_only`` is False."""
    sql = (
        "SELECT s.id, s.chapter_id, c.project_id, s.source_text, s.machine_text, "
        "COALESCE(s.final_text, s.machine_text) AS final FROM segments s "
        "JOIN chapters c ON c.id = s.chapter_id "
        "WHERE s.status = 'approved' AND s.deleted_at IS NULL AND c.deleted_at IS NULL"
    )
    params: list[Any] = []
    if project_id is not None:
        sql += " AND c.project_id = ?"
        params.append(project_id)
    if chapter_id is not None:
        sql += " AND s.chapter_id = ?"
        params.append(chapter_id)
    rows = conn.execute(sql + " ORDER BY c.position, s.position", params).fetchall()
    if not rows:
        return []
    revisions: dict[int, list[sqlite3.Row]] = defaultdict(list)
    ids = [r["id"] for r in rows]
    for i in range(0, len(ids), 500):  # SQLite parameter limit
        chunk = ids[i : i + 500]
        for rev in conn.execute(
            "SELECT segment_id, before, after, source FROM revisions "
            f"WHERE action = 'edit' AND segment_id IN ({', '.join('?' * len(chunk))}) "
            "ORDER BY id",
            chunk,
        ):
            revisions[rev["segment_id"]].append(rev)
    pairs = []
    for r in rows:
        final = r["final"] or ""
        machine = _machine_draft(revisions[r["id"]], r["machine_text"])
        if not machine or not machine.strip() or not final.strip():
            continue
        pair = EditPair(r["id"], r["chapter_id"], r["project_id"], r["source_text"], machine, final)
        if pair.changed or not changed_only:
            pairs.append(pair)
    return pairs


# --- edit distance and statistics ------------------------------------------------


def edit_distance(a: str, b: str) -> int:
    """Character-level Levenshtein distance. The common prefix and suffix are
    trimmed first, so a small edit in a long paragraph is cheap."""
    start = 0
    while start < len(a) and start < len(b) and a[start] == b[start]:
        start += 1
    end_a, end_b = len(a), len(b)
    while end_a > start and end_b > start and a[end_a - 1] == b[end_b - 1]:
        end_a -= 1
        end_b -= 1
    a, b = a[start:end_a], b[start:end_b]
    if len(a) < len(b):
        a, b = b, a
    if not b:
        return len(a)
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        current = [i]
        for j, cb in enumerate(b, start=1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def edit_rate(pairs: Iterable[tuple[str, str]]) -> float | None:
    """Total edit distance / total length of the machine texts (None if empty)."""
    distance = length = 0
    for machine, final in pairs:
        distance += edit_distance(machine, final)
        length += len(machine)
    return distance / length if length else None


@dataclass(frozen=True)
class ChapterStats:
    chapter_id: int
    number: int  # 1-based position in the project
    title: str
    approved: int  # approved segments with a machine draft
    unchanged: int  # of those, approved without any change
    edit_rate: float | None  # None: nothing approved yet

    @property
    def unchanged_share(self) -> float | None:
        return self.unchanged / self.approved if self.approved else None


def chapter_stats(conn: sqlite3.Connection, project_id: int) -> list[ChapterStats]:
    """Per visible chapter, in order: edit rate and unchanged share of its approved
    segments."""
    by_chapter: dict[int, list[EditPair]] = defaultdict(list)
    for p in edit_pairs(conn, project_id=project_id, changed_only=False):
        by_chapter[p.chapter_id].append(p)
    chapters = conn.execute(
        "SELECT id, title FROM chapters WHERE project_id = ? AND deleted_at IS NULL "
        "ORDER BY position",
        (project_id,),
    ).fetchall()
    stats = []
    for number, ch in enumerate(chapters, start=1):
        pairs = by_chapter.get(ch["id"], [])
        stats.append(
            ChapterStats(
                ch["id"],
                number,
                ch["title"],
                len(pairs),
                sum(not p.changed for p in pairs),
                edit_rate((p.machine_text, p.final_text) for p in pairs),
            )
        )
    return stats


# --- Arabic-aware word diff --------------------------------------------------------

# harakat, Quranic marks, superscript alef, tatweel
_DIACRITICS = re.compile("[ؐ-ًؚ-ٰٟۖ-ۭـ]")
_WORD = re.compile(r"\w+")
# shared clitics stripped from both sides of a substitution: و/ف, ب/ك/ل, ال (or لل)
_CLITICS = re.compile("^(?:[وف])?(?:لل|(?:[بكل])?(?:ال)?)")


def strip_diacritics(text: str) -> str:
    return _DIACRITICS.sub("", text)


def words(text: str) -> list[str]:
    """Words without diacritics or punctuation."""
    return _WORD.findall(strip_diacritics(text))


@dataclass(frozen=True)
class Substitution:
    machine: str  # words as written (diacritics removed)
    final: str
    key: str  # normalised "machine→final" (shared clitics removed)


def _strip_shared_clitics(a: list[str], b: list[str]) -> tuple[list[str], list[str]]:
    prefix = ""
    for i in range(min(len(a[0]), len(b[0]))):
        if a[0][i] != b[0][i]:
            break
        prefix += a[0][i]
    clitic = _CLITICS.match(prefix).group(0)  # type: ignore[union-attr]
    if clitic and min(len(a[0]), len(b[0])) - len(clitic) >= 3:  # keep a 3-letter stem
        a = [a[0][len(clitic) :], *a[1:]]
        b = [b[0][len(clitic) :], *b[1:]]
    return a, b


def substitutions(machine: str, final: str) -> list[Substitution]:
    """Word/phrase replacements from ``machine`` to ``final``. Changes of
    diacritics or punctuation only are ignored, and so are pure insertions or
    deletions and rewrites longer than ``MAX_PHRASE_WORDS`` words."""
    a, b = words(machine), words(final)
    found = []
    matcher = SequenceMatcher(None, a, b, autojunk=False)
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op != "replace" or i2 - i1 > MAX_PHRASE_WORDS or j2 - j1 > MAX_PHRASE_WORDS:
            continue
        old, new = _strip_shared_clitics(a[i1:i2], b[j1:j2])
        if old == new:
            continue
        found.append(
            Substitution(" ".join(a[i1:i2]), " ".join(b[j1:j2]), f"{' '.join(old)}→{' '.join(new)}")
        )
    return found


# --- English counterpart --------------------------------------------------------------

_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "and",
        "or",
        "but",
        "if",
        "of",
        "to",
        "in",
        "on",
        "at",
        "by",
        "for",
        "with",
        "from",
        "as",
        "is",
        "was",
        "were",
        "be",
        "been",
        "are",
        "it",
        "its",
        "he",
        "she",
        "his",
        "her",
        "him",
        "they",
        "them",
        "their",
        "we",
        "us",
        "our",
        "you",
        "your",
        "i",
        "me",
        "my",
        "this",
        "that",
        "these",
        "those",
        "there",
        "here",
        "not",
        "no",
        "so",
        "do",
        "did",
        "does",
        "had",
        "has",
        "have",
        "up",
        "out",
        "into",
        "over",
        "then",
        "than",
        "very",
        "just",
        "what",
        "which",
        "who",
        "whom",
        "when",
        "where",
        "how",
        "all",
        "any",
        "some",
        "one",
        "s",
        "t",
    ]
)
_EN_WORD = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)?")


def _en_words(text: str) -> list[str]:
    return [w.lower().replace("’", "'").removesuffix("'s") for w in _EN_WORD.findall(text)]


def _ngrams(tokens: list[str], n_max: int = 3) -> set[tuple[str, ...]]:
    grams = set()
    for n in range(1, n_max + 1):
        for i in range(len(tokens) - n + 1):
            gram = tuple(tokens[i : i + n])
            if gram[0] in _STOPWORDS or gram[-1] in _STOPWORDS:
                continue
            grams.add(gram)
    return grams


def english_counterpart(
    sources: Sequence[str], corpus: Sequence[str], n_words: int | None = None
) -> str | None:
    """The English word or phrase (1–3 words) found in every one of ``sources``
    that is rarest in ``corpus`` (the project's approved sources). On a tie, the
    one closest to ``n_words`` words (the Arabic side's length), then the longer.
    None if no content word is shared, or the best one is too common to be a real
    counterpart (in more than half of the corpus)."""
    if not sources:
        return None
    shared = set.intersection(*(_ngrams(_en_words(s)) for s in sources))
    if not shared:
        return None
    docs = [set(_ngrams(_en_words(t))) for t in corpus]

    def frequency(gram: tuple[str, ...]) -> int:
        return sum(gram in d for d in docs)

    def closeness(gram: tuple[str, ...]) -> int:
        return abs(len(gram) - n_words) if n_words else 0

    best = min(shared, key=lambda g: (frequency(g), closeness(g), -len(g), g))
    if corpus and frequency(best) > max(len(sources), len(corpus) // 2):
        return None
    # the surface form from the first source (keeps capitals of names)
    pattern = r"\b" + r"\W+".join(re.escape(w) for w in best) + r"\b"
    m = re.search(pattern, sources[0].replace("’", "'"), re.IGNORECASE)
    return m.group(0) if m else " ".join(best)


# --- learned suggestions ----------------------------------------------------------------


@dataclass(frozen=True)
class Learned:
    id: int
    project_id: int
    key: str
    kind: LearnedKind
    machine_ar: str
    final_ar: str
    en: str | None
    count: int
    examples: tuple[int, ...]  # segment ids
    status: str
    created_at: str = ""
    updated_at: str = ""
    # kind "update": the approved entry whose Arabic form the user keeps changing
    target_kind: str | None = None  # "characters" | "glossary"
    target_id: int | None = None
    target_en: str | None = None  # the name, alias or term (English)
    target_old: str | None = None  # its approved Arabic form
    target_new: str | None = None  # that form with the substitution applied


def _learned(row: sqlite3.Row) -> Learned:
    data = dict(row)
    data["examples"] = tuple(json.loads(data["examples"]))
    return Learned(**data)


@dataclass
class _Candidate:
    segments: list[int] = field(default_factory=list)
    machine: Counter = field(default_factory=Counter)
    final: Counter = field(default_factory=Counter)
    sources: list[str] = field(default_factory=list)


def _surface(forms: Counter) -> str:
    """Shortest written form (the bare word rather than one with و/ب/ال), most
    frequent on a tie."""
    return min(forms, key=lambda f: (len(f), -forms[f], f))


@dataclass(frozen=True)
class _Target:
    kind: str  # "characters" | "glossary"
    id: int
    en: str
    old: str
    new: str


def _replace_in_form(form: str, key: str, machine: str, final: str) -> str | None:
    """``form`` with the substitution applied, or None if the replaced words are
    not in it. Words are compared without diacritics; the substitution may be the
    written words («العجوز» → «الكهل») or their stems after shared clitics (the
    normalised ``key``), in which case the form's own clitics are kept."""
    form_words = form.split()
    plain = [strip_diacritics(w) for w in form_words]
    old_stems, new_stems = (part.split() for part in key.split("→", 1))
    for old, new, stems in ((machine.split(), final.split(), False), (old_stems, new_stems, True)):
        n = len(old)
        for i in range(len(plain) - n + 1):
            window = plain[i : i + n]
            if not stems and window == old:
                return " ".join([*form_words[:i], *new, *form_words[i + n :]])
            if stems and window[1:] == old[1:]:
                clitic = _CLITICS.match(window[0]).group(0)  # type: ignore[union-attr]
                if window[0][len(clitic) :] == old[0]:
                    head = clitic + new[0]
                    return " ".join([*form_words[:i], head, *new[1:], *form_words[i + n :]])
    return None


def _found_in(sources: Sequence[str], spans) -> int:
    return sum(bool(spans([s])) for s in sources)


def _target(
    key: str,
    machine: str,
    final: str,
    sources: Sequence[str],
    characters: Sequence[store.Character],
    terms: Sequence[store.Term],
) -> _Target | None:
    """The approved character name/alias or term whose Arabic form contains the
    replaced words, and whose English occurs in at least half of the edits'
    sources (the longest such form wins: «الشرطي العجوز» over «العجوز»)."""
    need = max(1, (len(sources) + 1) // 2)
    found: list[_Target] = []
    for c in characters:
        for en, ar in c.forms():
            new = _replace_in_form(ar, key, machine, final)
            if new and new != ar and _found_in(sources, lambda t, en=en: name_spans(en, t)) >= need:
                found.append(_Target("characters", c.id, en, ar, new))  # type: ignore[arg-type]
    for t in terms:
        for ar in t.arabic_forms():
            new = _replace_in_form(ar, key, machine, final)
            spans = lambda x, t=t: term_spans(t.term_en, t.case_sensitive, x)  # noqa: E731
            if new and new != ar and _found_in(sources, spans) >= need:
                found.append(_Target("glossary", t.id, t.term_en, ar, new))  # type: ignore[arg-type]
    return max(found, key=lambda f: len(f.old)) if found else None


def _classify(en: str | None) -> tuple[LearnedKind, str | None]:
    """A shared English word → glossary (capitalised) or phrasebook; otherwise a
    style rule."""
    if en is None:
        return "style", None
    return ("glossary" if en[:1].isupper() else "phrasebook"), en


def _known_pairs(conn: sqlite3.Connection, project_id: int) -> set[tuple[str, str]]:
    """(english lower-case, arabic) of every approved name/alias, term and phrase."""
    pairs: set[tuple[str, str]] = set()
    for c in store.list_entries(conn, "characters", project_id, "approved"):
        pairs |= {(en.lower(), ar) for en, ar in c.forms()}  # type: ignore[union-attr]
    for t in store.list_entries(conn, "glossary", project_id, "approved"):
        pairs |= {(t.term_en.lower(), ar) for ar in t.arabic_forms()}  # type: ignore[union-attr]
    for p in store.effective_phrasebook(conn, project_id):
        pairs.add((p.phrase_en.lower(), p.phrase_ar))
    return pairs


def analyse(conn: sqlite3.Connection, project_id: int, min_count: int = MIN_COUNT) -> list[Learned]:
    """Recompute the substitutions of a project's approved edits and store those
    seen in at least ``min_count`` segments as suggestions. Counts and examples of
    pending suggestions are refreshed, and pending ones that no longer qualify are
    removed; approved and rejected ones are left alone (a rejected substitution is
    never proposed again). Returns the pending ones."""
    pairs = edit_pairs(conn, project_id=project_id)
    candidates: dict[str, _Candidate] = defaultdict(_Candidate)
    for p in pairs:
        for sub in {s.key: s for s in substitutions(p.machine_text, p.final_text)}.values():
            c = candidates[sub.key]
            c.segments.append(p.segment_id)
            c.machine[sub.machine] += 1
            c.final[sub.final] += 1
            c.sources.append(p.source_text)
    frequent = {k: c for k, c in candidates.items() if len(c.segments) >= min_count}
    corpus = (
        [p.source_text for p in edit_pairs(conn, project_id=project_id, changed_only=False)]
        if frequent
        else []
    )
    terms = store.list_entries(conn, "glossary", project_id, "approved")
    characters = store.list_entries(conn, "characters", project_id, "approved")
    known = _known_pairs(conn, project_id)
    kept: list[str] = []
    with conn:
        for key, c in frequent.items():
            machine, final = _surface(c.machine), _surface(c.final)
            target = _target(key, machine, final, c.sources, characters, terms)  # type: ignore[arg-type]
            if target is not None:
                kind, en = "update", target.en
            else:
                en = english_counterpart(c.sources, corpus, len(final.split()))
                kind, en = _classify(en)
                if en and (en.lower(), final) in known:
                    continue  # the approved memory already says so
            kept.append(key)
            examples = json.dumps(c.segments)
            t = target or _Target("", None, None, None, None)  # type: ignore[arg-type]
            conn.execute(
                "INSERT INTO learned_suggestions "
                "(project_id, key, kind, machine_ar, final_ar, en, count, examples, "
                "target_kind, target_id, target_en, target_old, target_new) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (project_id, key) DO UPDATE SET kind = excluded.kind, "
                "machine_ar = excluded.machine_ar, final_ar = excluded.final_ar, "
                "en = excluded.en, count = excluded.count, examples = excluded.examples, "
                "target_kind = excluded.target_kind, target_id = excluded.target_id, "
                "target_en = excluded.target_en, target_old = excluded.target_old, "
                "target_new = excluded.target_new, "
                "updated_at = datetime('now') WHERE status = 'suggested'",
                (
                    project_id,
                    key,
                    kind,
                    machine,
                    final,
                    en,
                    len(c.segments),
                    examples,
                    t.kind or None,
                    t.id,
                    t.en,
                    t.old,
                    t.new,
                ),
            )
        # pending suggestions that no longer qualify (edits changed, memory knows them)
        conn.execute(
            "DELETE FROM learned_suggestions WHERE project_id = ? AND status = 'suggested' "
            f"AND key NOT IN ({', '.join('?' * len(kept))})",
            (project_id, *kept),
        )
    return list_learned(conn, project_id, "suggested")


def list_learned(
    conn: sqlite3.Connection, project_id: int, status: str | None = None
) -> list[Learned]:
    sql = "SELECT * FROM learned_suggestions WHERE project_id = ?"
    params: list[Any] = [project_id]
    if status is not None:
        sql += " AND status = ?"
        params.append(status)
    return [_learned(r) for r in conn.execute(sql + " ORDER BY count DESC, id", params)]


def get_learned(conn: sqlite3.Connection, learned_id: int) -> Learned | None:
    row = conn.execute("SELECT * FROM learned_suggestions WHERE id = ?", (learned_id,)).fetchone()
    return _learned(row) if row else None


def for_segment(conn: sqlite3.Connection, segment_id: int) -> list[Learned]:
    """Pending suggestions learned (partly) from this segment's edit."""
    project = conn.execute(
        "SELECT c.project_id FROM segments s JOIN chapters c ON c.id = s.chapter_id WHERE s.id = ?",
        (segment_id,),
    ).fetchone()
    if project is None:
        return []
    return [
        item
        for item in list_learned(conn, project["project_id"], "suggested")
        if segment_id in item.examples
    ]


def _set_status(conn: sqlite3.Connection, learned_id: int, status: str) -> None:
    with conn:
        conn.execute(
            "UPDATE learned_suggestions SET status = ?, updated_at = datetime('now') WHERE id = ?",
            (status, learned_id),
        )


def reject(conn: sqlite3.Connection, learned_id: int) -> Learned:
    """Reject: kept, so the same substitution is not proposed again."""
    item = get_learned(conn, learned_id)
    if item is None:
        raise KeyError(f"learned suggestion {learned_id} not found")
    _set_status(conn, learned_id, "rejected")
    return get_learned(conn, learned_id)  # type: ignore[return-value]


def _update_entry(conn: sqlite3.Connection, item: Learned, ar: str, keep_old: bool) -> store.Entry:
    """Give the target entry of an ``update`` suggestion its new Arabic form
    ``ar``; with ``keep_old`` the old form stays accepted (glossary alias, or a
    character alias with the same English, which the consistency check accepts
    as an alternative)."""
    old, kind = item.target_old, item.target_kind
    entry = store.get(conn, kind, item.target_id) if kind and item.target_id else None  # type: ignore[arg-type]
    if isinstance(entry, store.Term):
        if entry.term_ar == old:
            aliases = (*entry.aliases, old) if keep_old else entry.aliases
            return store.update(conn, "glossary", entry.id, term_ar=ar, aliases=aliases)  # type: ignore[arg-type]
        if old in entry.aliases:
            aliases = [a for a in entry.aliases if keep_old or a != old]
            return store.update(conn, "glossary", entry.id, aliases=(*aliases, ar))  # type: ignore[arg-type]
    elif isinstance(entry, store.Character):
        en = (item.target_en or "").casefold()
        kept = (store.Alias(item.target_en, old),) if keep_old else ()  # type: ignore[arg-type]
        if entry.name_en.casefold() == en and entry.name_ar == old:
            return store.update(
                conn,
                "characters",
                entry.id,
                name_ar=ar,
                aliases=(*entry.aliases, *kept),  # type: ignore[arg-type]
            )
        aliases = list(entry.aliases)
        for i, a in enumerate(aliases):
            if a.en.casefold() == en and a.ar == old:
                aliases[i : i + 1] = [store.Alias(a.en, ar), *kept]
                return store.update(conn, "characters", entry.id, aliases=tuple(aliases))  # type: ignore[arg-type]
    raise store.InvalidEntryError(
        f"the entry «{item.target_en}» no longer has the form «{old}»; analyse again"
    )


def approve(
    conn: sqlite3.Connection,
    learned_id: int,
    *,
    kind: LearnedKind | None = None,
    en: str | None = None,
    ar: str | None = None,
    rule: str | None = None,
    keep_old: bool = False,
) -> store.Entry:
    """Turn a learned suggestion into an approved memory entry of its project,
    optionally corrected (``kind``, English ``en``, Arabic ``ar``, style ``rule``).
    A glossary term that already exists gets the new Arabic form.

    An ``update`` suggestion changes its target entry's form to ``ar`` (default:
    the proposed full form), keeping the old form as an accepted alternative if
    ``keep_old``. Choosing another kind creates a new entry instead."""
    item = get_learned(conn, learned_id)
    if item is None:
        raise KeyError(f"learned suggestion {learned_id} not found")
    kind = kind or item.kind
    if kind not in KINDS:
        raise store.InvalidEntryError(f"kind must be one of {KINDS}")
    if kind == "update":
        if item.kind != "update":
            raise store.InvalidEntryError("this suggestion has no entry to update")
        entry = _update_entry(conn, item, (ar or item.target_new or "").strip(), keep_old)
        _set_status(conn, learned_id, "approved")
        return entry
    en = (en if en is not None else item.en or "").strip()
    ar = (ar if ar is not None else item.final_ar).strip()
    note = f"learned from {item.count} edits (the model wrote «{item.machine_ar}»)"
    entry: store.Entry
    if kind == "style":
        text = rule or f"اكتب «{ar}» بدلًا من «{item.machine_ar}»."
        entry = store.add(conn, store.StyleRule(item.project_id, text))
    elif not en:
        raise store.InvalidEntryError(f"a {kind} entry needs the English word or phrase (en)")
    elif kind == "glossary":
        existing = store.find_by_key(conn, "glossary", item.project_id, en)
        if existing is not None:
            entry = store.update(conn, "glossary", existing.id, term_ar=ar, status="approved")  # type: ignore[arg-type]
        else:
            entry = store.add(conn, store.Term(item.project_id, en, ar, notes=note))
    else:
        existing = store.find_by_key(conn, "phrasebook", item.project_id, en)
        if existing is not None:
            entry = store.update(conn, "phrasebook", existing.id, phrase_ar=ar)  # type: ignore[arg-type]
        else:
            entry = store.add(conn, store.Phrase(item.project_id, en, ar, notes=note))
    _set_status(conn, learned_id, "approved")
    return entry
