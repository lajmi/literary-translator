"""Check that approved names/terms found in a source segment appear, in their
approved Arabic form, in its translation.

Arabic matching is tolerant of what Arabic grammar attaches to a word:
- prefixes و ف (conjunctions), ب ك ل (prepositions) and the article ال,
  including ل + ال → لل («للكابوس» for «الكابوس»);
- common suffixes: pronouns (ه ها هم …), plural/dual endings (ات ون ين ان);
- diacritics and tatweel are ignored; أ إ آ ٱ → ا and ى → ي.
"""

from __future__ import annotations

import re
from functools import lru_cache

from engine.memory.context import Memory, find_matches

_DIACRITICS = re.compile("[ؐ-ًؚ-ٰٟۖ-ۭـ]")
_LETTER = "ء-يٱ-ۓ"
_SUFFIXES = "ه|ها|هم|هن|هما|ي|ك|كم|كما|نا|ات|ون|ين|ان|ة"


def normalize_ar(text: str) -> str:
    text = _DIACRITICS.sub("", text)
    # alef with hamza above/below, madda, wasla -> bare alef; alef maqsura -> yaa
    return text.translate(str.maketrans("\u0623\u0625\u0622\u0671\u0649", "\u0627" * 4 + "\u064a"))


@lru_cache(maxsize=4096)
def arabic_pattern(form: str) -> re.Pattern[str]:
    """Regex for an approved Arabic form with optional attached prefixes/suffixes."""
    words = normalize_ar(form).split()
    if not words:
        return re.compile(r"(?!)")
    first = words[0]
    if first.startswith("ال") and len(first) > 2:
        # «الكابوس», «والكابوس», «بالكابوس», «للكابوس», «فللكابوس»
        head = rf"(?:[وف]?(?:[بك]?ال|لل)){re.escape(first[2:])}"
    else:
        # «صني», «وصني», «لصني», «بالمستيقظ» for «مستيقظ»
        head = rf"(?:[وف]?[بكل]?(?:ال)?){re.escape(first)}"
    body = r"\s+".join([head, *(re.escape(w) for w in words[1:])])
    return re.compile(rf"(?<![{_LETTER}]){body}(?:{_SUFFIXES})?(?![{_LETTER}])")


def contains_form(translation: str, form: str) -> bool:
    return bool(arabic_pattern(form).search(normalize_ar(translation)))


def required_forms(memory: Memory, source: str) -> list[tuple[str, str]]:
    """(English, approved Arabic) pairs that occur in ``source``: every character
    name/alias form found, and every glossary term found."""
    matches = find_matches(memory, [source])
    pairs = [form for hit in matches.characters for form in hit.forms]
    pairs += [(hit.term.term_en, hit.term.term_ar) for hit in matches.terms]
    return pairs


def missing_forms(memory: Memory, source: str, translation: str) -> list[tuple[str, str]]:
    """Required pairs whose Arabic form is absent from ``translation``."""
    return [
        (en, ar) for en, ar in required_forms(memory, source) if not contains_form(translation, ar)
    ]


def reminder(missing: list[tuple[str, str]]) -> str:
    """Stronger instruction for the one retry of a segment."""
    lines = "\n".join(f"- {en} ← {ar}" for en, ar in missing)
    return (
        "تنبيه مهم: يجب أن تظهر في ترجمتك الأسماء والمصطلحات التالية بصيغتها المعتمدة "
        f"حرفيًا (مع جواز إلحاق و ف ب ل ك ال بها):\n{lines}"
    )
