"""REST endpoints for the per-novel memory, registered by ``api.create_app``.

    /projects/{pid}/memory/rename/preview               POST {"old", "new"}: what would change
    /projects/{pid}/memory/rename                       POST {"old", "new"}: rewrite translations
    /projects/{pid}/memory/suggestions                  GET
    /projects/{pid}/memory/suggestions/{sid}/approve    POST {"ar"?, "gender"?}
    /projects/{pid}/memory/suggestions/{sid}/reject     POST
    /projects/{pid}/memory/{kind}                       GET (?status, ?effective), POST
    /projects/{pid}/memory/{kind}/export.csv            GET
    /projects/{pid}/memory/{kind}/import                POST {"path": "..."}
    /projects/{pid}/memory/{kind}/export                POST {"path": "..."} (write CSV there)
    /projects/{pid}/memory/{kind}/{entry_id}            PATCH, DELETE
    /memory/global/{phrasebook|style}[...]              same, for the global scope
    /chapters/{id}/context?batch=&batch_size=           GET  (what translate would inject)
    /chapters/{id}/summary                              GET
    /chapters/{id}/summarize                            POST
    /chapters/{id}/extract                              POST

kind is one of: characters, glossary, phrasebook, style. An entry can only be
read or changed through its own project's URL (or the global one).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Body, FastAPI, HTTPException, Response
from pydantic import BaseModel

from engine import db, pipeline
from engine.config import Settings
from engine.memory import csvio, extract, rename, store
from engine.memory.context import build_context, load_memory
from engine.memory.summary import SummaryError, summarize_chapter
from engine.translator.ollama_client import OllamaClient, OllamaError
from engine.translator.segmenter import DEFAULT_MAX_PARAGRAPHS, Segment

Kind = Literal["characters", "glossary", "phrasebook", "style"]
JsonBody = Annotated[dict[str, Any], Body()]
GlobalKind = Literal["phrasebook", "style"]


class PathIn(BaseModel):
    path: str


class RenameIn(BaseModel):
    old: str
    new: str


class ApproveIn(BaseModel):
    ar: str | None = None
    gender: Literal["male", "female", "unknown"] | None = None


def register_memory_routes(
    app: FastAPI,
    open_db: Callable[[], AbstractContextManager],
    ollama: Callable[[], OllamaClient],
    settings: Settings,
) -> None:
    def project_or_404(conn, pid: int) -> None:
        if db.get_project(conn, pid) is None:
            raise HTTPException(404, f"project {pid} not found")

    def entry_in_scope(conn, kind: str, entry_id: int, scope: int | None) -> store.Entry:
        entry = store.get(conn, kind, entry_id)
        if entry is None or entry.project_id != scope:  # never cross projects
            raise HTTPException(404, f"{kind} entry {entry_id} not found here")
        return entry

    def invalid(exc: Exception) -> HTTPException:
        return HTTPException(422, str(exc))

    # --- generic handlers shared by project and global routes --------------------

    def list_(kind: str, scope: int | None, status: str | None, effective: bool) -> list[dict]:
        with open_db() as conn:
            if scope is not None:
                project_or_404(conn, scope)
            if effective and scope is not None and kind in store.GLOBAL_KINDS:
                entries = (
                    store.effective_phrasebook(conn, scope)
                    if kind == "phrasebook"
                    else store.effective_style_rules(conn, scope)
                )
            else:
                entries = store.list_entries(conn, kind, scope, status)
        return [store.to_dict(e) for e in entries]

    def create(kind: str, scope: int | None, data: dict[str, Any]) -> dict:
        with open_db() as conn:
            if scope is not None:
                project_or_404(conn, scope)
            try:
                return store.to_dict(store.add(conn, store.from_dict(kind, scope, data)))
            except store.InvalidEntryError as exc:
                raise invalid(exc) from exc

    def patch(kind: str, scope: int | None, entry_id: int, data: dict[str, Any]) -> dict:
        with open_db() as conn:
            entry_in_scope(conn, kind, entry_id, scope)
            changes = {k: v for k, v in data.items() if k not in ("id", "kind")}
            try:
                return store.to_dict(
                    store.update(conn, kind, entry_id, **store.coerce(kind, changes))
                )
            except store.InvalidEntryError as exc:
                raise invalid(exc) from exc

    def remove(kind: str, scope: int | None, entry_id: int) -> Response:
        with open_db() as conn:
            entry_in_scope(conn, kind, entry_id, scope)
            store.delete(conn, kind, entry_id)
        return Response(status_code=204)

    def export(kind: str, scope: int | None) -> Response:
        with open_db() as conn:
            if scope is not None:
                project_or_404(conn, scope)
            text, _ = csvio.export_text(conn, kind, scope)
        name = f"{kind}-{'global' if scope is None else f'project{scope}'}.csv"
        return Response(
            "﻿" + text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    def export_to(kind: str, scope: int | None, body: PathIn) -> dict:
        """Write the CSV to a path chosen in the app's save dialog."""
        with open_db() as conn:
            if scope is not None:
                project_or_404(conn, scope)
            try:
                n = csvio.export_csv(conn, kind, scope, Path(body.path))
            except OSError as exc:
                raise HTTPException(400, f"cannot write {body.path}: {exc}") from exc
        return {"rows": n, "path": body.path}

    def import_(kind: str, scope: int | None, body: PathIn) -> dict:
        with open_db() as conn:
            if scope is not None:
                project_or_404(conn, scope)
            try:
                r = csvio.import_csv(conn, kind, scope, Path(body.path))
            except FileNotFoundError as exc:
                raise HTTPException(400, f"file not found: {body.path}") from exc
            except csvio.CsvImportError as exc:
                raise HTTPException(422, {"errors": exc.errors}) from exc
        return {"added": r.added, "updated": r.updated}

    # --- a changed form applied to existing translations (before /{kind}) -------

    def rename_changes(conn, pid: int, body: RenameIn) -> list[rename.Change]:
        project_or_404(conn, pid)
        return rename.find_changes(conn, pid, body.old, body.new)

    def rename_counts(changes: list[rename.Change]) -> dict:
        return {
            "segments": len(changes),
            "occurrences": sum(c.count for c in changes),
            "chapters": len({c.chapter_id for c in changes}),
            "human": sum(c.human for c in changes),
        }

    @app.post("/projects/{pid}/memory/rename/preview")
    def rename_preview(pid: int, body: RenameIn) -> dict:
        with open_db() as conn:
            changes = rename_changes(conn, pid, body)
        return {**rename_counts(changes), "examples": [rename.snippet(c) for c in changes[:3]]}

    @app.post("/projects/{pid}/memory/rename")
    def rename_apply(pid: int, body: RenameIn) -> dict:
        with open_db() as conn:
            changes = rename_changes(conn, pid, body)
            rename.apply_changes(conn, changes)
        return {**rename_counts(changes), "segment_ids": [c.segment_id for c in changes]}

    # --- suggestions (registered before /{kind} so "suggestions" isn't a kind) ---

    def parse_sid(sid: str) -> tuple[str, int]:
        m = re.fullmatch(r"([cg])(\d+)", sid.lower())
        if not m:
            raise HTTPException(404, f"unknown suggestion id {sid!r}")
        return ("characters" if m.group(1) == "c" else "glossary"), int(m.group(2))

    @app.get("/projects/{pid}/memory/suggestions")
    def suggestions(pid: int) -> dict:
        with open_db() as conn:
            project_or_404(conn, pid)
            chars = store.list_entries(conn, "characters", pid, "suggested")
            terms = store.list_entries(conn, "glossary", pid, "suggested")
        return {
            "characters": [{"sid": f"c{c.id}", **store.to_dict(c)} for c in chars],
            "glossary": [{"sid": f"g{t.id}", **store.to_dict(t)} for t in terms],
        }

    def set_status(pid: int, sid: str, status: str, body: ApproveIn | None) -> dict:
        kind, entry_id = parse_sid(sid)
        changes: dict[str, Any] = {"status": status}
        if body and body.ar:
            changes["name_ar" if kind == "characters" else "term_ar"] = body.ar
        if body and body.gender:
            if kind != "characters":
                raise HTTPException(422, "gender applies to characters only")
            changes["gender"] = body.gender
        with open_db() as conn:
            entry_in_scope(conn, kind, entry_id, pid)
            try:
                return store.to_dict(store.update(conn, kind, entry_id, **changes))
            except store.InvalidEntryError as exc:
                raise invalid(exc) from exc

    @app.post("/projects/{pid}/memory/suggestions/{sid}/approve")
    def approve(pid: int, sid: str, body: ApproveIn | None = None) -> dict:
        return set_status(pid, sid, "approved", body)

    @app.post("/projects/{pid}/memory/suggestions/{sid}/reject")
    def reject(pid: int, sid: str) -> dict:
        return set_status(pid, sid, "rejected", None)

    # --- project scope (fixed sub-paths before /{entry_id}) ----------------------

    @app.get("/projects/{pid}/memory/{kind}/export.csv")
    def project_export(pid: int, kind: Kind) -> Response:
        return export(kind, pid)

    @app.post("/projects/{pid}/memory/{kind}/export")
    def project_export_to(pid: int, kind: Kind, body: PathIn) -> dict:
        return export_to(kind, pid, body)

    @app.post("/projects/{pid}/memory/{kind}/import")
    def project_import(pid: int, kind: Kind, body: PathIn) -> dict:
        return import_(kind, pid, body)

    @app.get("/projects/{pid}/memory/{kind}")
    def project_list(
        pid: int, kind: Kind, status: str | None = None, effective: bool = False
    ) -> list[dict]:
        return list_(kind, pid, status, effective)

    @app.post("/projects/{pid}/memory/{kind}", status_code=201)
    def project_create(pid: int, kind: Kind, data: JsonBody) -> dict:
        return create(kind, pid, data)

    @app.patch("/projects/{pid}/memory/{kind}/{entry_id}")
    def project_patch(pid: int, kind: Kind, entry_id: int, data: JsonBody) -> dict:
        return patch(kind, pid, entry_id, data)

    @app.delete("/projects/{pid}/memory/{kind}/{entry_id}", status_code=204)
    def project_delete(pid: int, kind: Kind, entry_id: int) -> Response:
        return remove(kind, pid, entry_id)

    # --- global scope (phrasebook, style) -------------------------------------

    @app.get("/memory/global/{kind}/export.csv")
    def global_export(kind: GlobalKind) -> Response:
        return export(kind, None)

    @app.post("/memory/global/{kind}/export")
    def global_export_to(kind: GlobalKind, body: PathIn) -> dict:
        return export_to(kind, None, body)

    @app.post("/memory/global/{kind}/import")
    def global_import(kind: GlobalKind, body: PathIn) -> dict:
        return import_(kind, None, body)

    @app.get("/memory/global/{kind}")
    def global_list(kind: GlobalKind) -> list[dict]:
        return list_(kind, None, None, False)

    @app.post("/memory/global/{kind}", status_code=201)
    def global_create(kind: GlobalKind, data: JsonBody) -> dict:
        return create(kind, None, data)

    @app.patch("/memory/global/{kind}/{entry_id}")
    def global_patch(kind: GlobalKind, entry_id: int, data: JsonBody) -> dict:
        return patch(kind, None, entry_id, data)

    @app.delete("/memory/global/{kind}/{entry_id}", status_code=204)
    def global_delete(kind: GlobalKind, entry_id: int) -> Response:
        return remove(kind, None, entry_id)

    # --- chapter-level memory ---------------------------------------------------

    @app.get("/chapters/{chapter_id}/context")
    def chapter_context(
        chapter_id: int, batch: int = 1, batch_size: int = DEFAULT_MAX_PARAGRAPHS
    ) -> dict:
        with open_db() as conn:
            ch = db.get_chapter(conn, chapter_id)
            if ch is None:
                raise HTTPException(404, f"chapter {chapter_id} not found")
            prev = db.previous_chapter(conn, chapter_id)
            memory = load_memory(conn, ch.project_id, prev.id if prev else None)
            rows = db.list_segments(conn, chapter_id)
        segments = [Segment(r.position, r.source_text, r.kind) for r in rows]  # type: ignore[arg-type]
        batches = pipeline.plan_batches(segments, batch_size=max(1, batch_size))
        if not 1 <= batch <= len(batches):
            raise HTTPException(422, f"batch must be between 1 and {len(batches)}")
        block = build_context(memory, [s.text for s in batches[batch - 1]], settings.context_budget)
        return {
            "batch": batch,
            "batches": len(batches),
            "positions": [s.index for s in batches[batch - 1]],
            "text": block.text,
            "tokens": block.tokens,
            "budget": settings.context_budget,
            "dropped": list(block.dropped),
            "over_budget": block.over_budget,
        }

    @app.get("/chapters/{chapter_id}/summary")
    def chapter_summary(chapter_id: int) -> dict:
        with open_db() as conn:
            saved = store.get_summary(conn, chapter_id)
        if saved is None:
            raise HTTPException(404, "no summary for this chapter yet")
        return {
            "chapter_id": chapter_id,
            "summary_ar": saved.summary_ar,
            "generated_by_model": saved.generated_by_model,
            "created_at": saved.created_at,
        }

    @app.post("/chapters/{chapter_id}/summarize")
    async def chapter_summarize(chapter_id: int) -> dict:
        client = ollama()
        with open_db() as conn:
            if db.get_chapter(conn, chapter_id) is None:
                raise HTTPException(404, f"chapter {chapter_id} not found")
            try:
                await client.check()
                s = await summarize_chapter(conn, client, chapter_id)
            except OllamaError as exc:
                raise HTTPException(503, str(exc)) from exc
            except SummaryError as exc:
                raise HTTPException(409, str(exc)) from exc
        return {
            "chapter_id": chapter_id,
            "summary_ar": s.summary_ar,
            "generated_by_model": s.generated_by_model,
        }

    @app.post("/chapters/{chapter_id}/extract")
    async def chapter_extract(chapter_id: int) -> dict:
        client = ollama()
        with open_db() as conn:
            if db.get_chapter(conn, chapter_id) is None:
                raise HTTPException(404, f"chapter {chapter_id} not found")
            try:
                await client.check()
                r = await extract.extract_chapter(conn, client, chapter_id)
            except OllamaError as exc:
                raise HTTPException(503, str(exc)) from exc
        return {
            "candidates": [c.name for c in r.candidates],
            "suggestions": r.stored,
            "invalid_items": r.skipped_items,
            "error": r.error,
        }
