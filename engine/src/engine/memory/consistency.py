"""Check that approved names/terms found in a source segment appear, in their
approved Arabic form, in its translation.

The check is about word choice, not grammar, so each word of the approved form
may carry what Arabic grammar attaches to it:
- prefixes و ف ب ك ل on the first word, including ل + ال → لل («للكابوس»);
- the article ال or not (definiteness depends on the sentence: «أن تصبح مستيقظًا»
  satisfies «المستيقظ», «كابوسك الأول» satisfies «الكابوس الأول»);
- plural/feminine endings ات ون ين ان ة, with final ة → ات / ت («سماتك» for
  «السمة», «تعويذته» for «التعويذة»);
- pronoun suffixes (ه ها هم … ك نا) and the accusative tanween alef («مستيقظًا»);
- diacritics and tatweel are ignored; أ إ آ ٱ → ا and ى → ي.
Different words are never accepted: «الشرطي القديم» does not satisfy «الشرطي العجوز».
"""

from __future__ import annotations

import re
from functools import lru_cache

from engine.memory.context import Memory, find_matches

_DIACRITICS = re.compile("[ؐ-ًؚ-ٰٟۖ-ۭـ]")
_LETTER = "ء-يٱ-ۓ"
_PRONOUNS = "ه|ها|هم|هن|هما|ي|ك|كم|كما|نا"
_ENDINGS = "ات|ون|ين|ان|ة"


def normalize_ar(text: str) -> str:
    text = _DIACRITICS.sub("", text)
    # alef with hamza above/below, madda, wasla -> bare alef; alef maqsura -> yaa
    return text.translate(str.maketrans("\u0623\u0625\u0622\u0671\u0649", "\u0627" * 4 + "\u064a"))


def _word_pattern(word: str) -> str:
    core = word[2:] if word.startswith("ال") and len(word) > 2 else word
    if core.endswith("ة") and len(core) > 1:
        body = rf"{re.escape(core[:-1])}(?:ة|ات|ت(?=(?:{_PRONOUNS})))"
    else:
        body = re.escape(core)
    return rf"{body}(?:{_ENDINGS})?(?:{_PRONOUNS})?ا?"


@lru_cache(maxsize=4096)
def arabic_pattern(form: str) -> re.Pattern[str]:
    """Regex for an approved Arabic form, tolerant of attached grammar (see module doc)."""
    words = normalize_ar(form).split()
    if not words:
        return re.compile(r"(?!)")
    head = rf"(?:[وف]?(?:لل|[بكل]?(?:ال)?)){_word_pattern(words[0])}"
    rest = [rf"(?:ال)?{_word_pattern(w)}" for w in words[1:]]
    body = r"\s+".join([head, *rest])
    return re.compile(rf"(?<![{_LETTER}]){body}(?![{_LETTER}])")


def contains_form(translation: str, form: str) -> bool:
    return bool(arabic_pattern(form).search(normalize_ar(translation)))


def required_forms(memory: Memory, source: str) -> list[tuple[str, tuple[str, ...]]]:
    """(English, accepted Arabic forms) for what occurs in ``source``: each character
    name/alias found (its Arabic form, or that of another alias with the same
    English), and each glossary term found (its
    Arabic form or any of its aliases, e.g. a broken plural). The first form is the
    approved one."""
    matches = find_matches(memory, [source])
    pairs = []
    for hit in matches.characters:
        # forms sharing an English name/alias are alternatives (an old form kept
        # when a learned suggestion updated the entry); the first one is approved
        alternatives: dict[str, list[str]] = {}
        for en, ar in hit.character.forms():
            alternatives.setdefault(en.casefold(), []).append(ar)
        seen = set()
        for en, _ in hit.forms:
            if en.casefold() not in seen:
                seen.add(en.casefold())
                pairs.append((en, tuple(dict.fromkeys(alternatives[en.casefold()]))))
    pairs += [(hit.term.term_en, hit.term.arabic_forms()) for hit in matches.terms]
    return pairs


def missing_forms(memory: Memory, source: str, translation: str) -> list[tuple[str, str]]:
    """(English, approved Arabic) for required entries none of whose accepted
    Arabic forms appears in ``translation``."""
    return [
        (en, forms[0])
        for en, forms in required_forms(memory, source)
        if not any(contains_form(translation, f) for f in forms)
    ]


def reminder(missing: list[tuple[str, str]]) -> str:
    """Stronger instruction for the one retry of a segment."""
    lines = "\n".join(f"- {en} ← {ar}" for en, ar in missing)
    return (
        "تنبيه مهم: يجب أن تظهر في ترجمتك الأسماء والمصطلحات التالية بصيغتها المعتمدة "
        f"حرفيًا (مع جواز إلحاق و ف ب ل ك ال بها):\n{lines}"
    )
