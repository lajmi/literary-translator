"""Suggest new names and terms after a chapter is translated.

1. ``find_candidates`` (pure): capitalised words/phrases of the English source
   that are not at a sentence start and occur at least twice, or that appear in
   a dialogue tag ("said Sunny", "Sunny asked"); known entries (any status,
   including rejected) are excluded.
2. ``propose``: ONE request to the translation model, JSON output, asking for
   each candidate's type (character/place/term), Arabic rendering and gender.
   The reply is validated item by item; if it is not valid JSON at all it is
   retried once, then skipped.
3. ``store_suggestions``: saved with status "suggested", never auto-approved.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from engine import db
from engine.memory import store
from engine.memory.store import Character, Term
from engine.translator.ollama_client import OllamaClient, OllamaError

MAX_CANDIDATES = 40
MIN_COUNT = 2
EXAMPLE_CHARS = 160
TYPES = ("character", "place", "term")

_CAP_WORD = r"(?:[A-Z][a-z]+(?:[’'-][A-Za-z]+)*|[A-Z]{2,})"
_CAP_PHRASE = re.compile(rf"{_CAP_WORD}(?:\s+{_CAP_WORD})*")
_POSSESSIVE = re.compile(r"[’']s?$")
_SPEECH_VERBS = (
    "said|asked|replied|answered|whispered|shouted|yelled|muttered|murmured|added|"
    "cried|called|exclaimed|snapped|growled|sighed|continued|repeated|insisted"
)
_TAG_AFTER = re.compile(rf"\b(?:{_SPEECH_VERBS})\s+({_CAP_PHRASE.pattern})")
_TAG_BEFORE = re.compile(rf"({_CAP_PHRASE.pattern})\s+(?:{_SPEECH_VERBS})\b")
_SENTENCE_END = re.compile(r"[.!?…:;]\s*[\"“”'‘’«»)\]]*\s*$")
_OPENERS = "\"“‘'«([—–- \t"

# Capitalised mid-sentence for reasons other than being a name.
STOPWORDS = frozenset(
    [
        "I",
        "I'm",
        "I'll",
        "I've",
        "I'd",
        "Mr",
        "Mrs",
        "Ms",
        "Miss",
        "Dr",
        "Sir",
        "Madam",
        "OK",
        "Okay",
        "TV",
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ]
)


class ProposalError(ValueError):
    """The model's reply is not a usable JSON object."""


@dataclass
class Candidate:
    name: str
    count: int = 0  # occurrences not at a sentence start
    in_dialogue_tag: bool = False
    example: str = ""


@dataclass(frozen=True)
class Proposal:
    en: str
    type: str  # character | place | term
    ar: str
    gender: str = "unknown"


@dataclass
class ExtractResult:
    candidates: list[Candidate] = field(default_factory=list)
    proposals: list[Proposal] = field(default_factory=list)
    stored: list[str] = field(default_factory=list)  # suggestion ids, e.g. "c3", "g7"
    skipped_items: int = 0  # invalid items in the model reply
    error: str = ""  # set if the model reply was unusable after the retry


def _at_sentence_start(text: str, start: int) -> bool:
    before = text[:start].rstrip(_OPENERS)
    return not before or bool(_SENTENCE_END.search(before))


def _clean(name: str) -> str:
    return _POSSESSIVE.sub("", name.strip())


def _example(text: str, start: int) -> str:
    left = max(text.rfind(". ", 0, start), text.rfind("\n", 0, start))
    snippet = text[left + 1 :].strip()
    return snippet[:EXAMPLE_CHARS] + ("…" if len(snippet) > EXAMPLE_CHARS else "")


def find_candidates(texts: Iterable[str], known: Iterable[str]) -> list[Candidate]:
    """Candidate proper nouns / Capitalised Terms, most frequent first."""
    known_cf = {k.casefold() for k in known}
    found: dict[str, Candidate] = {}

    def get(name: str) -> Candidate | None:
        name = _clean(name)
        words = name.split()
        if not name or all(w in STOPWORDS for w in words):
            return None
        cf = name.casefold()
        # known already, also as a plural of a known entry ("Aspects" when "Aspect" exists)
        if cf in known_cf or (cf.endswith("s") and (cf[:-1] in known_cf or cf[:-2] in known_cf)):
            return None
        key = name.casefold()
        if key not in found:
            found[key] = Candidate(name)
        return found[key]

    for text in texts:
        for m in _CAP_PHRASE.finditer(text):
            phrase, start = m.group(0), m.start()
            if _at_sentence_start(text, start):
                # "His Aspects", "But Sunny": the first word is capitalised only
                # because it starts the sentence; keep the rest.
                first, _, rest = phrase.partition(" ")
                if not rest:
                    continue
                phrase, start = rest.strip(), start + len(first) + 1
            cand = get(phrase)
            if cand:
                cand.count += 1
                cand.example = cand.example or _example(text, start)
        for pattern in (_TAG_AFTER, _TAG_BEFORE):
            for m in pattern.finditer(text):
                cand = get(m.group(1))
                if cand:
                    cand.in_dialogue_tag = True
                    cand.example = cand.example or _example(text, m.start())
    # Fold plurals into their singular ("Aspects" -> "Aspect"); matching handles plurals.
    for key in [k for k in found if k.endswith("s") and k[:-1] in found]:
        plural, singular = found.pop(key), found[key[:-1]]
        singular.count += plural.count
        singular.in_dialogue_tag |= plural.in_dialogue_tag
    keep = [c for c in found.values() if c.count >= MIN_COUNT or c.in_dialogue_tag]
    keep.sort(key=lambda c: (-c.count, c.name))
    return keep[:MAX_CANDIDATES]


PROMPT = """\
أنت تساعد مترجمًا أدبيًا ينقل رواية من الإنجليزية إلى العربية الفصحى.
فيما يلي أسماء ومصطلحات وردت في فصل من الرواية، مع جملة من سياق كل منها.
لكل عنصر حدّد:
- type: "character" لشخصية، أو "place" لمكان، أو "term" لمصطلح أو لقب أو شيء.
- ar: صيغة عربية واحدة فقط (نقل صوتي لأسماء الأعلام دون ترجمة معناها، وترجمة دقيقة للمصطلحات).
- gender: "male" أو "female" أو "unknown" (للشخصيات فقط).
أعد JSON فقط بهذا الشكل، دون أي نص آخر:
{"items": [{"en": "...", "type": "character", "ar": "...", "gender": "male"}]}

العناصر:
"""

_ARABIC = re.compile(r"[؀-ۿ]")
_LATIN = re.compile(r"[A-Za-z]")
_ALTERNATIVES = re.compile(r"[/|]|\s(?:أو)\s")


def build_prompt(candidates: Sequence[Candidate]) -> str:
    lines = [f"- {c.name}: {c.example}" for c in candidates]
    return PROMPT + "\n".join(lines)


def parse_proposals(raw: str, candidates: Sequence[Candidate]) -> tuple[list[Proposal], int]:
    """Validate the model's JSON. Returns (valid proposals, number of invalid items).
    Raises ProposalError if the reply is not a JSON object with an "items" list."""
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.strip("`").removeprefix("json").strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProposalError(f"invalid JSON: {exc}") from exc
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ProposalError('expected an object with an "items" list')
    names = {c.name.casefold(): c.name for c in candidates}
    proposals: dict[str, Proposal] = {}
    invalid = 0
    for item in items:
        if not isinstance(item, dict):
            invalid += 1
            continue
        en = names.get(str(item.get("en", "")).strip().casefold())
        kind = str(item.get("type", "")).strip().lower()
        ar = str(item.get("ar", "")).strip()
        gender = str(item.get("gender", "unknown")).strip().lower()
        if (
            en is None
            or en.casefold() in proposals
            or kind not in TYPES
            or not _ARABIC.search(ar)
            or _LATIN.search(ar)
            or _ALTERNATIVES.search(ar)  # "الوجه/الجانب": one form is needed
        ):
            invalid += 1
            continue
        if kind != "character" or gender not in ("male", "female"):
            gender = "unknown"
        proposals[en.casefold()] = Proposal(en, kind, ar, gender)
    return list(proposals.values()), invalid


async def propose(
    client: OllamaClient, candidates: Sequence[Candidate]
) -> tuple[list[Proposal], int, str]:
    """Ask the model once (one retry on unusable JSON). Returns
    (proposals, invalid item count, error message or "")."""
    messages = [{"role": "user", "content": build_prompt(candidates)}]
    error = ""
    for _ in range(2):
        try:
            result = await client.chat(messages, fmt="json")
            proposals, invalid = parse_proposals(result.text, candidates)
            return proposals, invalid, ""
        except (ProposalError, OllamaError) as exc:
            error = str(exc)
    return [], 0, error


def known_forms(conn: sqlite3.Connection, project_id: int) -> set[str]:
    """English forms of every character/term of the project, any status."""
    forms: set[str] = set()
    for c in store.list_entries(conn, "characters", project_id):
        forms.update(en for en, _ in c.forms())  # type: ignore[union-attr]
    for t in store.list_entries(conn, "glossary", project_id):
        forms.add(t.term_en)  # type: ignore[union-attr]
    return forms


def store_suggestions(
    conn: sqlite3.Connection, project_id: int, chapter_id: int, proposals: Iterable[Proposal]
) -> list[str]:
    """Save proposals as suggestions; returns their ids ("c<id>" / "g<id>")."""
    ids = []
    for p in proposals:
        if p.type == "character":
            if store.find_by_key(conn, "characters", project_id, p.en):
                continue
            entry = store.add(
                conn,
                Character(
                    project_id, p.en, p.ar, p.gender,  # type: ignore[arg-type]
                    first_chapter_id=chapter_id, status="suggested",
                ),
            )  # fmt: skip
            ids.append(f"c{entry.id}")
        else:
            if store.find_by_key(conn, "glossary", project_id, p.en):
                continue
            category = "place" if p.type == "place" else "term"
            entry = store.add(conn, Term(project_id, p.en, p.ar, category, status="suggested"))
            ids.append(f"g{entry.id}")
    return ids


async def extract_chapter(
    conn: sqlite3.Connection, client: OllamaClient, chapter_id: int
) -> ExtractResult:
    """Find, propose and store suggestions for one chapter."""
    chapter = db.get_chapter(conn, chapter_id)
    if chapter is None:
        raise KeyError(f"chapter {chapter_id} not found")
    texts = [s.source_text for s in db.list_segments(conn, chapter_id) if s.kind != "heading"]
    result = ExtractResult(find_candidates(texts, known_forms(conn, chapter.project_id)))
    if not result.candidates:
        return result
    result.proposals, result.skipped_items, result.error = await propose(client, result.candidates)
    result.stored = store_suggestions(conn, chapter.project_id, chapter_id, result.proposals)
    return result
