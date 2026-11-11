"""HTTP API for the desktop UI. Run with ``uv run engine serve`` (binds 127.0.0.1)."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import AsyncIterator, Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field

from engine import db, ocr, pipeline
from engine.api_memory import register_memory_routes
from engine.api_segments import SegmentOut, images_dir, register_segment_routes, segment_out
from engine.config import Settings
from engine.fileio import ImageError, UnsupportedFileError, is_png, load_chapter
from engine.fileio.png import png_info
from engine.memory.postchapter import after_chapter
from engine.translator.ollama_client import (
    ModelNotFoundError,
    OllamaClient,
    OllamaError,
    OllamaNotRunningError,
)
from engine.translator.segmenter import segment_chapter, segments_from_sections

# The desktop app's webview origins (dev server, Tauri on Linux/macOS, Tauri on Windows).
TAURI_ORIGINS = ["http://localhost:1420", "tauri://localhost", "http://tauri.localhost"]


class ProjectIn(BaseModel):
    title: str = Field(min_length=1)
    original_title: str = ""
    author: str = ""


class ProjectOut(BaseModel):
    id: int
    title: str
    created_at: str
    original_title: str = ""
    author: str = ""


class ImportIn(BaseModel):
    project_id: int
    path: str = Field(description="Absolute path to a local .txt, .docx or .png file")
    title: str | None = None


class ImageImportIn(BaseModel):
    """An image already converted to PNG by the app (e.g. from JPG/WebP)."""

    project_id: int
    file_name: str = Field(description="Original file name, used for the default title")
    png_base64: str
    title: str | None = None


class TextChapterIn(BaseModel):
    """A chapter typed in the app, section by section."""

    project_id: int
    title: str = Field(min_length=1)
    sections: list[str] = Field(min_length=1)


class ChapterOut(BaseModel):
    id: int
    project_id: int
    position: int
    title: str
    segment_count: int
    has_image: bool = False


class ChapterDetail(ChapterOut):
    segments: list[SegmentOut]


def create_app(
    settings: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None
) -> FastAPI:
    """Build the app. ``transport`` lets tests mock Ollama."""
    settings = settings or Settings.load()
    app = FastAPI(title="literary-translator engine", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=TAURI_ORIGINS,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/docs")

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

    @app.get("/settings")
    def effective_settings() -> dict:
        """Read-only view of the effective configuration (Settings screen)."""
        return {
            "model": settings.model,
            "vision_model": settings.vision_model,
            "num_ctx": settings.num_ctx,
            "context_budget": settings.context_budget,
            "ollama_url": settings.ollama_url,
            "db_path": str(settings.resolved_db_path),
        }

    @app.post("/projects", status_code=201)
    def create_project(data: ProjectIn) -> ProjectOut:
        with open_db() as conn:
            p = db.create_project(conn, data.title, data.original_title, data.author)
        return ProjectOut(**vars(p))

    def store_chapter(
        project_id: int, title: str | None, stem: str, text: str, image: bytes | None
    ) -> ChapterOut:
        segments = segment_chapter(text)
        if not segments:
            raise HTTPException(400, "File contains no text")
        # Title: explicit > detected heading > file name.
        default_title = segments[0].text if segments[0].kind == "heading" else stem
        with open_db() as conn:
            if db.get_project(conn, project_id) is None:
                raise HTTPException(404, f"project {project_id} not found")
            ch = db.create_chapter(conn, project_id, title or default_title, segments)
            if image is not None:  # keep the original for "show original image"
                folder = images_dir(settings)
                folder.mkdir(parents=True, exist_ok=True)
                name = f"chapter-{ch.id}.png"
                (folder / name).write_bytes(image)
                db.set_chapter_image(conn, ch.id, name)
        return ChapterOut(**vars(ch), segment_count=len(segments), has_image=image is not None)

    @app.post("/chapters/import", status_code=201)
    async def import_chapter(data: ImportIn) -> ChapterOut:
        """Import .txt/.docx, or a .png read by the vision model (tall images tiled)."""
        path = Path(data.path)
        image = None
        try:
            if is_png(path):
                client = ocr.vision_client(settings, transport=transport)
                stem, text = await ocr.load_png_chapter(path, client)
                image = path.read_bytes()
            else:
                stem, text = load_chapter(path)
        except FileNotFoundError as exc:
            raise HTTPException(400, str(exc)) from exc
        except (UnsupportedFileError, ImageError) as exc:
            raise HTTPException(415, str(exc)) from exc
        except OllamaError as exc:
            raise HTTPException(503, str(exc)) from exc
        return store_chapter(data.project_id, data.title, stem, text, image)

    @app.post("/chapters/text", status_code=201)
    def create_text_chapter(data: TextChapterIn) -> ChapterOut:
        """Create a chapter from text typed in the app (each section may hold
        several paragraphs separated by blank lines)."""
        segments = segments_from_sections(data.sections)
        if not segments:
            raise HTTPException(422, "the chapter has no text")
        with open_db() as conn:
            if db.get_project(conn, data.project_id) is None:
                raise HTTPException(404, f"project {data.project_id} not found")
            ch = db.create_chapter(conn, data.project_id, data.title.strip(), segments)
        return ChapterOut(**vars(ch), segment_count=len(segments))

    @app.post("/chapters/import-image", status_code=201)
    async def import_image(data: ImageImportIn) -> ChapterOut:
        """Import an image the app has converted to PNG (JPG/WebP are decoded by the
        webview, so the engine needs no image library)."""
        try:
            png = base64.b64decode(data.png_base64, validate=True)
            png_info(png)
            client = ocr.vision_client(settings, transport=transport)
            await client.check()
            text = await ocr.transcribe_png(client, png)
        except (binascii.Error, ImageError) as exc:
            raise HTTPException(415, f"not a valid PNG: {exc}") from exc
        except OllamaError as exc:
            raise HTTPException(503, str(exc)) from exc
        return store_chapter(data.project_id, data.title, Path(data.file_name).stem, text, png)

    @app.get("/chapters/{chapter_id}")
    def get_chapter(chapter_id: int) -> ChapterDetail:
        with open_db() as conn:
            ch = db.get_chapter(conn, chapter_id)
            if ch is None:
                raise HTTPException(404, f"chapter {chapter_id} not found")
            segs = db.list_segments(conn, chapter_id)
            has_image = db.chapter_image(conn, chapter_id) is not None
        return ChapterDetail(
            **vars(ch),
            segment_count=len(segs),
            has_image=has_image,
            segments=[segment_out(s) for s in segs],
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
    register_segment_routes(app, open_db, ollama, settings)
    return app
