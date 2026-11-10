"""Heuristic gender-agreement check for narration.

Looks only at the word directly before a character's Arabic name or alias, in
narration segments, outside «…» dialogue (where «نظرتُ» "I looked" is spelled
like «نظرتْ» "she looked"):

- male character: a feminine-marked verb before the name is an error —
  كانت/بدأت/أصبحت/ظلت/صارت/باتت, or a verb ending in ت, optionally with an
  object pronoun («أعطته ساني»). Nouns («صوت ساني», «أخت ساني»), feminine plurals
  in ات and masculine verbs whose root ends in ت («التفت ساني») are excluded.
- female character: a masculine auxiliary or common narrative verb before the
  name (كان/بدأ/أصبح…, قال/نظر/ابتسم…) is an error.

It is deliberately narrow: it only reports patterns gemma3:12b was seen to get
wrong, so a hit is almost always a real mistake.
"""

from __future__ import annotations

import re

from engine.memory.consistency import normalize_ar
from engine.memory.context import Memory, find_matches

_LETTER = "ء-يٱ-ۓ"
_QUOTED = re.compile(r"«[^»]*(?:»|$)")
_PREFIX = "[وف]?"
_FEM_AUX = {"كانت", "بدات", "اصبحت", "ظلت", "صارت", "باتت", "راحت"}
_MASC_AUX = {"كان", "بدا", "اصبح", "ظل", "صار", "بات", "راح"}
_MASC_VERBS = {
    "قال", "نظر", "ابتسم", "شعر", "رد", "سال", "اجاب", "هز", "اوما", "صرخ", "همس", "وقف",
    "جلس", "راي", "فكر", "ضحك", "تنهد", "رمش", "عاد", "ذهب", "ادرك", "حاول", "اخذ", "رفع",
}  # fmt: skip
# Words ending in ت that are not feminine verbs.
_NOT_FEM = {
    "صوت", "وقت", "بيت", "اخت", "بنت", "موت", "صمت", "سكوت", "تحت", "ذات", "زيت", "سبت",
    "التفت", "سكت", "ثبت", "مات", "بات", "فات", "افلت", "انفلت", "كبت", "بهت", "خفت",
    "نحت", "لفت", "شتت",
}  # fmt: skip
_OBJECT = re.compile(r"(?:ه|ها|هم|هن|ني|ك|كم|نا)$")


def strip_dialogue(text: str) -> str:
    return _QUOTED.sub(" ", text)


def _feminine_verb(word: str) -> bool:
    word = re.sub(rf"^{_PREFIX}", "", word) if word[:1] in "وف" and len(word) > 3 else word
    if word in _FEM_AUX:
        return True
    candidates = [word] + ([_OBJECT.sub("", word)] if _OBJECT.search(word) else [])
    return any(
        w.endswith("ت") and not w.endswith("ات") and len(w) >= 3 and w not in _NOT_FEM
        for w in candidates
    )


def _masculine_verb(word: str) -> bool:
    word = word[1:] if word[:1] in "وف" and len(word) > 3 else word
    return word in _MASC_AUX or word in _MASC_VERBS


def gender_issues(
    memory: Memory, source: str, kind: str, translation: str
) -> list[tuple[str, str, str]]:
    """(English name, Arabic name, gender) of characters with a wrong-gender form
    directly before their name. Narration segments only."""
    if kind != "narration":
        return []
    text = normalize_ar(strip_dialogue(translation))
    issues = []
    for hit in find_matches(memory, [source]).characters:
        c = hit.character
        if c.gender not in ("male", "female"):
            continue
        wrong = _feminine_verb if c.gender == "male" else _masculine_verb
        for _, ar in c.forms():
            name = r"\s+".join(re.escape(w) for w in normalize_ar(ar).split())
            pattern = rf"(?<![{_LETTER}])([{_LETTER}]+)\s+{name}(?![{_LETTER}])"
            if any(wrong(m.group(1)) for m in re.finditer(pattern, text)):
                issues.append((c.name_en, c.name_ar, c.gender))
                break
    return issues


def reminder(issues: list[tuple[str, str, str]]) -> str:
    lines = []
    for _, ar, gender in issues:
        if gender == "male":
            lines.append(f"- {ar} ذكر: ✗ نظرت {ar} / كانت {ar} ✓ نظر {ar} / كان {ar}")
        else:
            lines.append(f"- {ar} أنثى: ✗ نظر {ar} / كان {ar} ✓ نظرت {ar} / كانت {ar}")
    return "تنبيه مهم: طابِق الأفعال والصفات مع جنس الشخصية:\n" + "\n".join(lines)
