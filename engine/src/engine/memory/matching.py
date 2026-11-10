"""Find memory entries (names, aliases, terms, phrases) in English source text.

Rules:
- Whole words only; internal whitespace is flexible ("Nightmare  Spell").
- Names and terms also match plural and possessive forms: "Awakened",
  "Awakeneds", "Sunny's", "the Sleepers'".
- Phrasebook entries match their listed variants exactly (no automatic
  inflection): "shrug", "shrugs", "shrugged", "shrugging".
- Glossary terms are case-insensitive unless flagged case-sensitive.
- Character names have no flag: a form written with a capital letter is matched
  case-sensitively (so "Sunny" ≠ "sunny day", "Rain" ≠ "the rain"); lower-case
  aliases ("the old policeman") are case-insensitive.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

_PLURAL_POSSESSIVE = r"(?:e?s)?(?:['’]s|['’])?"


@lru_cache(maxsize=4096)
def english_pattern(form: str, case_sensitive: bool, inflect: bool) -> re.Pattern[str]:
    """Regex for ``form`` as whole words, optionally allowing plural/possessive."""
    words = [re.escape(w) for w in form.split()]
    body = r"\s+".join(words)
    suffix = _PLURAL_POSSESSIVE if inflect else ""
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.compile(rf"(?<![\w’'-]){body}{suffix}(?![\w’'-])", flags)


def name_is_case_sensitive(form: str) -> bool:
    """Character names/aliases: capitalised forms are proper nouns."""
    return form[:1].isupper()


def count(pattern: re.Pattern[str], texts: Iterable[str]) -> int:
    return sum(len(pattern.findall(t)) for t in texts)


def count_name(form: str, texts: Iterable[str]) -> int:
    return count(english_pattern(form, name_is_case_sensitive(form), True), texts)


def count_term(term: str, case_sensitive: bool, texts: Iterable[str]) -> int:
    return count(english_pattern(term, case_sensitive, True), texts)


def count_phrase(forms: Iterable[str], texts: Iterable[str]) -> int:
    texts = list(texts)
    return sum(count(english_pattern(f, False, False), texts) for f in forms)
