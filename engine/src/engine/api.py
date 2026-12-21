"""HTTP API for the desktop UI. Run with ``uv run engine serve`` (binds 127.0.0.1)."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, closing, contextmanager
from pathlib import Path
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field

from engine import __version__, backup, db, importing, ocr, ollama_admin, pipeline
from engine.api_align import register_align_routes
from engine.api_export import register_export_routes
from engine.api_learning import Learner, register_learning_routes
from engine.api_memory import register_memory_routes
from engine.api_segments import SegmentOut, images_dir, register_segment_routes, segment_out
from engine.api_system import register_system_routes
from engine.config import LiveSettings, Settings
from engine.fileio import ImageError, UnsupportedFileError
from engine.importing import ImportItem
from engine.jobs import Jobs
from engine.local_only import LocalOnly
from engine.memory.examples import make_finder
from engine.memory.postchapter import after_chapter
from engine.ollama_admin import PullManager
from engine.ollama_install import OllamaInstaller
from engine.translation_jobs import TranslationJob, TranslationQueue
from engine.translator.ollama_client import (
    ModelNotFoundError,
    OllamaClient,
    OllamaError,
    OllamaNotRunningError,
    RemoteModelError,
)
from engine.translator.segmenter import segments_from_sections

BACKUP_CHECK_SECONDS = 3600
log = logging.getLogger(__name__)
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


class TypedChapterIn(BaseModel):
    """A chapter typed in the app, section by section."""

    title: str = Field(min_length=1)
    sections: list[str] = Field(min_length=1)


class InlineImage(BaseModel):
    name: str
    png_base64: str


class MultiImportIn(BaseModel):
    paths: list[str] = []
    images: list[InlineImage] = []  # JPG/WebP converted to PNG by the app
    mode: Literal["one_chapter", "chapter_per_file"] = "chapter_per_file"
    title: str | None = None  # for one_chapter


class ChapterOut(BaseModel):
    id: int
    project_id: int
    position: int
    title: str
    segment_count: int
    has_image: bool = False


class ChapterDetail(ChapterOut):
    segments: list[SegmentOut]
    # the user's own translation (``api_align``): waiting for review, or approved
    reference: Literal["pending", "applied"] | None = None


def purge_trash(settings: Settings, days: int = db.TRASH_DAYS) -> int:
    """Empty old trash (history kept) and delete those chapters' page images."""
    with closing(db.connect(settings.resolved_db_path)) as conn:
        files = db.purge_trash(conn, days)
    for name in files:
        (images_dir(settings) / name).unlink(missing_ok=True)
    return len(files)


def create_app(
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    installer: OllamaInstaller | None = None,
    unload_on_exit: bool = False,
) -> FastAPI:
    """Build the app. ``transport`` lets tests mock Ollama, ``installer`` the
    download of Ollama itself. ``unload_on_exit`` (the desktop app): free the
    models' memory in Ollama when the engine stops."""
    settings = LiveSettings(settings or Settings.load())
    jobs = Jobs()

    async def daily_backups() -> None:
        """Today's backup now, then whenever a new day starts while the app is open."""
        while True:
            try:
                await asyncio.to_thread(backup.daily, settings.resolved_db_path)
            except Exception:  # a full disk must not stop the app
                log.exception("daily backup failed")
            await asyncio.sleep(BACKUP_CHECK_SECONDS)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        purge_trash(settings)  # chapters deleted more than 30 days ago leave the trash
        task = asyncio.create_task(daily_backups())
        yield
        task.cancel()
        await translations.close()
        await pulls.close()
        await ollama_installer.close()
        if unload_on_exit:
            mine = [settings.model, settings.vision_model, settings.embed_model]
            await ollama_admin.unload_models(ollama(), mine)

    app = FastAPI(title="literary-translator engine", version=__version__, lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=TAURI_ORIGINS,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.jobs = jobs
    app.add_middleware(LocalOnly, origins=TAURI_ORIGINS)  # outermost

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
    async def health(engine_only: bool = False) -> JSONResponse:
        """Ollama and the translation model. ``engine_only`` just tells that the engine
        itself answers (the app's startup check; works without Ollama)."""
        if engine_only:
            return JSONResponse({"status": "ok", "version": __version__})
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
        except (ModelNotFoundError, RemoteModelError) as exc:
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
            "embed_model": settings.embed_model,
            "example_threshold": settings.example_threshold,
            "ollama_url": settings.ollama_url,
            "db_path": str(settings.resolved_db_path),
        }

    @app.post("/projects", status_code=201)
    def create_project(data: ProjectIn) -> ProjectOut:
        with open_db() as conn:
            p = db.create_project(conn, data.title, data.original_title, data.author)
        return ProjectOut(**vars(p))

    def vision() -> OllamaClient:
        return ocr.vision_client(settings, transport=transport)

    async def import_single(project_id: int, title: str | None, item: ImportItem) -> ChapterOut:
        """One file -> one chapter (pages and source type recorded)."""
        with jobs.job("import"):
            return await _import_single(project_id, title, item)

    async def _import_single(project_id: int, title: str | None, item: ImportItem) -> ChapterOut:
        try:
            importing.check_items([item])
            with open_db() as conn:
                if db.get_project(conn, project_id) is None:
                    raise HTTPException(404, f"project {project_id} not found")
            client = vision() if importing.needs_vision([item]) else None
            if client:
                await client.check()
            content = await importing.read_item(item, client, [])
            with open_db() as conn:
                ch, n = importing.store_chapter(
                    conn, project_id, title, [content], images_dir(settings)
                )
        except FileNotFoundError as exc:
            raise HTTPException(400, str(exc)) from exc
        except (UnsupportedFileError, ImageError) as exc:
            raise HTTPException(415, str(exc)) from exc
        except OllamaError as exc:
            raise HTTPException(503, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return ChapterOut(
            **vars(ch), segment_count=n, has_image=bool(content.pages and content.pages[0].png)
        )

    @app.post("/chapters/import", status_code=201)
    async def import_chapter(data: ImportIn) -> ChapterOut:
        """Import one .txt/.docx/.png file as a chapter."""
        path = Path(data.path)
        return await import_single(data.project_id, data.title, ImportItem(path.name, path=path))

    @app.post("/chapters/import-image", status_code=201)
    async def import_image(data: ImageImportIn) -> ChapterOut:
        """Import an image the app has converted to PNG (JPG/WebP are decoded by the
        webview, so the engine needs no image library)."""
        try:
            png = base64.b64decode(data.png_base64, validate=True)
        except binascii.Error as exc:
            raise HTTPException(415, f"not a valid PNG: {exc}") from exc
        return await import_single(data.project_id, data.title, ImportItem(data.file_name, png=png))

    @app.post("/projects/{project_id}/chapters", status_code=201)
    def create_typed_chapter(project_id: int, data: TypedChapterIn) -> ChapterOut:
        """A chapter typed in the app: exactly one section with blank-line paragraphs
        is split like a file; otherwise each section is one segment."""
        segments = segments_from_sections(data.sections)
        if not segments:
            raise HTTPException(422, "the chapter has no text")
        with open_db() as conn:
            if db.get_project(conn, project_id) is None:
                raise HTTPException(404, f"project {project_id} not found")
            ch = db.create_chapter(conn, project_id, data.title.strip(), segments, "text")
        return ChapterOut(**vars(ch), segment_count=len(segments))

    @app.post("/projects/{project_id}/chapters/import")
    async def import_many(project_id: int, data: MultiImportIn) -> StreamingResponse:
        """Import several files (natural filename order) as one chapter or one chapter
        per file. Streams NDJSON events: file, page, chapter, error, done."""
        items = [ImportItem(Path(p).name, path=Path(p)) for p in data.paths]
        try:
            items += [
                ImportItem(i.name, png=base64.b64decode(i.png_base64, validate=True))
                for i in data.images
            ]
            if not items:
                raise HTTPException(422, "give paths and/or images")
            importing.check_items(items)
        except FileNotFoundError as exc:
            raise HTTPException(400, str(exc)) from exc
        except (UnsupportedFileError, ImageError, binascii.Error) as exc:
            raise HTTPException(415, str(exc)) from exc
        with open_db() as conn:
            if db.get_project(conn, project_id) is None:
                raise HTTPException(404, f"project {project_id} not found")
        client = vision() if importing.needs_vision(items) else None
        if client:
            try:
                await client.check()
            except OllamaError as exc:
                raise HTTPException(503, str(exc)) from exc

        async def events() -> AsyncIterator[str]:
            with jobs.job("import"), open_db() as conn:
                try:
                    async for ev in importing.import_files(
                        conn, project_id, items, data.mode, client, images_dir(settings), data.title
                    ):
                        yield json.dumps(ev, ensure_ascii=False) + "\n"
                except Exception as exc:  # stream already started
                    yield (
                        json.dumps({"event": "error", "detail": str(exc)}, ensure_ascii=False)
                        + "\n"
                    )

        return StreamingResponse(events(), media_type="application/x-ndjson")

    @app.get("/chapters/{chapter_id}")
    def get_chapter(chapter_id: int) -> ChapterDetail:
        with open_db() as conn:
            ch = db.get_chapter(conn, chapter_id)
            if ch is None:
                raise HTTPException(404, f"chapter {chapter_id} not found")
            segs = db.list_segments(conn, chapter_id)
            has_image = db.chapter_image(conn, chapter_id) is not None
            ref = db.get_reference(conn, chapter_id)
        return ChapterDetail(
            **vars(ch),
            segment_count=len(segs),
            has_image=has_image,
            reference=None if ref is None else ("applied" if ref["applied_at"] else "pending"),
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
            with jobs.job("translation"), open_db() as conn:
                try:
                    chapter = db.get_chapter(conn, chapter_id)
                    finder = make_finder(conn, settings, chapter.project_id, transport=transport)
                    async for ev in pipeline.translate_chapter(
                        conn,
                        client,
                        chapter_id,
                        retranslate=retranslate,
                        context_budget=settings.context_budget,
                        finder=finder,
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

    # --- background translation (the app): goes on when the screen changes ---

    async def run_translation(job: TranslationJob) -> None:
        client = ollama()
        with jobs.job("translation"), open_db() as conn:
            chapter = db.get_chapter(conn, job.chapter_id)
            if chapter is None:
                raise RuntimeError("the chapter was deleted")
            finder = make_finder(conn, settings, chapter.project_id, transport=transport)
            async for ev in pipeline.translate_chapter(
                conn,
                client,
                job.chapter_id,
                retranslate=job.retranslate,
                context_budget=settings.context_budget,
                finder=finder,
            ):
                job.feed(ev)
            after = await after_chapter(conn, client, job.chapter_id, extract=True, summarize=True)
            if after.ran:
                job.memory = {
                    "suggestions": len(after.extract.stored) if after.extract else 0,
                    "summary": after.summary is not None,
                }

    translations = TranslationQueue(run_translation)

    @app.post("/chapters/{chapter_id}/translation", status_code=202)
    async def start_translation(chapter_id: int, retranslate: bool = False) -> dict:
        """Queue the chapter's translation in the engine and return at once; follow it
        with GET /translations. The pending and failed segments (all with retranslate)."""
        with open_db() as conn:
            chapter = db.get_chapter(conn, chapter_id)
            if chapter is None:
                raise HTTPException(404, f"chapter {chapter_id} not found")
            todo = {
                s.position
                for s in db.list_segments(conn, chapter_id)
                if retranslate or s.status in ("pending", "failed")
            }
        try:
            await ollama().check()
        except OllamaError as exc:
            raise HTTPException(503, str(exc)) from exc
        job = TranslationJob(
            chapter_id=chapter_id,
            project_id=chapter.project_id,
            chapter_title=chapter.title,
            retranslate=retranslate,
            total=len(todo),
            remaining=todo,
        )
        return translations.add(job).to_dict()

    @app.get("/translations")
    async def list_translations() -> list[dict]:
        """Queued, running and recently finished chapter translations."""
        return [j.to_dict() for j in translations.list()]

    @app.delete("/chapters/{chapter_id}/translation", status_code=204)
    async def stop_translation(chapter_id: int) -> None:
        """Stop it (segments already translated stay), or take it out of the queue."""
        if await translations.cancel(chapter_id) is None:
            raise HTTPException(404, f"no translation of chapter {chapter_id}")

    pulls = PullManager(ollama)

    async def ollama_running() -> bool:
        try:
            await ollama().list_tags()
        except (OllamaError, httpx.HTTPError):
            return False
        return True

    ollama_installer = installer or OllamaInstaller(ollama_running)
    learner = Learner(open_db, settings, transport)
    register_memory_routes(app, open_db, ollama, settings)
    register_segment_routes(app, open_db, ollama, settings, learner, jobs)
    register_learning_routes(app, open_db, settings, learner)
    register_align_routes(app, open_db, learner)
    register_export_routes(app, open_db)
    register_system_routes(app, settings, ollama, pulls, jobs, ollama_installer)
    return app
