"""Split chapter text into ordered paragraph segments and batch them for the LLM."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Literal

SegmentKind = Literal["dialogue", "narration", "heading"]

_BLANK_LINE_RE = re.compile(r"\n[ \t]*\n+")
_DOUBLE_QUOTED_RE = re.compile(r"[\"“]([^\"”]+)[\"”]")
# ’ is included: sources often (mis)use it to open thoughts, e.g. ’What?’
_OPENING_QUOTES = ('"', "“", "‘", "’", "«", "„", "'")

_NUMBER_WORDS = (
    "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
    "fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|"
    "seventy|eighty|ninety|hundred"
)
_NUMBER = rf"(?:\d+|[ivxlcdm]+|(?:{_NUMBER_WORDS})(?:[-\s](?:{_NUMBER_WORDS}))*)"
# "Chapter 1: Nightmare Begins", "CHAPTER IV.", "Chapter Twenty-One", "Part Two - Home",
# "Prologue", "Epilogue: After". The keyword must be followed by end of line, a
# separator, or (for numbered headings) a number.
_HEADING_RE = re.compile(
    rf"^(?:(?:chapter|book|part|volume)\s+{_NUMBER}"
    r"|prologue|epilogue|interlude|preface|foreword|afterword)"
    r"(?:\s*[:.\-–—]\s*.*|\s+[^.!?]*)?$",
    re.IGNORECASE,
)
MAX_HEADING_LENGTH = 80

# Roughly 4 characters per token for English prose. Good enough for budgeting
# without pulling in a tokenizer.
CHARS_PER_TOKEN = 4
DEFAULT_TOKEN_BUDGET = 1200
DEFAULT_MAX_PARAGRAPHS = 12


@dataclass(frozen=True)
class Segment:
    """One source paragraph. ``index`` is its 0-based position in the chapter."""

    index: int
    text: str
    kind: SegmentKind


def estimate_tokens(text: str) -> int:
    return max(1, math.ceil(len(text) / CHARS_PER_TOKEN))


def is_translatable(text: str) -> bool:
    """False for segments with no letters at all: scene breaks ("***", "* * *",
    "---"), bare punctuation or numbers. Those are copied through unchanged."""
    return any(ch.isalpha() for ch in text)


def classify(text: str) -> SegmentKind:
    """Heuristic: dialogue if the paragraph opens with a quote mark, or if
    double-quoted speech makes up at least 40% of its characters."""
    if text.lstrip().startswith(_OPENING_QUOTES):
        return "dialogue"
    quoted = sum(len(m.group(1)) for m in _DOUBLE_QUOTED_RE.finditer(text))
    return "dialogue" if quoted / max(1, len(text)) >= 0.4 else "narration"


def split_paragraphs(text: str) -> list[str]:
    """Split on blank lines; unwrap hard line breaks inside a paragraph."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    paragraphs = []
    for block in _BLANK_LINE_RE.split(text):
        joined = " ".join(line.strip() for line in block.split("\n") if line.strip())
        if joined:
            paragraphs.append(joined)
    return paragraphs


def is_heading(line: str) -> bool:
    """True for a short chapter-heading line such as "Chapter 1: Nightmare Begins"."""
    line = line.strip()
    return 0 < len(line) <= MAX_HEADING_LENGTH and bool(_HEADING_RE.match(line))


def split_heading(text: str) -> tuple[str | None, str]:
    """Split off the chapter's first line if it looks like a heading.

    Returns ``(heading, rest)``; ``heading`` is None when there is none. The
    heading may be followed directly by text (no blank line in between).
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\n \t\ufeff")
    first, _, rest = text.partition("\n")
    if is_heading(first):
        return first.strip(), rest
    return None, text


def segment_chapter(text: str) -> list[Segment]:
    """Ordered segments; a leading heading line becomes its own "heading" segment."""
    heading, body = split_heading(text)
    segments = [Segment(0, heading, "heading")] if heading else []
    for p in split_paragraphs(body):
        segments.append(Segment(len(segments), p, classify(p)))
    return segments


def segments_from_sections(sections: list[str]) -> list[Segment]:
    """Segments for a chapter typed in the app.

    Exactly one section holding blank-line-separated paragraphs (a pasted chapter)
    goes through the segmenter like an imported file. Otherwise each non-empty
    section is one segment (hard line breaks inside it are unwrapped); dialogue
    and narration are still classified.
    """
    filled = [s for s in sections if s.strip()]
    if len(filled) == 1 and _BLANK_LINE_RE.search(filled[0].strip()):
        return segment_chapter(filled[0])
    out: list[Segment] = []
    for section in filled:
        text = " ".join(line.strip() for line in section.splitlines() if line.strip())
        out.append(Segment(len(out), text, classify(text)))
    return out


def group_segments(
    segments: list[Segment],
    token_budget: int = DEFAULT_TOKEN_BUDGET,
    max_paragraphs: int = DEFAULT_MAX_PARAGRAPHS,
    contiguous: bool = False,
) -> list[list[Segment]]:
    """Batch consecutive segments so each batch's estimated source tokens stay
    within ``token_budget``. A single over-long paragraph gets its own batch."""
    groups: list[list[Segment]] = []
    current: list[Segment] = []
    used = 0
    for seg in segments:
        cost = estimate_tokens(seg.text)
        gap = contiguous and current and seg.index != current[-1].index + 1
        if current and (gap or used + cost > token_budget or len(current) >= max_paragraphs):
            groups.append(current)
            current, used = [], 0
        current.append(seg)
        used += cost
    if current:
        groups.append(current)
    return groups
