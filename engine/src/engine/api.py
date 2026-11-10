"""HTTP API for the desktop UI. Run with ``uv run engine serve`` (binds 127.0.0.1)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from engine import db, ocr, pipeline
from engine.api_memory import register_memory_routes
from engine.config import Settings
from engine.fileio import ImageError, UnsupportedFileError, is_png, load_chapter
from engine.memory.postchapter import after_chapter
from engine.translator.ollama_client import (
    ModelNotFoundError,
    OllamaClient,
    OllamaError,
    OllamaNotRunningError,
)
from engine.translator.segmenter import segment_chapter


class ProjectIn(BaseModel):
    title: str = Field(min_length=1)


class ProjectOut(BaseModel):
    id: int
    title: str
    created_at: str


class ImportIn(BaseModel):
    project_id: int
    path: str = Field(description="Absolute path to a local .txt or .docx file")
    title: str | None = None


class SegmentOut(BaseModel):
    id: int
    position: int
    kind: str
    source_text: str
    machine_text: str | None
    final_text: str | None
    status: str
    error: str | None = None
    glossary_warning: list[str] | None = None  # approved names/terms missing in machine_text
    gender_warning: list[str] | None = None  # characters with a wrong-gender form


class ChapterOut(BaseModel):
    id: int
    project_id: int
    position: int
    title: str
    segment_count: int


class ChapterDetail(ChapterOut):
    segments: list[SegmentOut]


def create_app(
    settings: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None
) -> FastAPI:
    """Build the app. ``transport`` lets tests mock Ollama."""
    settings = settings or Settings.load()
    app = FastAPI(title="literary-translator engine", version="0.1.0")

    @contextmanager
    def open_db() -> Iterator:
        with closing(db.connect(settings.resolved_db_path)) as conn:
            yield conn

    def ollama() -> OllamaClient:
        return OllamaClient(
            base_url=settings.ollama_url,
            model=settings.model,
            num_ctx=settings.num_ctx,
            transport=transport,
        )

    @app.get("/health")
    async def health() -> JSONResponse:
        body = {"status": "ok", "ollama": True, "model": settings.model, "model_available": True}
        try:
            await ollama().check()
        except OllamaNotRunningError as exc:
            body |= {
                "status": "error",
                "ollama": False,
                "model_available": False,
                "detail": str(exc),
            }
        except ModelNotFoundError as exc:
            body |= {"status": "error", "model_available": False, "detail": str(exc)}
        return JSONResponse(body, status_code=200 if body["status"] == "ok" else 503)

    @app.post("/projects", status_code=201)
    def create_project(data: ProjectIn) -> ProjectOut:
        with open_db() as conn:
            p = db.create_project(conn, data.title)
        return ProjectOut(id=p.id, title=p.title, created_at=p.created_at)

    @app.post("/chapters/import", status_code=201)
    async def import_chapter(data: ImportIn) -> ChapterOut:
        """Import .txt/.docx, or a .png read by the vision model (tall images tiled)."""
        path = Path(data.path)
        try:
            if is_png(path):
                client = ocr.vision_client(settings, transport=transport)
                stem, text = await ocr.load_png_chapter(path, client)
            else:
                stem, text = load_chapter(path)
        except FileNotFoundError as exc:
            raise HTTPException(400, str(exc)) from exc
        except (UnsupportedFileError, ImageError) as exc:
            raise HTTPException(415, str(exc)) from exc
        except OllamaError as exc:
            raise HTTPException(503, str(exc)) from exc
        segments = segment_chapter(text)
        # Title: explicit > detected heading > file name.
        default_title = segments[0].text if segments and segments[0].kind == "heading" else stem
        if not segments:
            raise HTTPException(400, "File contains no text")
        with open_db() as conn:
            if db.get_project(conn, data.project_id) is None:
                raise HTTPException(404, f"project {data.project_id} not found")
            ch = db.create_chapter(conn, data.project_id, data.title or default_title, segments)
        return ChapterOut(**vars(ch), segment_count=len(segments))

    @app.get("/chapters/{chapter_id}")
    def get_chapter(chapter_id: int) -> ChapterDetail:
        with open_db() as conn:
            ch = db.get_chapter(conn, chapter_id)
            if ch is None:
                raise HTTPException(404, f"chapter {chapter_id} not found")
            segs = db.list_segments(conn, chapter_id)
        return ChapterDetail(
            **vars(ch),
            segment_count=len(segs),
            segments=[
                SegmentOut(**{k: v for k, v in vars(s).items() if k != "chapter_id"}) for s in segs
            ],
        )

    @app.post("/chapters/{chapter_id}/translate")
    async def translate(
        chapter_id: int, retranslate: bool = False, extract: bool = True, summarize: bool = True
    ) -> StreamingResponse:
        """Stream NDJSON ``Progress`` events (start, token, group, done | error). Once
        the chapter is complete, a final "memory" event reports new suggestions and
        whether a summary was written (disable with extract=false / summarize=false)."""
        with open_db() as conn:
            if db.get_chapter(conn, chapter_id) is None:
                raise HTTPException(404, f"chapter {chapter_id} not found")
        client = ollama()
        try:
            await client.check()
        except OllamaError as exc:
            raise HTTPException(503, str(exc)) from exc

        async def events() -> AsyncIterator[str]:
            with open_db() as conn:
                try:
                    async for ev in pipeline.translate_chapter(
                        conn,
                        client,
                        chapter_id,
                        retranslate=retranslate,
                        context_budget=settings.context_budget,
                    ):
                        yield json.dumps(ev.to_dict(), ensure_ascii=False) + "\n"
                    if extract or summarize:
                        after = await after_chapter(
                            conn, client, chapter_id, extract=extract, summarize=summarize
                        )
                        if after.ran:
                            notes = list(after.notes)
                            if after.extract and after.extract.error:
                                notes.append(f"suggestions skipped: {after.extract.error}")
                            event = {
                                "event": "memory",
                                "suggestions": after.extract.stored if after.extract else [],
                                "summary": after.summary is not None,
                                "notes": notes,
                            }
                            yield json.dumps(event, ensure_ascii=False) + "\n"
                except Exception as exc:  # report to the client; stream already started
                    yield (
                        json.dumps({"event": "error", "detail": str(exc)}, ensure_ascii=False)
                        + "\n"
                    )

        return StreamingResponse(events(), media_type="application/x-ndjson")

    register_memory_routes(app, open_db, ollama, settings)
    return app
