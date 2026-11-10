"""Pipeline robustness: pass-through segments, per-segment failures, incremental saves."""

import asyncio

import httpx
import pytest
from conftest import FakeOllama, marked_reply

from engine import db, pipeline
from engine.translator.ollama_client import OllamaClient, OllamaError, OllamaNotRunningError
from engine.translator.segmenter import is_translatable, segment_chapter


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "r.db")
    yield c
    c.close()


def _chapter(conn, text: str) -> int:
    p = db.create_project(conn, "P")
    return db.create_chapter(conn, p.id, "C", segment_chapter(text)).id


def _run(conn, fake: FakeOllama, chapter_id: int, **kw) -> list[pipeline.Progress]:
    client = OllamaClient(transport=fake.transport)

    async def go():
        return [ev async for ev in pipeline.translate_chapter(conn, client, chapter_id, **kw)]

    return asyncio.run(go())


@pytest.mark.parametrize("text", ["***", "* * *", "---", "~ ~ ~", "#", "…", "1.", "— * —"])
def test_not_translatable(text):
    assert not is_translatable(text)


@pytest.mark.parametrize("text", ["A.", "Oh!", "‘What?’", "مرحبا", "[Aspirant!]"])
def test_translatable(text):
    assert is_translatable(text)


def test_scene_breaks_are_copied_never_sent(conn):
    ch = _chapter(conn, "Before.\n\n***\n\nMiddle.\n\n* * *\n\n---\n\nAfter.")
    fake = FakeOllama()
    events = _run(conn, fake, ch)

    sent = [p for req in fake.requests for p in req]
    assert sent == ["Before.", "Middle.", "After."]
    segs = db.list_segments(conn, ch)
    assert [s.machine_text for s in segs] == [
        "AR(Before.)",
        "***",
        "AR(Middle.)",
        "* * *",
        "---",
        "AR(After.)",
    ]
    assert all(s.status == "machine_draft" for s in segs)
    skipped = [e.position for e in events if e.event == "segment" and e.skipped]
    assert skipped == [1, 3, 4]
    assert events[-1].done == 6 and events[-1].failed == 0


def test_failing_segment_is_isolated_and_run_continues(conn):
    def reply(paras):
        if any("BAD" in p for p in paras) and len(paras) == 1:
            return ""  # model returns nothing for this paragraph, even alone
        return marked_reply([p for p in paras if "BAD" not in p])  # drops its marker in batches

    ch = _chapter(conn, "One.\n\nBAD two.\n\nThree.\n\nFour.")
    fake = FakeOllama(reply)
    events = _run(conn, fake, ch)

    segs = db.list_segments(conn, ch)
    assert [s.status for s in segs] == ["machine_draft", "failed", "machine_draft", "machine_draft"]
    assert segs[1].machine_text is None
    assert "empty" in segs[1].error
    assert [s.machine_text for s in segs if s.status == "machine_draft"] == [
        "AR(One.)",
        "AR(Three.)",
        "AR(Four.)",
    ]
    failed = [e for e in events if e.event == "failed"]
    assert [(e.position, e.failed) for e in failed] == [(1, 1)]
    assert events[-1].event == "done"
    assert (events[-1].done, events[-1].failed, events[-1].total) == (3, 1, 4)
    assert any(e.event == "group" and e.fallback for e in events)

    # Next run retries only the failed segment; once the model behaves, it recovers.
    fake2 = FakeOllama()
    _run(conn, fake2, ch)
    assert fake2.requests == [["BAD two."]]
    seg = db.get_segment(conn, segs[1].id)
    assert (seg.status, seg.machine_text, seg.error) == ("machine_draft", "AR(BAD two.)", None)


def test_work_is_saved_before_ollama_dies(conn):
    ch = _chapter(conn, "One.\n\nTwo.\n\nThree.")
    fake = FakeOllama(fail_on_request=2)
    with pytest.raises(OllamaNotRunningError):
        _run(conn, fake, ch, batch_size=1)
    assert [s.status for s in db.list_segments(conn, ch)] == ["machine_draft", "pending", "pending"]


def test_each_segment_saved_as_soon_as_parsed(conn):
    """When a 'segment' event reaches the caller, it is already committed."""
    ch = _chapter(conn, "One.\n\nTwo.\n\nThree.")
    client = OllamaClient(transport=FakeOllama().transport)
    other = db.connect(conn.execute("PRAGMA database_list").fetchone()[2])  # second connection

    async def go():
        async for ev in pipeline.translate_chapter(conn, client, ch):
            if ev.event == "segment":
                row = other.execute(
                    "SELECT status FROM segments WHERE chapter_id = ? AND position = ?",
                    (ch, ev.position),
                ).fetchone()
                assert row["status"] == "machine_draft"

    asyncio.run(go())
    other.close()


def test_read_timeout_is_not_reported_as_ollama_down():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    client = OllamaClient(transport=httpx.MockTransport(handler))
    with pytest.raises(OllamaError) as info:
        asyncio.run(client.chat([]))
    assert not isinstance(info.value, OllamaNotRunningError)


def test_quotes_normalized_before_saving(conn):
    ch = _chapter(conn, '"Hi," he said.\n\nShe nodded.')
    fake = FakeOllama(
        lambda paras: "\n\n".join(
            f'[[{n}]]\n"{p}"' if p.startswith('"') else f"[[{n}]]\n{p}"
            for n, p in enumerate(paras, start=1)
        )
    )
    _run(conn, fake, ch)
    texts = [s.machine_text for s in db.list_segments(conn, ch)]
    assert texts[0].startswith("«") and '"' not in texts[0]
