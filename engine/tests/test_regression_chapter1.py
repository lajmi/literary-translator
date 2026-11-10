"""Regression: first real-chapter run (Chapter1, 91 segments).

What happened: a batch contained a "***" scene break; qwen3:8b dropped that
paragraph's marker, the batch fell back to per-paragraph mode, "***" alone came
back empty, and the exception aborted the whole chapter (36/91 saved).
"""

import asyncio

import pytest
from conftest import FakeOllama

from engine import db, pipeline
from engine.translator.ollama_client import OllamaClient
from engine.translator.segmenter import segment_chapter

CHAPTER = (
    "Chapter 1: Nightmare Begins\n"
    "A frail-looking young man with pale skin sat alone.\n\n"
    "After all, his life was coming to an end.\n\n"
    '"Uh, no."\n\n'
    '"A week ago?"\n\n'
    "***\n\n"
    "A few minutes later, Sunny was yawning.\n\n"
    '"What’s your name, kid?"\n\n'
    '"Sunless."\n\n'
    "* * *\n\n"
    "Everything became black."
)


def qwen_like(paras: list[str]) -> str:
    """Mimics the observed model: silently skips paragraphs without letters
    (their markers vanish, later ones are renumbered), and returns nothing when
    such a paragraph is sent alone."""
    kept = [p for p in paras if any(c.isalpha() for c in p)]
    if not kept:
        return ""
    return "\n\n".join(f"[[{n}]]\nAR({p})" for n, p in enumerate(kept, start=1))


@pytest.fixture
def chapter(tmp_path):
    conn = db.connect(tmp_path / "chapter1.db")
    project = db.create_project(conn, "Shadow Slave")
    ch = db.create_chapter(conn, project.id, "Chapter1", segment_chapter(CHAPTER))
    yield conn, ch.id
    conn.close()


def _translate(conn, chapter_id, fake):
    client = OllamaClient(transport=fake.transport)

    async def go():
        return [ev async for ev in pipeline.translate_chapter(conn, client, chapter_id)]

    return asyncio.run(go())


def test_scene_breaks_never_reach_model_and_chapter_completes(chapter):
    conn, chapter_id = chapter
    fake = FakeOllama(qwen_like)
    events = _translate(conn, chapter_id, fake)

    segs = db.list_segments(conn, chapter_id)
    assert len(segs) == 11
    assert segs[0].kind == "heading"
    assert all(s.status == "machine_draft" for s in segs)
    assert [s.machine_text for s in segs if s.source_text in ("***", "* * *")] == ["***", "* * *"]
    assert not any(p in ("***", "* * *") for req in fake.requests for p in req)
    assert not any(e.event == "group" and e.fallback for e in events)
    done = events[-1]
    assert (done.event, done.done, done.failed, done.total) == ("done", 11, 0, 11)


def test_original_failure_path_no_longer_aborts_chapter(chapter, monkeypatch):
    """Force "***" to be sent (as before the fix): it must fail alone, the rest must finish."""
    conn, chapter_id = chapter
    monkeypatch.setattr(pipeline, "is_translatable", lambda text: True)
    events = _translate(conn, chapter_id, FakeOllama(qwen_like))

    segs = {s.source_text: s for s in db.list_segments(conn, chapter_id)}
    for brk in ("***", "* * *"):
        assert segs[brk].status == "failed"
        assert segs[brk].error
    others = [s for s in segs.values() if s.source_text not in ("***", "* * *")]
    assert all(s.status == "machine_draft" and s.machine_text for s in others)
    # Last paragraph, after both breaks, was still translated.
    assert segs["Everything became black."].machine_text == "AR(Everything became black.)"
    assert any(e.event == "group" and e.fallback for e in events)
    done = events[-1]
    assert (done.event, done.done, done.failed) == ("done", 9, 2)
