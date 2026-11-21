"""REST endpoints for export and search (Phase 6), registered by ``api.create_app``.

POST /projects/{pid}/export   {"format", "path", "first"?, "last"?, "unreviewed"?}
                              writes the file at ``path`` (from the app's save
                              dialog) and returns what was written
GET  /projects/{pid}/search?q=&chapter_id=&limit=
                              segments matching ``q`` (English → source,
                              Arabic → translation), with ranges to highlight
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from engine import db, search
from engine.export import ExportError, Report, collect, default_file_name, export


class ExportIn(BaseModel):
    format: Literal["txt", "docx", "epub"]
    path: str  # absolute path chosen by the user
    first: int | None = None  # 1-based chapter number (default: the first)
    last: int | None = None  # inclusive (default: the last)
    unreviewed: Literal["mark", "plain", "omit"] = "mark"


def register_export_routes(app: FastAPI, open_db: Callable[[], AbstractContextManager]) -> None:
    @app.post("/projects/{pid}/export")
    def export_project(pid: int, data: ExportIn) -> dict:
        path = Path(data.path).expanduser()
        if not path.is_absolute():
            raise HTTPException(422, "path must be absolute")
        if not path.suffix:
            path = path.with_suffix(f".{data.format}")
        if not path.parent.is_dir():
            raise HTTPException(422, f"folder not found: {path.parent}")
        with open_db() as conn:
            if db.get_project(conn, pid) is None:
                raise HTTPException(404, f"project {pid} not found")
            try:
                report = export(
                    conn,
                    pid,
                    data.format,
                    path,
                    first=data.first,
                    last=data.last,
                    unreviewed=data.unreviewed,
                )
            except ExportError as exc:
                raise HTTPException(422, str(exc)) from exc
            except OSError as exc:
                raise HTTPException(500, f"cannot write {path}: {exc}") from exc
        return asdict(report) | {"path": str(path)}

    @app.get("/projects/{pid}/export/preview")
    def export_preview(
        pid: int,
        format: Literal["txt", "docx", "epub"] = "epub",
        first: int | None = None,
        last: int | None = None,
        unreviewed: Literal["mark", "plain", "omit"] = "mark",
    ) -> dict:
        with open_db() as conn:
            if db.get_project(conn, pid) is None:
                raise HTTPException(404, f"project {pid} not found")
            report = Report()
            try:
                book = collect(conn, pid, first, last, unreviewed, report)
            except ExportError as exc:
                raise HTTPException(422, str(exc)) from exc
            total = len(db.list_chapters(conn, pid))
        name = default_file_name(book, format, report.first, report.last, total)
        return asdict(report) | {"path": None, "file_name": name}

    @app.get("/projects/{pid}/search")
    def search_project(
        pid: int, q: str, chapter_id: int | None = None, limit: int = search.DEFAULT_LIMIT
    ) -> dict:
        with open_db() as conn:
            if db.get_project(conn, pid) is None:
                raise HTTPException(404, f"project {pid} not found")
            results = search.search(
                conn, pid, q, chapter_id=chapter_id, limit=max(1, min(limit, 1000))
            )
        return asdict(results)
