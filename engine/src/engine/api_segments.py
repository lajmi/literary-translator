"""REST endpoints for the desktop editor and dashboard, registered by ``api.create_app``.

    GET    /projects                       projects with progress and status
    GET    /projects/{id}/progress         per-chapter segment counts, last edit
    GET    /continue                       the most recently edited chapter
    PATCH  /segments/{id}                  {"final_text"?, "status"?}
    POST   /segments/{id}/translate        re-translate this segment with memory
    DELETE /segments/{id}                  remove a segment, renumber, "deleted" revision
    POST   /chapters/{id}/segments         insert {"source_text", "after_segment_id" (null:
                                            top), "final_text"?}
    DELETE /chapters/{id}                  move a chapter to the trash (history kept)
    POST   /chapters/{id}/restore          take it out of the trash
    POST   /segments/{id}/restore          undo a segment delete
    GET    /projects/{id}/chapters         chapter table; GET /projects/{id}/trash
    GET    /chapters/{id}/sources[/{n}/image]  pages a chapter was imported from
    GET    /segments/{id}/revisions        edit history (user and model)
    GET    /segments/{id}/context          names/terms found, style rules, suggestions
    GET    /chapters/{id}/image            original image of a screenshot chapter

Every change of a segment's text writes a revision (before, after, source
user|model, model name, created_at): it is the training data for Phase 5.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import BackgroundTasks, FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from engine import db, pipeline
from engine.api_learning import Learner, run_soon
from engine.config import LiveSettings
from engine.importing import images_dir
from engine.jobs import Jobs
from engine.memory import store
from engine.memory.context import find_matches, load_memory
from engine.memory.examples import make_finder
from engine.memory.matching import count_name, count_term
from engine.translator.ollama_client import OllamaClient, OllamaError
from engine.translator.segmenter import Segment

ACTIVE_DAYS = 14  # a project with an edit in the last N days is "active"
EditableStatus = Literal["machine_draft", "edited", "approved"]


class SegmentOut(BaseModel):
    id: int
    chapter_id: int
    position: int
    kind: str
    source_text: str
    machine_text: str | None
    final_text: str | None
    status: str
    error: str | None = None
    glossary_warning: list[str] | None = None  # approved names/terms missing
    gender_warning: list[str] | None = None  # characters with a wrong-gender form


def segment_out(seg: db.Segment) -> SegmentOut:
    return SegmentOut(**vars(seg))


class SegmentIn(BaseModel):
    """A new segment after ``after_segment_id`` (null: at the top of the chapter);
    with ``final_text`` it starts as the user's own translation."""

    source_text: str = Field(min_length=1)
    after_segment_id: int | None = None
    final_text: str | None = None


class SegmentPatch(BaseModel):
    final_text: str | None = None
    status: EditableStatus | None = None


def project_status(progress: list[db.ChapterProgress], last_edit: db.LastEdit | None) -> str:
    """ "new" (nothing translated yet), "active" (edited recently) or "paused"."""
    translated = sum(
        ch.total - ch.counts.get("pending", 0) - ch.counts.get("failed", 0) for ch in progress
    )
    if not translated and last_edit is None:
        return "new"
    if last_edit is not None:
        at = datetime.fromisoformat(last_edit.at).replace(tzinfo=UTC)
        if datetime.now(UTC) - at <= timedelta(days=ACTIVE_DAYS):
            return "active"
    return "paused" if last_edit is not None else "active"


class ProjectPatch(BaseModel):
    title: str | None = Field(None, min_length=1)
    original_title: str | None = None
    author: str | None = None


def register_segment_routes(
    app: FastAPI,
    open_db: Callable[[], AbstractContextManager],
    ollama: Callable[[], OllamaClient],
    settings: LiveSettings,
    learner: Learner,
    jobs: Jobs,
) -> None:
    def segment_or_404(conn, segment_id: int) -> db.Segment:
        seg = db.get_segment(conn, segment_id)
        if seg is None:
            raise HTTPException(404, f"segment {segment_id} not found")
        return seg

    def progress_json(conn, project: db.Project) -> dict:
        chapters = db.project_progress(conn, project.id)
        last = db.last_user_edit(conn, project.id)
        return {
            "id": project.id,
            "title": project.title,
            "original_title": project.original_title,
            "author": project.author,
            "created_at": project.created_at,
            "chapters_total": len(chapters),
            "chapters_approved": sum(ch.approved for ch in chapters),
            "segments_total": sum(ch.total for ch in chapters),
            "segments_approved": sum(ch.counts.get("approved", 0) for ch in chapters),
            "status": project_status(chapters, last),
            "last_edit": vars(last) if last else None,
            "chapters": [
                {
                    "id": ch.id,
                    "position": ch.position,
                    "title": ch.title,
                    "total": ch.total,
                    "counts": ch.counts,
                    "approved": ch.approved,
                    "has_image": ch.has_image,
                    "created_at": ch.created_at,
                }
                for ch in chapters
            ],
        }

    @app.get("/projects")
    def list_projects() -> list[dict]:
        with open_db() as conn:
            return [progress_json(conn, p) for p in db.list_projects(conn)]

    @app.get("/projects/{project_id}/progress")
    def project_progress(project_id: int) -> dict:
        with open_db() as conn:
            project = db.get_project(conn, project_id)
            if project is None:
                raise HTTPException(404, f"project {project_id} not found")
            return progress_json(conn, project)

    @app.get("/continue")
    def continue_where_left() -> dict | None:
        """The chapter of the most recent human edit, with its counts."""
        with open_db() as conn:
            last = db.last_user_edit(conn)
            if last is None:
                return None
            project = db.get_project(conn, last.project_id)
            chapter = next(
                ch for ch in db.project_progress(conn, last.project_id) if ch.id == last.chapter_id
            )
        return {
            **vars(last),
            "project_title": project.title if project else "",
            "original_title": project.original_title if project else "",
            "author": project.author if project else "",
            "chapter_position": chapter.position,
            "segments_total": chapter.total,
            "segments_approved": chapter.counts.get("approved", 0),
        }

    @app.patch("/segments/{segment_id}")
    def patch_segment(
        segment_id: int, data: SegmentPatch, background: BackgroundTasks
    ) -> SegmentOut:
        """Edit the text (status becomes "edited" unless given) and/or the status.
        Approving starts the learning upkeep (embedding, learned suggestions)."""
        if data.final_text is None and data.status is None:
            raise HTTPException(422, "give final_text and/or status")
        with open_db() as conn:
            segment_or_404(conn, segment_id)
            if data.final_text is not None:
                db.save_final_text(conn, segment_id, data.final_text, data.status or "edited")
            else:
                db.set_status(conn, segment_id, data.status)  # type: ignore[arg-type]
            seg = segment_or_404(conn, segment_id)
            if seg.status == "approved":
                chapter = db.get_chapter(conn, seg.chapter_id)
                if chapter is not None:
                    background.add_task(run_soon, learner, chapter.project_id)
            return segment_out(seg)

    @app.post("/segments/{segment_id}/translate")
    async def retranslate_segment(segment_id: int) -> SegmentOut:
        """Re-translate one segment with the novel memory; replaces the displayed text
        (the previous text stays in the revisions)."""
        with jobs.job("translation"):
            return await _retranslate(segment_id)

    async def _retranslate(segment_id: int) -> SegmentOut:
        client = ollama()
        with open_db() as conn:
            seg = segment_or_404(conn, segment_id)
            chapter = db.get_chapter(conn, seg.chapter_id)
            prev = db.previous_chapter(conn, seg.chapter_id)
            memory = load_memory(conn, chapter.project_id, prev.id if prev else None)
            finder = make_finder(conn, settings, chapter.project_id, transport=learner.transport)
            try:
                await client.check()
                events = [
                    ev
                    async for ev in pipeline.translate_segments(
                        client,
                        [Segment(seg.position, seg.source_text, seg.kind)],  # type: ignore[arg-type]
                        memory=memory,
                        context_budget=settings.context_budget,
                        surroundings=pipeline.db_surroundings(conn, seg.chapter_id),
                        examples=pipeline.chapter_examples(finder, {seg.position: seg.id}),
                    )
                ]
            except OllamaError as exc:
                raise HTTPException(503, str(exc)) from exc
            failed = next((e for e in events if e.event == "failed"), None)
            if failed:
                raise HTTPException(502, f"translation failed: {failed.error}")
            result = next(e for e in events if e.event == "segment")
            db.replace_with_machine_text(
                conn, segment_id, result.text, client.model, result.warnings, result.gender
            )
            return segment_out(segment_or_404(conn, segment_id))

    @app.delete("/chapters/{chapter_id}", status_code=204)
    def delete_chapter(chapter_id: int) -> Response:
        """Hide the chapter (soft delete; its history is kept for Phase 5)."""
        with open_db() as conn:
            try:
                db.delete_chapter(conn, chapter_id)
            except KeyError as exc:
                raise HTTPException(404, f"chapter {chapter_id} not found") from exc
        return Response(status_code=204)

    @app.post("/chapters/{chapter_id}/segments", status_code=201)
    def add_segment(chapter_id: int, data: SegmentIn) -> SegmentOut:
        with open_db() as conn:
            if db.get_chapter(conn, chapter_id) is None:
                raise HTTPException(404, f"chapter {chapter_id} not found")
            try:
                seg = db.insert_segment(
                    conn, chapter_id, data.source_text, data.after_segment_id, data.final_text
                )
            except KeyError as exc:
                raise HTTPException(422, str(exc.args[0])) from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            return segment_out(seg)

    @app.delete("/segments/{segment_id}", status_code=204)
    def delete_segment(segment_id: int) -> Response:
        """Remove the segment and renumber the chapter; a "deleted" revision keeps its
        source and translation (undo: POST /segments/{id}/restore)."""
        with open_db() as conn:
            try:
                db.delete_segment(conn, segment_id)
            except KeyError as exc:
                raise HTTPException(404, f"segment {segment_id} not found") from exc
        return Response(status_code=204)

    @app.post("/segments/{segment_id}/restore")
    def restore_segment(segment_id: int) -> SegmentOut:
        with open_db() as conn:
            try:
                return segment_out(db.restore_segment(conn, segment_id))
            except KeyError as exc:
                raise HTTPException(404, f"no deleted segment {segment_id}") from exc

    @app.get("/projects/{project_id}/chapters")
    def chapter_table(project_id: int) -> list[dict]:
        """The project's chapters in order: number, title, source type, pages,
        segment counts by status, created_at, updated_at (deleted ones excluded)."""
        with open_db() as conn:
            if db.get_project(conn, project_id) is None:
                raise HTTPException(404, f"project {project_id} not found")
            return [vars(r) for r in db.list_chapter_rows(conn, project_id)]

    @app.get("/projects/trash")
    def deleted_projects() -> list[dict]:
        """Projects in the trash (restorable for 30 days), most recent first."""
        with open_db() as conn:
            return [vars(t) for t in db.list_deleted_projects(conn)]

    @app.patch("/projects/{project_id}")
    def edit_project(project_id: int, data: ProjectPatch) -> dict:
        with open_db() as conn:
            try:
                db.update_project(conn, project_id, **data.model_dump())
            except KeyError as exc:
                raise HTTPException(404, str(exc.args[0])) from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            return progress_json(conn, db.get_project(conn, project_id))

    @app.delete("/projects/{project_id}", status_code=204)
    def delete_project(project_id: int) -> None:
        """Move the project and its chapters to the trash (undo: restore)."""
        with open_db() as conn:
            try:
                db.delete_project(conn, project_id)
            except KeyError as exc:
                raise HTTPException(404, str(exc.args[0])) from exc

    @app.post("/projects/{project_id}/restore")
    def restore_project(project_id: int) -> dict:
        with open_db() as conn:
            try:
                project = db.restore_project(conn, project_id)
            except KeyError as exc:
                raise HTTPException(404, str(exc.args[0])) from exc
            return progress_json(conn, project)

    @app.get("/projects/{project_id}/trash")
    def trash(project_id: int) -> list[dict]:
        with open_db() as conn:
            if db.get_project(conn, project_id) is None:
                raise HTTPException(404, f"project {project_id} not found")
            return [vars(t) for t in db.list_trash(conn, project_id)]

    @app.post("/chapters/{chapter_id}/restore")
    def restore_chapter(chapter_id: int) -> dict:
        with open_db() as conn:
            try:
                ch = db.restore_chapter(conn, chapter_id)
            except KeyError as exc:
                raise HTTPException(404, str(exc.args[0])) from exc
        return vars(ch)

    @app.get("/chapters/{chapter_id}/sources")
    def sources(chapter_id: int) -> list[dict]:
        """Pages the chapter was imported from (has_image: an original page can be shown)."""
        with open_db() as conn:
            if db.get_chapter(conn, chapter_id) is None:
                raise HTTPException(404, f"chapter {chapter_id} not found")
            return [
                {
                    "page_no": p.page_no,
                    "original_name": p.original_name,
                    "method": p.method,
                    "has_image": p.file_name is not None,
                }
                for p in db.chapter_sources(conn, chapter_id)
            ]

    @app.get("/chapters/{chapter_id}/sources/{page_no}/image")
    def source_image(chapter_id: int, page_no: int) -> FileResponse:
        with open_db() as conn:
            if db.get_chapter(conn, chapter_id) is None:
                raise HTTPException(404, f"chapter {chapter_id} not found")
            page = next(
                (p for p in db.chapter_sources(conn, chapter_id) if p.page_no == page_no), None
            )
        path = images_dir(settings) / page.file_name if page and page.file_name else None
        if path is None or not path.is_file():
            raise HTTPException(404, "no image for this page")
        return FileResponse(path, media_type="image/png")

    @app.get("/segments/{segment_id}/revisions")
    def segment_revisions(segment_id: int) -> list[dict]:
        with open_db() as conn:
            segment_or_404(conn, segment_id)
            return [vars(r) for r in db.list_revisions(conn, segment_id)]

    @app.get("/segments/{segment_id}/context")
    def segment_context(segment_id: int) -> dict:
        """What the memory knows about this segment: approved characters/terms found
        in its source (with their Arabic forms, for highlighting), the style rules
        applied, and pending suggestions that occur in it."""
        with open_db() as conn:
            seg = segment_or_404(conn, segment_id)
            project_id = db.get_chapter(conn, seg.chapter_id).project_id
            memory = load_memory(conn, project_id)
            suggested_chars = store.list_entries(conn, "characters", project_id, "suggested")
            suggested_terms = store.list_entries(conn, "glossary", project_id, "suggested")
        matches = find_matches(memory, [seg.source_text])
        entries = [
            {
                "type": "character",
                "id": h.character.id,
                "en": h.character.name_en,
                "ar": h.character.name_ar,
                "gender": h.character.gender,
                "forms": [{"en": en, "ar": ar} for en, ar in h.forms],
                "description": h.character.description,
            }
            for h in matches.characters
        ] + [
            {
                "type": "term",
                "id": h.term.id,
                "en": h.term.term_en,
                "ar": h.term.term_ar,
                "category": h.term.category,
                "forms": [{"en": h.term.term_en, "ar": ar} for ar in h.term.arabic_forms()],
            }
            for h in matches.terms
        ]
        suggestions = [
            {
                "sid": f"c{c.id}",
                "type": "character",
                "en": c.name_en,
                "ar": c.name_ar,
                "gender": c.gender,
            }
            for c in suggested_chars
            if count_name(c.name_en, [seg.source_text])
        ] + [
            {"sid": f"g{t.id}", "type": t.category, "en": t.term_en, "ar": t.term_ar}
            for t in suggested_terms
            if count_term(t.term_en, t.case_sensitive, [seg.source_text])
        ]
        return {
            "segment_id": segment_id,
            "entries": entries,
            "style_rules": list(memory.style_rules),
            "suggestions": suggestions,
        }

    @app.get("/chapters/{chapter_id}/image")
    def chapter_image(chapter_id: int) -> FileResponse:
        with open_db() as conn:
            name = db.chapter_image(conn, chapter_id)
        path = images_dir(settings) / name if name else None
        if path is None or not path.is_file():
            raise HTTPException(404, "this chapter has no original image")
        return FileResponse(path, media_type="image/png")
