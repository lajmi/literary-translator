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

Novel memory (when a ``Memory`` is given): each request's system prompt gets the
memory block for that batch. After parsing, every segment is checked for the
approved Arabic form of each name/term found in its source; if any is missing,
that segment is retried once with an explicit reminder. The version missing
fewer forms is kept (the original on a tie) and what is still missing is
reported as the segment's glossary warnings.
"""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from engine import db
from engine.memory.consistency import missing_forms, reminder
from engine.memory.context import DEFAULT_BUDGET, Memory, build_context, load_memory
from engine.memory.gender import gender_issues
from engine.memory.gender import reminder as gender_reminder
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
    segment  position + text = final translation (skipped=True: copied as-is),
             warnings = approved names/terms still missing after the retry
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
    warnings: list[str] = field(default_factory=list)  # "segment": approved forms missing
    gender: list[str] = field(default_factory=list)  # "segment": wrong-gender characters
    glossary_warnings: int = 0  # segments flagged so far
    gender_warnings: int = 0  # segments still with a gender problem after the retry
    gender_detected: int = 0  # segments with a gender problem before the retry
    retries: int = 0  # consistency retries so far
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
    memory: Memory | None = None,
    context_budget: int = DEFAULT_BUDGET,
    token_budget: int = DEFAULT_TOKEN_BUDGET,
    batch_size: int = DEFAULT_MAX_PARAGRAPHS,
) -> AsyncIterator[Progress]:
    """Translate ``segments`` (no DB access). ``batch_size`` caps paragraphs per request."""
    total = len(segments)
    done = failed = flagged = retries = gender_flagged = gender_detected = 0
    all_tokens = all_ns = all_requests = 0
    results: list[ChatResult] = []  # model replies of the current batch

    def counts() -> dict[str, int]:
        return {
            "done": done, "failed": failed, "total": total,
            "glossary_warnings": flagged, "gender_warnings": gender_flagged,
            "gender_detected": gender_detected, "retries": retries,
        }  # fmt: skip

    def messages(paragraphs: list[str], extra: str = "") -> list[dict[str, str]]:
        context = build_context(memory, paragraphs, context_budget).text if memory else ""
        return build_messages(paragraphs, context, extra)

    async def translate_one(seg: Segment, extra: str = "") -> AsyncIterator[Progress | str]:
        """Single-paragraph request: yields token events, then the clean text."""
        reply = ""
        async for item in _stream(client, messages([seg.text], extra)):
            if isinstance(item, str):
                yield Progress("token", **counts(), text=item)
            else:
                results.append(item)
                reply = item.text
        yield postprocess(parse_translation(reply, 1)[0], seg.text, seg.kind)

    def problems(seg: Segment, text: str) -> tuple[list, list]:
        if memory is None:
            return [], []
        return (
            missing_forms(memory, seg.text, text),
            gender_issues(memory, seg.text, seg.kind, text),
        )

    async def finish(seg: Segment, text: str) -> AsyncIterator[Progress]:
        """Name/term and gender checks (+ one shared retry), then the "segment" event."""
        nonlocal done, flagged, gender_flagged, gender_detected, retries
        missing, gender = problems(seg, text)
        gender_detected += bool(gender)
        if missing or gender:
            retries += 1
            extra = "\n\n".join(
                r for r in (reminder(missing) if missing else "",
                            gender_reminder(gender) if gender else "") if r
            )  # fmt: skip
            yield Progress("token", **counts(), text="\n")
            try:
                async for item in translate_one(seg, extra):
                    if isinstance(item, str):
                        m2, g2 = problems(seg, item)
                        if len(m2) + len(g2) < len(missing) + len(gender):
                            text, missing, gender = item, m2, g2
                    else:
                        yield item
            except _FATAL:
                raise
            except _RECOVERABLE:
                pass  # keep the first translation
        done += 1
        flagged += bool(missing)
        gender_flagged += bool(gender)
        yield Progress(
            "segment",
            **counts(),
            position=seg.index,
            text=text,
            warnings=[en for en, _ in missing],
            gender=[en for en, _, _ in gender],
        )

    yield Progress("start", total=total)

    for seg in segments:
        if not is_translatable(seg.text):  # scene break / punctuation only: never sent
            done += 1
            yield Progress("segment", **counts(), position=seg.index, text=seg.text, skipped=True)

    for group in plan_batches(segments, token_budget=token_budget, batch_size=batch_size):
        results = []
        texts: list[str] | None = None
        try:
            async for item in _stream(client, messages([s.text for s in group])):
                if isinstance(item, str):
                    yield Progress("token", **counts(), text=item)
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
                async for ev in finish(seg, text):
                    yield ev
        else:
            # Redo the batch one paragraph at a time; isolate any failures.
            for seg in group:
                yield Progress("token", **counts(), text="\n")
                try:
                    async for item in translate_one(seg):
                        if isinstance(item, str):
                            text = item
                        else:
                            yield item
                except _FATAL:
                    raise
                except _RECOVERABLE as exc:
                    failed += 1
                    yield Progress("failed", **counts(), position=seg.index, error=str(exc))
                    continue
                async for ev in finish(seg, text):
                    yield ev

        tokens = sum(r.eval_count for r in results)
        ns = sum(r.eval_duration_ns for r in results)
        all_tokens += tokens
        all_ns += ns
        all_requests += len(results)
        yield Progress(
            "group",
            **counts(),
            fallback=texts is None,
            requests=len(results),
            eval_tokens=tokens,
            seconds=ns / 1e9,
            tokens_per_second=_tps(tokens, ns),
        )

    yield Progress(
        "done",
        **counts(),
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
    use_memory: bool = True,
    context_budget: int = DEFAULT_BUDGET,
    token_budget: int = DEFAULT_TOKEN_BUDGET,
    batch_size: int = DEFAULT_MAX_PARAGRAPHS,
) -> AsyncIterator[Progress]:
    """Translate a stored chapter's pending and failed segments (all of them if
    ``retranslate``), saving each one as soon as it is ready. Uses the project's
    approved memory and the previous chapter's summary unless ``use_memory`` is off."""
    chapter = db.get_chapter(conn, chapter_id)
    if chapter is None:
        raise KeyError(f"chapter {chapter_id} not found")
    memory = None
    if use_memory:
        prev = db.previous_chapter(conn, chapter_id)
        memory = load_memory(conn, chapter.project_id, prev.id if prev else None)
    rows = db.list_segments(conn, chapter_id, status=None if retranslate else ("pending", "failed"))
    ids = {r.position: r.id for r in rows}
    segments = [Segment(r.position, r.source_text, r.kind) for r in rows]  # type: ignore[arg-type]
    async for ev in translate_segments(
        client,
        segments,
        memory=memory,
        context_budget=context_budget,
        token_budget=token_budget,
        batch_size=batch_size,
    ):
        if ev.event == "segment":
            db.save_machine_text(
                conn, ids[ev.position], ev.text, ev.warnings, ev.gender, model=client.model
            )
        elif ev.event == "failed":
            db.mark_failed(conn, ids[ev.position], ev.error)
        yield ev
