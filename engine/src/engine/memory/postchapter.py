"""Memory upkeep once a chapter is fully translated (no pending/failed segments)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from engine import db
from engine.memory.extract import ExtractResult, extract_chapter
from engine.memory.store import Summary
from engine.memory.summary import SummaryError, summarize_chapter
from engine.translator.ollama_client import OllamaClient


@dataclass
class AfterChapter:
    ran: bool = False  # False if the chapter still has pending/failed segments
    extract: ExtractResult | None = None
    summary: Summary | None = None
    notes: list[str] = field(default_factory=list)


def chapter_complete(conn: sqlite3.Connection, chapter_id: int) -> bool:
    return not db.list_segments(conn, chapter_id, status=("pending", "failed"))


async def after_chapter(
    conn: sqlite3.Connection,
    client: OllamaClient,
    chapter_id: int,
    *,
    extract: bool = True,
    summarize: bool = True,
) -> AfterChapter:
    """Suggest new names/terms and summarise a completed chapter."""
    result = AfterChapter()
    if not chapter_complete(conn, chapter_id):
        return result
    result.ran = True
    if extract:
        result.extract = await extract_chapter(conn, client, chapter_id)
    if summarize:
        try:
            result.summary = await summarize_chapter(conn, client, chapter_id)
        except SummaryError as exc:
            result.notes.append(f"summary skipped: {exc}")
    return result
