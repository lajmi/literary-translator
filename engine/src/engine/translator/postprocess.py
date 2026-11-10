"""Deterministic clean-up applied to every machine translation.

All functions are pure. ``postprocess`` runs them in a fixed order and is what
the pipeline calls for each translated segment.
"""

from __future__ import annotations

import html
import re

# Characters after which a straight quote " opens a quotation.
_OPENS_AFTER = set(" \t\n([{«—–-/")
# Characters before which a straight quote " closes a quotation.
_CLOSES_BEFORE = set(".,،؛;:!?؟)]}»…—–-")
_SPACE_AFTER_OPEN = re.compile(r"«[ \t]+")
_SPACE_BEFORE_CLOSE = re.compile(r"[ \t]+»")
_EMPTY_PAIR = re.compile(r"[ \t]*«\s*»")
_DANGLING_OPEN = re.compile(r"[ \t]*«\s*$")
# Quote-like wrappers a model may put around bracketed text instead of [ ].
_WRAPPERS = ("«»", '""', "“”")


def unescape_entities(text: str) -> str:
    """Decode HTML entities some models emit (``&#x27;`` → ``'``, ``&quot;`` → ``"``)."""
    return html.unescape(text)


def normalize_quotes(text: str) -> str:
    """Turn English-style double quotes into Arabic guillemets « ».

    - Curly “…” (and low „) map directly to « and ».
    - A straight " is decided by its neighbours: after whitespace/bracket/dash
      and before a non-space it opens; after a non-space and before
      whitespace/punctuation/end it closes. When both or neither apply
      (e.g. ``" نعم "``), it alternates with the previous straight quote. This
      also handles a quotation that continues into the next paragraph.
    - Spaces just inside the guillemets are removed: « نعم » → «نعم».
    Single quotes are left alone (they are also apostrophes).
    """
    out: list[str] = []
    inside = False  # a straight quote is currently open
    for i, ch in enumerate(text):
        if ch in "“„":
            out.append("«")
        elif ch == "”":
            out.append("»")
        elif ch == '"':
            prev = out[-1] if out else " "  # already-converted char, e.g. « for ""
            nxt = text[i + 1] if i + 1 < len(text) else " "
            opens = prev in _OPENS_AFTER and not nxt.isspace()
            closes = not prev.isspace() and (nxt.isspace() or nxt in _CLOSES_BEFORE)
            if opens == closes:  # ambiguous
                opens = not inside
            inside = opens
            out.append("«" if opens else "»")
        else:
            out.append(ch)
    result = "".join(out)
    result = _SPACE_AFTER_OPEN.sub("«", result)
    return _SPACE_BEFORE_CLOSE.sub("»", result)


def remove_empty_quotes(text: str) -> str:
    """Drop empty «» pairs and a trailing « with nothing after it — models sometimes
    append one after a colon that introduces the next paragraph's speech."""
    text = _EMPTY_PAIR.sub("", text)
    return _DANGLING_OPEN.sub("", text)


def is_bracketed(text: str) -> bool:
    """Source like "[Aspirant! Welcome to the Nightmare Spell...]" (system text)."""
    text = text.strip()
    return len(text) >= 2 and text[0] == "[" and text[-1] == "]"


def keep_brackets(text: str) -> str:
    """Make a translation of bracketed source text bracketed too, replacing a
    quote-like wrapper (« », " ", “ ”) the model may have used instead."""
    text = text.strip()
    if is_bracketed(text):
        return text
    for opening, closing in _WRAPPERS:
        if len(text) >= 2 and text[0] == opening and text[-1] == closing:
            text = text[1:-1].strip()
            break
    return f"[{text}]"


def ensure_dialogue_quotes(text: str) -> str:
    """Wrap a dialogue translation in « » if the model left out all guillemets."""
    if "«" in text or "»" in text:
        return text
    return f"«{text.strip()}»"


def postprocess(text: str, source: str = "", kind: str = "") -> str:
    """All clean-up steps for one translated segment, given its source and kind."""
    text = unescape_entities(text)
    text = normalize_quotes(text)
    text = remove_empty_quotes(text)
    if is_bracketed(source):
        return keep_brackets(text)
    if kind == "dialogue":
        text = ensure_dialogue_quotes(text)
    return text.strip()
