"""Short Arabic chapter summaries, injected as context for the next chapter.

The summary is built from the Arabic text (final_text, else machine_text). A
chapter too long for the model's context is summarised in chunks whose
summaries are then merged. The word limit is enforced afterwards too (small
models overshoot), cutting at the last full sentence.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Sequence

from engine import db
from engine.memory import store
from engine.memory.context import estimate_tokens
from engine.memory.store import Summary
from engine.translator.ollama_client import OllamaClient

MAX_WORDS = 120
PROMPT_RESERVE = 1200  # tokens kept free for instructions and the reply

SUMMARY_PROMPT = """\
لخّص النص التالي من رواية في فقرة واحدة بالعربية الفصحى لا تتجاوز {words} كلمة.
اذكر الأحداث الرئيسية والشخصيات بأسمائها كما وردت في النص، ولا تضف شيئًا من عندك.
أعد الملخّص فقط.

النص:
{text}"""

MERGE_PROMPT = """\
هذه ملخّصات لأجزاء متتالية من فصل واحد في رواية. ادمجها في ملخّص واحد متّصل بالعربية
الفصحى لا يتجاوز {words} كلمة، مع الحفاظ على أسماء الشخصيات كما وردت. أعد الملخّص فقط.

{text}"""

_SENTENCE_END = re.compile(r"[.!?؟…]")


class SummaryError(ValueError):
    pass


def limit_words(text: str, max_words: int = MAX_WORDS) -> str:
    """Trim to ``max_words`` words, ending at the last complete sentence if possible."""
    words = text.split()
    if len(words) <= max_words:
        return " ".join(words)
    cut = " ".join(words[:max_words])
    ends = list(_SENTENCE_END.finditer(cut))
    if ends and ends[-1].end() > len(cut) // 2:
        return cut[: ends[-1].end()]
    return cut + "…"


def chapter_arabic(conn: sqlite3.Connection, chapter_id: int) -> list[str]:
    """Arabic paragraphs of a chapter: final text where edited, else the machine draft."""
    return [
        s.final_text or s.machine_text
        for s in db.list_segments(conn, chapter_id)
        if (s.final_text or s.machine_text)
    ]


def chunk(paragraphs: Sequence[str], max_tokens: int) -> list[str]:
    """Group consecutive paragraphs into chunks of at most ``max_tokens`` (estimated)."""
    chunks: list[list[str]] = [[]]
    used = 0
    for p in paragraphs:
        cost = estimate_tokens(p)
        if chunks[-1] and used + cost > max_tokens:
            chunks.append([])
            used = 0
        chunks[-1].append(p)
        used += cost
    return ["\n\n".join(c) for c in chunks if c]


async def _ask(client: OllamaClient, prompt: str) -> str:
    result = await client.chat([{"role": "user", "content": prompt}])
    if not result.text.strip():
        raise SummaryError("the model returned an empty summary")
    return result.text.strip()


async def summarize_paragraphs(
    client: OllamaClient, paragraphs: Sequence[str], max_words: int = MAX_WORDS
) -> str:
    """Summary of the paragraphs, chunked to fit the client's context window."""
    if not paragraphs:
        raise SummaryError("chapter has no Arabic text yet; translate it first")
    max_tokens = max(500, client.num_ctx - PROMPT_RESERVE)
    parts = chunk(paragraphs, max_tokens)
    if len(parts) == 1:
        return limit_words(
            await _ask(client, SUMMARY_PROMPT.format(words=max_words, text=parts[0])), max_words
        )
    partials = [
        limit_words(await _ask(client, SUMMARY_PROMPT.format(words=max_words, text=p)), max_words)
        for p in parts
    ]
    merged = "\n\n".join(f"الجزء {i}: {s}" for i, s in enumerate(partials, start=1))
    return limit_words(
        await _ask(client, MERGE_PROMPT.format(words=max_words, text=merged)), max_words
    )


async def summarize_chapter(
    conn: sqlite3.Connection, client: OllamaClient, chapter_id: int
) -> Summary:
    """Summarise a chapter and store it (replacing any previous summary)."""
    if db.get_chapter(conn, chapter_id) is None:
        raise KeyError(f"chapter {chapter_id} not found")
    text = await summarize_paragraphs(client, chapter_arabic(conn, chapter_id))
    summary = Summary(chapter_id, text, client.model)
    store.save_summary(conn, summary)
    return store.get_summary(conn, chapter_id) or summary
