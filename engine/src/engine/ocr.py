"""Image → text with a local vision model (e.g. gemma3), for screenshot chapters.

Tall images (height > MAX_RATIO × width, e.g. full-page screenshots) are cut
into overlapping horizontal tiles about TILE_RATIO × width high, each
transcribed separately, then merged with the lines duplicated in the overlaps
removed.

Why tiles are wider than tall: gemma3's vision encoder squeezes every image into
896×896, ignoring the aspect ratio. Measured on an 18 px web-novel screenshot
(gemma3:4b, mean character similarity per line): tile ratio 2.0 → 0.77 and the
model looped (300 lines for 72); 1.0 → 0.969; 0.8 → 0.991; 0.6 → 1.000.

Images are only ever sent to the local Ollama endpoint.
"""

from __future__ import annotations

import base64
import math
import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import pairwise
from pathlib import Path

from engine.config import Settings
from engine.fileio.png import png_info, split_png
from engine.translator.ollama_client import ChatResult, OllamaClient

MAX_RATIO = 2.0  # tile when height > MAX_RATIO * width
TILE_RATIO = 0.75  # target tile height as a fraction of the width
OVERLAP = 0.10  # fraction of a tile shared with the next one
MAX_TILE_TOKENS = 4096  # stops a looping model; a full tile is ~600 tokens
LINE_SIMILARITY = 0.8  # difflib ratio for two lines to count as "the same line"
MIN_MATCHED_LINES = 0.7  # share of overlap lines that must match
MIN_MATCH_CHARS = 12  # an overlap match must cover at least this much text
MAX_OVERLAP_LINES = 40

VISION_PROMPT = """\
Transcribe all the text in this image exactly as written, in its original language.
Rules:
- Keep the original line breaks: one output line per line of text in the image.
- Put an empty line between paragraphs.
- Keep punctuation and quotation marks exactly as they appear.
- Output plain text only: no Markdown, no commentary, no description of the image.
- Do not translate, summarise, correct or complete anything.
- If a line is cut off at the top or bottom edge, transcribe the visible part.
- If there is no text, output nothing."""


@dataclass(frozen=True)
class Tile:
    index: int
    count: int
    top: int
    bottom: int
    result: ChatResult


def plan_tiles(
    width: int,
    height: int,
    max_ratio: float = MAX_RATIO,
    tile_ratio: float = TILE_RATIO,
    overlap: float = OVERLAP,
) -> list[tuple[int, int]]:
    """Row ranges (top, bottom) covering the image.

    A single range if the image is at most ``max_ratio`` × width tall. Otherwise
    the fewest tiles of at most ``tile_ratio`` × width rows, spaced evenly so
    that neighbours share ``overlap`` × (max tile height) rows.
    """
    if not 0 <= overlap < 0.5:
        raise ValueError("overlap must be in [0, 0.5)")
    if height <= width * max_ratio:
        return [(0, height)]
    max_h = max(1, int(width * tile_ratio))
    shared = round(max_h * overlap)
    count = math.ceil((height - shared) / (max_h - shared))
    tile_h = math.ceil((height + (count - 1) * shared) / count)
    step = tile_h - shared
    return [(i * step, min(i * step + tile_h, height)) for i in range(count)]


_FENCE_RE = re.compile(r"^\s*```\w*\s*$")
_BOLD_RE = re.compile(r"^(\s*)(\*\*|__)(.+?)\2(\s*)$")


def clean_transcription(text: str) -> str:
    """Strip Markdown the model may add anyway: code fences and whole-line bold."""
    lines = [ln for ln in text.splitlines() if not _FENCE_RE.match(ln)]
    lines = [_BOLD_RE.sub(r"\1\3\4", ln).rstrip() for ln in lines]
    return "\n".join(lines).strip("\n")


def _norm(line: str) -> str:
    line = unicodedata.normalize("NFKC", line).casefold()
    line = line.translate(str.maketrans("“”„‘’«»", '"""\'\'""'))
    return " ".join(line.split())


def _similarity(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def _overlap(
    a: list[str], b: list[str], max_k: int, expected_k: float | None = None
) -> tuple[int, int, int]:
    """Find how the end of ``a`` overlaps the start of ``b`` (non-blank lines).

    Returns (trim_a, trim_b, k): drop ``trim_a`` partial line(s) from the end of
    ``a`` and ``trim_b`` from the start of ``b`` (lines cut by the tile edge),
    after which the last ``k`` lines of ``a`` correspond to the first ``k`` of
    ``b`` (k <= max_k). At least MIN_MATCHED_LINES of those pairs must match, so
    a single misread line doesn't break the alignment. k == 0: no overlap found.

    Candidates are ranked by mean line similarity (the true alignment pairs
    copies of the *same* lines, so it is closest to identical), then by
    closeness to ``expected_k`` (or larger k if unknown), then fewer trims.
    """
    best_score: tuple[float, float, int] | None = None
    best = (0, 0, 0)
    for trim_a in (0, 1):
        for trim_b in (0, 1):
            aa = a[: len(a) - trim_a]
            bb = b[trim_b:]
            for k in range(1, min(len(aa), len(bb), max_k) + 1):
                sims = [_similarity(x, y) for x, y in zip(aa[-k:], bb[:k], strict=True)]
                matched = [
                    x for x, sim in zip(aa[-k:], sims, strict=True) if sim >= LINE_SIMILARITY
                ]
                if len(matched) < max(1, math.ceil(MIN_MATCHED_LINES * k)):
                    continue
                if sum(len(_norm(x)) for x in matched) < MIN_MATCH_CHARS:
                    continue
                fit = -abs(k - expected_k) if expected_k is not None else k
                score = (round(sum(sims) / k, 3), fit, -(trim_a + trim_b))
                if best_score is None or score > best_score:
                    best_score, best = score, (trim_a, trim_b, k)
    return best


def merge_tile_texts(texts: Sequence[str], shared_fraction: float | None = None) -> str:
    """Join tile transcriptions top to bottom, removing lines repeated in the
    overlap between neighbouring tiles.

    Alignment uses non-blank lines only: models are inconsistent about blank
    lines between tiles. ``shared_fraction`` (overlap rows / tile height) bounds
    how many lines an overlap can span, which rules out long false alignments;
    without it, up to MAX_OVERLAP_LINES are considered.

    Each overlapping line is taken from the tile where it lies farther from the
    cut edge: the upper half of the overlap from the upper tile (with that tile's
    blank lines), the rest from the lower tile.
    """
    merged: list[str] = []
    for text in texts:
        lines = text.strip("\n").splitlines()
        if not any(line.strip() for line in lines):
            continue
        if not merged:
            merged = lines
            continue
        a_idx = [i for i, line in enumerate(merged) if line.strip()]
        b_idx = [i for i, line in enumerate(lines) if line.strip()]
        if shared_fraction is None:
            max_k, expected_k = MAX_OVERLAP_LINES, None
        else:
            expected_k = len(b_idx) * shared_fraction
            max_k = math.ceil(expected_k * 2) + 2
        trim_a, trim_b, k = _overlap(
            [merged[i] for i in a_idx], [lines[i] for i in b_idx], max_k, expected_k
        )
        if k == 0:
            merged += lines
            continue
        first = len(a_idx) - trim_a - k  # first overlapping line in ``merged``
        from_a = math.ceil(k / 2)
        keep_until = a_idx[first + from_a - 1] + 1
        resume_at = b_idx[trim_b + from_a - 1] + 1
        merged = merged[:keep_until] + lines[resume_at:]
    return "\n".join(merged).strip("\n")


def vision_client(settings: Settings, **kwargs) -> OllamaClient:
    """Client for OCR: the vision model, deterministic output."""
    return OllamaClient(
        base_url=settings.ollama_url,
        model=settings.vision_model,
        num_ctx=settings.num_ctx,
        temperature=0.0,
        num_predict=MAX_TILE_TOKENS,
        **kwargs,
    )


async def load_png_chapter(
    path: Path, client: OllamaClient, on_tile: Callable[[Tile], None] | None = None
) -> tuple[str, str]:
    """Like ``fileio.load_chapter`` for a PNG: returns ``(title, text)``."""
    if not path.is_file():
        raise FileNotFoundError(f"No such file: {path}")
    data = path.read_bytes()
    png_info(data)  # reject broken/non-PNG files before contacting Ollama
    await client.check()
    return path.stem, await transcribe_png(client, data, on_tile=on_tile)


async def transcribe_png(
    client: OllamaClient,
    data: bytes,
    *,
    max_ratio: float = MAX_RATIO,
    tile_ratio: float = TILE_RATIO,
    overlap: float = OVERLAP,
    on_tile: Callable[[Tile], None] | None = None,
) -> str:
    """Transcribe a PNG; tall images are tiled, transcribed tile by tile and merged."""
    info = png_info(data)
    ranges = plan_tiles(info.width, info.height, max_ratio, tile_ratio, overlap)
    images = [data] if len(ranges) == 1 else split_png(data, ranges)
    texts = []
    for i, ((top, bottom), image) in enumerate(zip(ranges, images, strict=True)):
        message = {
            "role": "user",
            "content": VISION_PROMPT,
            "images": [base64.b64encode(image).decode("ascii")],
        }
        result = await client.chat([message])
        texts.append(clean_transcription(result.text))
        if on_tile:
            on_tile(Tile(i, len(ranges), top, bottom, result))
    shared = max(((b1 - t2) / (b2 - t2) for (_, b1), (t2, b2) in pairwise(ranges)), default=None)
    return merge_tile_texts(texts, shared)
