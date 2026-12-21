"""Chapter translations that run in the background, independent of any screen.

The app used to translate inside one streaming request, so leaving the editor closed
the request and stopped the translation. Now ``POST /chapters/{id}/translation`` puts
the chapter in a queue and returns at once; the engine translates one chapter at a
time (the model can only do one thing at once anyway), and every segment is saved the
moment it is ready. Screens follow ``GET /translations`` and reload the chapter.

``TranslationQueue`` only orders and tracks jobs; the work itself (pipeline + memory
updates) is the ``run`` coroutine given by ``api.create_app``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from engine.pipeline import Progress

log = logging.getLogger(__name__)

KEEP_FINISHED = 50  # finished jobs listed (so screens can show "done"), most recent


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class TranslationJob:
    chapter_id: int
    project_id: int
    chapter_title: str
    retranslate: bool = False
    # queued → running → done | failed | cancelled
    state: str = "queued"
    total: int = 0
    done: int = 0
    failed: int = 0
    remaining: set[int] = field(default_factory=set)  # positions not finished yet
    error: str | None = None
    memory: dict | None = None  # after the chapter: suggestions found, summary written
    queued_at: str = field(default_factory=_now)
    finished_at: str | None = None

    @property
    def active(self) -> bool:
        return self.state in ("queued", "running")

    def feed(self, ev: Progress) -> None:
        if ev.event == "start":
            self.total = ev.total
        elif ev.event in ("segment", "failed") and ev.position is not None:
            self.remaining.discard(ev.position)
        if ev.event in ("segment", "failed", "group", "done"):
            self.done, self.failed = ev.done, ev.failed
            self.total = ev.total or self.total

    def to_dict(self) -> dict:
        return {
            "chapter_id": self.chapter_id,
            "project_id": self.project_id,
            "chapter_title": self.chapter_title,
            "retranslate": self.retranslate,
            "state": self.state,
            "total": self.total,
            "done": self.done,
            "failed": self.failed,
            "remaining": sorted(self.remaining),
            "error": self.error,
            "memory": self.memory,
            "queued_at": self.queued_at,
            "finished_at": self.finished_at,
        }


Runner = Callable[[TranslationJob], Awaitable[None]]


class TranslationQueue:
    """FIFO of chapter translations, run one after the other by one worker."""

    def __init__(self, run: Runner) -> None:
        self._run = run
        self._jobs: list[TranslationJob] = []
        self._current: asyncio.Task | None = None
        self._stopped: TranslationJob | None = None  # cancelled by the user, not by close()
        self._worker: asyncio.Task | None = None
        self._wake = asyncio.Event()

    def list(self) -> list[TranslationJob]:
        return list(self._jobs)

    def get(self, chapter_id: int) -> TranslationJob | None:
        return next((j for j in reversed(self._jobs) if j.chapter_id == chapter_id), None)

    def add(self, job: TranslationJob) -> TranslationJob:
        """Queue ``job``; if that chapter is already queued or running, that job."""
        current = self.get(job.chapter_id)
        if current is not None and current.active:
            return current
        self._jobs = [j for j in self._jobs if j.chapter_id != job.chapter_id]
        self._jobs.append(job)
        finished = [j for j in self._jobs if not j.active]
        for old in finished[:-KEEP_FINISHED]:
            self._jobs.remove(old)
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._work())
        self._wake.set()
        return job

    async def cancel(self, chapter_id: int) -> TranslationJob | None:
        """Stop that chapter's translation (what is saved stays) or take it out of the
        queue. A finished job is cleared from the list."""
        job = self.get(chapter_id)
        if job is None:
            return None
        if job.state == "queued":
            self._finish(job, "cancelled")
        elif job.state == "running" and self._current is not None:
            self._stopped = job
            current = self._current
            current.cancel()
            await asyncio.gather(current, return_exceptions=True)
            while job.state == "running":  # let the worker record it
                await asyncio.sleep(0)
        else:
            self._jobs.remove(job)
        return job

    async def close(self) -> None:
        for job in self._jobs:
            if job.state == "queued":
                self._finish(job, "cancelled")
        if self._worker is not None and not self._worker.done():
            self._worker.cancel()  # also cancels the running job
            await asyncio.gather(self._worker, return_exceptions=True)

    def _finish(self, job: TranslationJob, state: str, error: str | None = None) -> None:
        job.state, job.error, job.finished_at = state, error, _now()
        if state != "done":
            job.remaining.clear()

    async def _work(self) -> None:
        while True:
            job = next((j for j in self._jobs if j.state == "queued"), None)
            if job is None:
                self._wake.clear()
                await self._wake.wait()
                continue
            job.state = "running"
            self._current = asyncio.create_task(self._run(job))
            try:
                await self._current
            except asyncio.CancelledError:
                self._finish(job, "cancelled")
                if self._stopped is job:  # the user stopped this job: go on with the next
                    self._stopped = None
                    continue
                raise  # the engine is stopping
            except Exception as exc:  # Ollama gone, model missing, a bug: tell the screen
                log.warning("translating chapter %d failed: %s", job.chapter_id, exc)
                self._finish(job, "failed", str(exc) or type(exc).__name__)
            else:
                self._finish(job, "done")
            finally:
                self._current = None
