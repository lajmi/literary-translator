"""REST endpoints for learning from the user's edits (Phase 5), registered by
``api.create_app``.

    GET  /projects/{pid}/stats                       edit rate per chapter
    POST /projects/{pid}/embed                       embed approved segments now
    GET  /projects/{pid}/learned?status=             learned suggestions + examples
    POST /projects/{pid}/learned/analyse             recompute them now
    POST /projects/{pid}/learned/{lid}/approve       {"kind"?, "en"?, "ar"?, "rule"?, "keep_old"?}
    POST /projects/{pid}/learned/{lid}/reject
    GET  /segments/{id}/learned                      pending ones learned from this edit

After a segment is approved (PATCH /segments/{id}), ``Learner`` embeds the
project's new approved segments and refreshes its learned suggestions in the
background. Failures there (e.g. Ollama down) are logged and retried at the next
approval or with ``engine embed``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from engine import db
from engine.config import Settings
from engine.memory import learning, store
from engine.memory.examples import embed_client, embed_pending
from engine.translator.ollama_client import OllamaError

log = logging.getLogger(__name__)
EXCERPT = 200  # characters of an example's English source shown in the UI
WINDOW = 60  # characters shown on each side of the changed words


def window(text: str, needle: str, width: int = WINDOW) -> str:
    """The part of ``text`` around the first ``needle`` (diacritics ignored), with
    "…" where it was cut; the start of the text if the needle isn't found."""
    plain = learning.strip_diacritics(text)
    at = plain.find(learning.strip_diacritics(needle))
    if at < 0:
        return text if len(text) <= 2 * width else text[: 2 * width] + " …"
    # map the position back to the original text (diacritics removed before it)
    i = seen = 0
    while i < len(text) and seen < at:
        seen += text[i] == plain[seen] if seen < len(plain) else 1
        i += 1
    start, end = max(0, i - width), min(len(text), i + len(needle) + width)
    return ("… " if start else "") + text[start:end] + (" …" if end < len(text) else "")


class LearnedApproveIn(BaseModel):
    kind: Literal["glossary", "phrasebook", "style", "update"] | None = None
    en: str | None = None
    ar: str | None = None
    rule: str | None = None
    keep_old: bool = False  # update: keep the old Arabic form as an accepted alternative


def stats_json(stats: list[learning.ChapterStats]) -> dict:
    approved = sum(s.approved for s in stats)
    unchanged = sum(s.unchanged for s in stats)
    return {
        "chapters": [
            {
                "chapter_id": s.chapter_id,
                "number": s.number,
                "title": s.title,
                "approved": s.approved,
                "unchanged": s.unchanged,
                "unchanged_share": s.unchanged_share,
                "edit_rate": s.edit_rate,
            }
            for s in stats
        ],
        "approved": approved,
        "unchanged": unchanged,
        "unchanged_share": unchanged / approved if approved else None,
    }


class Learner:
    """Background upkeep after approvals, at most one run per project at a time;
    approvals during a run make it go once more."""

    def __init__(
        self,
        open_db: Callable[[], AbstractContextManager],
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.open_db = open_db
        self.settings = settings
        self.transport = transport
        self.running: set[int] = set()
        self.dirty: set[int] = set()

    async def after_approval(self, project_id: int) -> None:
        if project_id in self.running:
            self.dirty.add(project_id)
            return
        self.running.add(project_id)
        try:
            while True:
                self.dirty.discard(project_id)
                await self._run(project_id)
                if project_id not in self.dirty:
                    break
        finally:
            self.running.discard(project_id)

    async def _run(self, project_id: int) -> None:
        with self.open_db() as conn:
            learning.analyse(conn, project_id)
            try:
                await embed_pending(conn, embed_client(self.settings, self.transport), project_id)
            except OllamaError as exc:
                log.warning("embedding skipped (run `engine embed` later): %s", exc)


def register_learning_routes(
    app: FastAPI,
    open_db: Callable[[], AbstractContextManager],
    settings: Settings,
    learner: Learner,
) -> None:
    def project_or_404(conn, pid: int) -> None:
        if db.get_project(conn, pid) is None:
            raise HTTPException(404, f"project {pid} not found")

    def learned_or_404(conn, pid: int, lid: int) -> learning.Learned:
        item = learning.get_learned(conn, lid)
        if item is None or item.project_id != pid:  # never reach another project's entry
            raise HTTPException(404, f"learned suggestion {lid} not found in project {pid}")
        return item

    def expand(conn, items: list[learning.Learned]) -> list[dict]:
        """Each suggestion with its examples: source, machine draft, approved text."""
        pairs = {}
        if items:
            project = items[0].project_id
            pairs = {p.segment_id: p for p in learning.edit_pairs(conn, project_id=project)}
        out = []
        for item in items:
            examples = [
                {
                    "segment_id": sid,
                    "chapter_id": pairs[sid].chapter_id,
                    "source": pairs[sid].source_text[:EXCERPT],
                    "machine": window(pairs[sid].machine_text, item.machine_ar),
                    "final": window(pairs[sid].final_text, item.final_ar),
                }
                for sid in item.examples
                if sid in pairs
            ]
            data = vars(item) | {"examples": examples}
            out.append(data)
        return out

    @app.get("/projects/{pid}/stats")
    def project_stats(pid: int) -> dict:
        with open_db() as conn:
            project_or_404(conn, pid)
            return stats_json(learning.chapter_stats(conn, pid))

    @app.post("/projects/{pid}/embed")
    async def embed_project(pid: int) -> dict:
        with open_db() as conn:
            project_or_404(conn, pid)
            try:
                report = await embed_pending(conn, embed_client(settings, learner.transport), pid)
            except OllamaError as exc:
                raise HTTPException(503, str(exc)) from exc
        return {"embedded": report.embedded, "seconds": round(report.seconds, 2)}

    @app.get("/projects/{pid}/learned")
    def list_learned(pid: int, status: str | None = "suggested") -> list[dict]:
        with open_db() as conn:
            project_or_404(conn, pid)
            return expand(conn, learning.list_learned(conn, pid, status or None))

    @app.post("/projects/{pid}/learned/analyse")
    def analyse(pid: int) -> list[dict]:
        with open_db() as conn:
            project_or_404(conn, pid)
            return expand(conn, learning.analyse(conn, pid))

    @app.post("/projects/{pid}/learned/{lid}/approve")
    def approve(pid: int, lid: int, data: LearnedApproveIn | None = None) -> dict:
        data = data or LearnedApproveIn()
        with open_db() as conn:
            item = learned_or_404(conn, pid, lid)
            if item.status != "suggested":
                raise HTTPException(409, f"learned suggestion {lid} is already {item.status}")
            try:
                entry = learning.approve(
                    conn,
                    lid,
                    kind=data.kind,
                    en=data.en,
                    ar=data.ar,
                    rule=data.rule,
                    keep_old=data.keep_old,
                )
            except store.InvalidEntryError as exc:
                raise HTTPException(422, str(exc)) from exc
            return {"kind": store.kind_of(entry), "entry": store.to_dict(entry)}

    @app.post("/projects/{pid}/learned/{lid}/reject")
    def reject(pid: int, lid: int) -> dict:
        with open_db() as conn:
            learned_or_404(conn, pid, lid)
            return vars(learning.reject(conn, lid))

    @app.get("/segments/{segment_id}/learned")
    def segment_learned(segment_id: int) -> list[dict]:
        with open_db() as conn:
            if db.get_segment(conn, segment_id) is None:
                raise HTTPException(404, f"segment {segment_id} not found")
            return expand(conn, learning.for_segment(conn, segment_id))


async def run_soon(learner: Learner, project_id: int) -> None:
    """Fire-and-forget wrapper used by BackgroundTasks."""
    try:
        await learner.after_approval(project_id)
    except Exception:  # never let a background failure surface as a server error
        log.exception("learning after approval failed")
