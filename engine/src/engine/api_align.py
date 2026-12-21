"""A chapter added with the user's own translation, for learning (``engine.align``).

    POST /files/text                        {"path"}: a TXT/DOCX file's text (for the form)
    POST /projects/{pid}/chapters/parallel  {"title"?, "english", "arabic"}: 201, the chapter
    GET  /chapters/{id}/alignment           the user's paragraphs lined up with the segments
    POST /chapters/{id}/alignment           {"rows": [{"segment_id", "text"}]}: approve them

The app then queues the chapter's machine translation as usual; the alignment uses
the drafts as they arrive, and approving writes each text as the segment's approved
final text (a "user" revision), so draft → user text pairs feed the learning code.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException
from pydantic import BaseModel, Field

from engine import align, db
from engine.api_learning import Learner, run_soon
from engine.fileio.importer import UnsupportedFileError, is_png, load_chapter
from engine.translator.segmenter import segment_chapter, split_heading


class PathIn(BaseModel):
    path: str


class ParallelIn(BaseModel):
    title: str | None = None
    english: str = Field(min_length=1)
    arabic: str = Field(min_length=1)


class AlignedText(BaseModel):
    segment_id: int
    text: str


class AlignmentIn(BaseModel):
    rows: list[AlignedText]


def register_align_routes(
    app: FastAPI, open_db: Callable[[], AbstractContextManager], learner: Learner
) -> None:
    @app.post("/files/text")
    def file_text(data: PathIn) -> dict:
        """Text of a TXT or DOCX file picked in the app's file dialog."""
        try:
            if is_png(data.path):
                raise UnsupportedFileError("images can't be used here: choose a TXT or DOCX file")
            title, text = load_chapter(data.path)
        except FileNotFoundError as exc:
            raise HTTPException(400, str(exc)) from exc
        except UnsupportedFileError as exc:
            raise HTTPException(415, str(exc)) from exc
        return {"name": Path(data.path).name, "title": title, "text": text}

    @app.post("/projects/{project_id}/chapters/parallel", status_code=201)
    def create_parallel(project_id: int, data: ParallelIn) -> dict:
        segments = segment_chapter(data.english)
        refs = align.split_reference(data.arabic)
        if not segments or not refs:
            raise HTTPException(422, "both texts are needed")
        title = (data.title or "").strip() or split_heading(data.english)[0] or "فصل"
        with open_db() as conn:
            if db.get_project(conn, project_id) is None:
                raise HTTPException(404, f"project {project_id} not found")
            ch = db.create_chapter(conn, project_id, title, segments, "parallel")
            db.set_reference(conn, ch.id, data.arabic)
        return {
            "id": ch.id,
            "project_id": project_id,
            "position": ch.position,
            "title": ch.title,
            "segment_count": len(segments),
            "paragraphs": len(refs),
        }

    def chapter_and_reference(conn, chapter_id: int):
        chapter = db.get_chapter(conn, chapter_id)
        if chapter is None:
            raise HTTPException(404, f"chapter {chapter_id} not found")
        ref = db.get_reference(conn, chapter_id)
        if ref is None:
            raise HTTPException(404, "this chapter has no translation of yours")
        return chapter, ref

    @app.get("/chapters/{chapter_id}/alignment")
    def alignment(chapter_id: int) -> dict:
        with open_db() as conn:
            chapter, ref = chapter_and_reference(conn, chapter_id)
            segs = db.list_segments(conn, chapter_id)
        refs = align.split_reference(ref["text"])
        rows = align.align(
            [s.source_text for s in segs], [s.machine_text for s in segs], refs
        )  # fmt: skip
        return {
            "chapter_id": chapter_id,
            "project_id": chapter.project_id,
            "title": chapter.title,
            "applied_at": ref["applied_at"],
            "drafts": sum(1 for s in segs if s.machine_text),
            "paragraphs": len(refs),
            "rows": [
                {
                    "segment_id": s.id,
                    "position": s.position,
                    "kind": s.kind,
                    "source_text": s.source_text,
                    "machine_text": s.machine_text,
                    "final_text": s.final_text,
                    "status": s.status,
                    "parts": [refs[j] for j in row.refs],
                    "similarity": row.similarity,
                    "doubt": row.doubt,
                }
                for s, row in zip(segs, rows, strict=True)
            ],
        }

    @app.post("/chapters/{chapter_id}/alignment")
    def apply_alignment(chapter_id: int, data: AlignmentIn, background: BackgroundTasks) -> dict:
        """Approve the user's text of each row (empty rows are left as they are)."""
        with open_db() as conn:
            chapter, _ = chapter_and_reference(conn, chapter_id)
            ours = {s.id for s in db.list_segments(conn, chapter_id)}
            foreign = [r.segment_id for r in data.rows if r.segment_id not in ours]
            if foreign:
                raise HTTPException(422, f"segments not in this chapter: {foreign}")
            approved = 0
            for row in data.rows:
                text = " ".join(row.text.split())
                if text:
                    db.save_final_text(conn, row.segment_id, text, "approved")
                    approved += 1
            db.mark_reference_applied(conn, chapter_id)
        if approved:
            background.add_task(run_soon, learner, chapter.project_id)
        return {"approved": approved, "skipped": len(ours) - approved}
