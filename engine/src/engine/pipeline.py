"""Translate segments batch by batch, reporting progress as a stream of events.

``translate_segments`` is the DB-free core (also used by ``engine compare``);
``translate_chapter`` wraps it and persists every segment the moment its
translation is parsed, so an interruption never loses finished work.

Failure policy:
- A batch whose reply can't be split back into paragraphs is redone one
  paragraph at a time.
- A paragraph that still fails is reported as a "failed" event (stored as
  status 'failed' with the error) and the run continues.
- Only "Ollama is down" / "model missing" abort the run, since every later
  request would fail the same way.
"""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal

from engine import db
from engine.translator.ollama_client import (
    ChatResult,
    ModelNotFoundError,
    OllamaClient,
    OllamaError,
    OllamaNotRunningError,
    clean_reply,
)
from engine.translator.postprocess import postprocess
from engine.translator.prompts import (
    GlossaryEntry,
    MarkerMismatchError,
    build_messages,
    parse_translation,
)
from engine.translator.segmenter import (
    DEFAULT_MAX_PARAGRAPHS,
    DEFAULT_TOKEN_BUDGET,
    Segment,
    group_segments,
    is_translatable,
)

EventType = Literal["start", "token", "segment", "failed", "group", "done"]

# Errors that only affect the current request; anything else propagates.
_RECOVERABLE = (MarkerMismatchError, OllamaError)
_FATAL = (OllamaNotRunningError, ModelNotFoundError)


@dataclass
class Progress:
    """One progress event.

    start    total = segments in this run
    token    text = streamed model output
    segment  position + text = final translation (skipped=True: copied as-is)
    failed   position + error
    group    a batch finished; eval stats for that batch
    done     cumulative counts and eval stats
    """

    event: EventType
    done: int = 0  # segments finished so far (translated or copied)
    failed: int = 0  # segments failed so far
    total: int = 0
    position: int | None = None
    text: str = ""
    error: str = ""
    skipped: bool = False
    fallback: bool = False  # batch was redone paragraph by paragraph
    requests: int = 0  # model requests (for "group"/"done")
    eval_tokens: int = 0
    seconds: float = 0.0
    tokens_per_second: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _tps(tokens: int, ns: int) -> float:
    return tokens / (ns / 1e9) if ns else 0.0


async def _stream(
    client: OllamaClient, messages: list[dict[str, str]]
) -> AsyncIterator[str | ChatResult]:
    """Yield token strings, then a final ChatResult."""
    parts: list[str] = []
    result = ChatResult(text="")
    async for chunk in client.stream_chat(messages):
        if chunk.content:
            parts.append(chunk.content)
            yield chunk.content
        if chunk.done:
            result.eval_count = chunk.eval_count
            result.eval_duration_ns = chunk.eval_duration_ns
            result.prompt_eval_count = chunk.prompt_eval_count
    result.text = clean_reply("".join(parts))
    yield result


def plan_batches(
    segments: Sequence[Segment],
    *,
    token_budget: int = DEFAULT_TOKEN_BUDGET,
    batch_size: int = DEFAULT_MAX_PARAGRAPHS,
) -> list[list[Segment]]:
    """The model requests a run will make: translatable segments, batched."""
    translatable = [s for s in segments if is_translatable(s.text)]
    return group_segments(translatable, token_budget=token_budget, max_paragraphs=batch_size)


async def translate_segments(
    client: OllamaClient,
    segments: Sequence[Segment],
    *,
    glossary: Sequence[GlossaryEntry] = (),
    style_rules: Sequence[str] = (),
    token_budget: int = DEFAULT_TOKEN_BUDGET,
    batch_size: int = DEFAULT_MAX_PARAGRAPHS,
) -> AsyncIterator[Progress]:
    """Translate ``segments`` (no DB access). ``batch_size`` caps paragraphs per request."""
    total = len(segments)
    done = failed = 0
    all_tokens = all_ns = all_requests = 0

    def messages(paragraphs: list[str]) -> list[dict[str, str]]:
        return build_messages(paragraphs, glossary, style_rules)

    yield Progress("start", total=total)

    to_translate: list[Segment] = []
    for seg in segments:
        if is_translatable(seg.text):
            to_translate.append(seg)
        else:  # scene break / punctuation only: never sent to the model
            done += 1
            yield Progress(
                "segment", done, failed, total, position=seg.index, text=seg.text, skipped=True
            )

    for group in plan_batches(to_translate, token_budget=token_budget, batch_size=batch_size):
        results: list[ChatResult] = []
        texts: list[str] | None = None
        try:
            async for item in _stream(client, messages([s.text for s in group])):
                if isinstance(item, str):
                    yield Progress("token", done, failed, total, text=item)
                else:
                    results.append(item)
            parsed = parse_translation(results[-1].text, len(group))
            texts = [postprocess(t, s.text, s.kind) for t, s in zip(parsed, group, strict=True)]
        except _FATAL:
            raise
        except _RECOVERABLE:
            texts = None

        if texts is not None:
            for seg, text in zip(group, texts, strict=True):
                done += 1
                yield Progress("segment", done, failed, total, position=seg.index, text=text)
        else:
            # Redo the batch one paragraph at a time; isolate any failures.
            for seg in group:
                yield Progress("token", done, failed, total, text="\n")
                reply = ""
                try:
                    async for item in _stream(client, messages([seg.text])):
                        if isinstance(item, str):
                            yield Progress("token", done, failed, total, text=item)
                        else:
                            results.append(item)
                            reply = item.text
                    text = postprocess(parse_translation(reply, 1)[0], seg.text, seg.kind)
                except _FATAL:
                    raise
                except _RECOVERABLE as exc:
                    failed += 1
                    yield Progress(
                        "failed", done, failed, total, position=seg.index, error=str(exc)
                    )
                    continue
                done += 1
                yield Progress("segment", done, failed, total, position=seg.index, text=text)

        tokens = sum(r.eval_count for r in results)
        ns = sum(r.eval_duration_ns for r in results)
        all_tokens += tokens
        all_ns += ns
        all_requests += len(results)
        yield Progress(
            "group",
            done,
            failed,
            total,
            fallback=texts is None,
            requests=len(results),
            eval_tokens=tokens,
            seconds=ns / 1e9,
            tokens_per_second=_tps(tokens, ns),
        )

    yield Progress(
        "done",
        done,
        failed,
        total,
        requests=all_requests,
        eval_tokens=all_tokens,
        seconds=all_ns / 1e9,
        tokens_per_second=_tps(all_tokens, all_ns),
    )


async def translate_chapter(
    conn: sqlite3.Connection,
    client: OllamaClient,
    chapter_id: int,
    *,
    retranslate: bool = False,
    glossary: Sequence[GlossaryEntry] = (),
    style_rules: Sequence[str] = (),
    token_budget: int = DEFAULT_TOKEN_BUDGET,
    batch_size: int = DEFAULT_MAX_PARAGRAPHS,
) -> AsyncIterator[Progress]:
    """Translate a stored chapter's pending and failed segments (all of them if
    ``retranslate``), saving each one as soon as it is ready."""
    if db.get_chapter(conn, chapter_id) is None:
        raise KeyError(f"chapter {chapter_id} not found")
    rows = db.list_segments(conn, chapter_id, status=None if retranslate else ("pending", "failed"))
    ids = {r.position: r.id for r in rows}
    segments = [Segment(r.position, r.source_text, r.kind) for r in rows]  # type: ignore[arg-type]
    async for ev in translate_segments(
        client,
        segments,
        glossary=glossary,
        style_rules=style_rules,
        token_budget=token_budget,
        batch_size=batch_size,
    ):
        if ev.event == "segment":
            db.save_machine_text(conn, ids[ev.position], ev.text)
        elif ev.event == "failed":
            db.mark_failed(conn, ids[ev.position], ev.error)
        yield ev
