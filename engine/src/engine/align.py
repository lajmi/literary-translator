"""Align the user's own Arabic translation of a chapter with its English paragraphs.

The user gives an English chapter and their translation as two whole texts. The
English goes through the segmenter like any chapter and is machine-translated; the
Arabic is split into paragraphs (``split_reference``) and lined up with the English
segments by dynamic programming (``align``), so each segment gets 0..3 consecutive
Arabic paragraphs. Once the user approves the alignment, their text becomes each
segment's approved final text, and the machine draft → their text pairs feed the
learning code like ordinary edits.

Two signals score a step:
- length: Arabic length against English length × the chapter's overall ratio;
- similarity, once machine drafts exist: character-trigram Dice coefficient between
  the draft and the user's paragraphs on folded Arabic (``search.fold_ar``). Two
  translations of the same paragraph share names, numbers and many words, which is
  far more reliable than length alone.

Each step's cost is multiplied by the number of Arabic paragraphs it takes, so
grouping paragraphs is never cheaper than matching them one to one; uneven steps
(1→2, 1→3, 2→1, an English paragraph left without Arabic) carry a fixed penalty.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

from engine.search import fold_ar
from engine.translator.segmenter import is_translatable, split_paragraphs

_BLANK = re.compile(r"\n[ \t]*\n")
_WORD = re.compile(r"\w+")

# (English paragraphs, Arabic paragraphs) taken by one step, and its fixed penalty.
MOVES: dict[tuple[int, int], float] = {
    (1, 1): 0.0,
    (1, 2): 0.35,
    (1, 3): 0.7,
    (2, 1): 0.5,
    (1, 0): 1.2,  # an English paragraph the translation left out
}
W_LENGTH = 1.0
W_SIMILARITY = 2.5
SMOOTH = 20  # characters added to both lengths so short lines don't dominate
DOUBT_SIMILARITY = 0.3  # below this (with a draft), the row is flagged for review
DOUBT_RATIO = 2.2  # length this many times off the chapter's ratio, either way


def split_reference(text: str) -> list[str]:
    """The user's translation as paragraphs: blank-line separated if it has blank
    lines (hard line breaks unwrapped), else one paragraph per line."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if _BLANK.search(text):
        return split_paragraphs(text)
    return [line.strip() for line in text.split("\n") if line.strip()]


def grams(text: str | None) -> frozenset[str]:
    """Character trigrams of each folded word (padded with spaces)."""
    out: set[str] = set()
    for word in _WORD.findall(fold_ar(text or "").lower()):
        padded = f" {word} "
        out.update(padded[i : i + 3] for i in range(len(padded) - 2))
    return frozenset(out)


def dice(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return 2 * len(a & b) / (len(a) + len(b))


@dataclass(frozen=True)
class Row:
    """One English segment and the Arabic paragraphs aligned with it."""

    segment: int  # index into the English segments
    refs: tuple[int, ...]  # indices into the Arabic paragraphs (consecutive)
    similarity: float | None  # draft vs. the user's text, None without a draft
    ratio: float | None  # (Arabic length / English length) / the chapter's ratio
    doubt: bool  # worth a look: weak similarity, odd length, or no Arabic at all


def align(sources: Sequence[str], drafts: Sequence[str | None], refs: Sequence[str]) -> list[Row]:
    """One ``Row`` per English segment, in order; every Arabic paragraph is used once.

    ``drafts[i]`` is the machine translation of ``sources[i]`` (None if not yet
    translated). Without any draft, only lengths guide the alignment.
    """
    n, m = len(sources), len(refs)
    if n == 0:
        return []
    src_len = [len(s) for s in sources]
    ref_len = [len(r) for r in refs]
    ratio = (sum(ref_len) + 1) / (sum(src_len) + 1)
    draft_grams = [grams(d) if d else None for d in drafts]
    ref_grams = [grams(r) for r in refs]
    use_similarity = any(g for g in draft_grams)
    bare_src = [not is_translatable(s) for s in sources]
    bare_ref = [not is_translatable(r) for r in refs]
    band = max(15, m // 4, abs(n - m) + 5)  # stay near the diagonal

    def measure(i0: int, i1: int, j0: int, j1: int) -> tuple[float | None, float]:
        lr = sum(ref_len[j0:j1])
        ls = sum(src_len[i0:i1])
        rel = (lr + SMOOTH) / (ratio * ls + SMOOTH)
        sim = None
        src_bare = all(bare_src[i0:i1])
        if src_bare or any(bare_ref[j0:j1]):  # scene breaks ("* * *") match each other only
            sim = 1.0 if src_bare and all(bare_ref[j0:j1]) else 0.0
        elif use_similarity:
            parts = [g for g in draft_grams[i0:i1] if g]
            if parts:
                sim = dice(frozenset().union(*parts), frozenset().union(*ref_grams[j0:j1]))
        return sim, rel

    def closeness(i: int, j0: int, j1: int) -> float:
        sim, rel = measure(i, i + 1, j0, j1)
        return (sim or 0.0) * W_SIMILARITY - W_LENGTH * abs(math.log(rel))

    def cost(i0: int, i1: int, j0: int, j1: int, penalty: float) -> float:
        if j1 == j0:
            return penalty
        sim, rel = measure(i0, i1, j0, j1)
        step = W_LENGTH * abs(math.log(rel))
        if sim is not None:
            step += W_SIMILARITY * (1 - sim)
        elif use_similarity:
            step += W_SIMILARITY * 0.5  # untranslated paragraph among translated ones
        return (j1 - j0) * step + penalty

    inf = float("inf")
    best = [[inf] * (m + 1) for _ in range(n + 1)]
    back: list[list[tuple[int, int] | None]] = [[None] * (m + 1) for _ in range(n + 1)]
    best[0][0] = 0.0
    for i in range(n + 1):
        centre = i * m / n
        for j in range(m + 1):
            here = best[i][j]
            if here == inf or abs(j - centre) > band:
                continue
            for (di, dj), penalty in MOVES.items():
                i1, j1 = i + di, j + dj
                if i1 > n or j1 > m:
                    continue
                total = here + cost(i, i1, j, j1, penalty)
                if total < best[i1][j1]:
                    best[i1][j1] = total
                    back[i1][j1] = (di, dj)

    if best[n][m] == inf:  # outside the band (very uneven texts): lengths only
        return _proportional(n, m)
    steps: list[tuple[int, int, int, int]] = []
    i, j = n, m
    while i or j:
        move = back[i][j]
        assert move is not None
        di, dj = move
        steps.append((i - di, i, j - dj, j))
        i, j = i - di, j - dj
    rows: list[Row] = []
    for i0, i1, j0, j1 in reversed(steps):
        owner = i0
        if i1 - i0 > 1 and j1 > j0:  # 2→1: the paragraph goes to the closer one
            owner = max(range(i0, i1), key=lambda i: closeness(i, j0, j1))
        sim, rel = measure(owner, owner + 1, j0, j1) if j1 > j0 else (None, None)
        for seg in range(i0, i1):
            mine = tuple(range(j0, j1)) if seg == owner else ()
            rows.append(Row(seg, mine, sim if mine else None, rel if mine else None,
                            _doubt(mine, sim, rel, i1 - i0)))  # fmt: skip
    return rows


def _doubt(refs: tuple[int, ...], sim: float | None, rel: float | None, width: int) -> bool:
    if not refs or width > 1:
        return True
    if sim is not None and sim < DOUBT_SIMILARITY:
        return True
    return rel is not None and not (1 / DOUBT_RATIO <= rel <= DOUBT_RATIO)


def _proportional(n: int, m: int) -> list[Row]:
    rows = []
    for i in range(n):
        j0, j1 = round(i * m / n), round((i + 1) * m / n)
        rows.append(Row(i, tuple(range(j0, j1)), None, None, True))
    return rows


def joined(refs: Sequence[str], row: Row) -> str:
    """The Arabic of a row as one paragraph (several paragraphs joined by a space)."""
    return " ".join(refs[j] for j in row.refs)
