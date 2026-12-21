"""Background chapter translation: a queue in the engine, independent of the screen."""

import asyncio
import time

import httpx
import pytest
from conftest import SAMPLE
from fastapi.testclient import TestClient

from engine import db
from engine.api import create_app
from engine.config import Settings
from engine.pipeline import Progress
from engine.translation_jobs import TranslationJob, TranslationQueue
from engine.translator.segmenter import segment_chapter


def job(chapter_id, positions=(0, 1)):
    return TranslationJob(
        chapter_id, 1, f"C{chapter_id}", total=len(positions), remaining=set(positions)
    )


class Runner:
    """Each job waits for ``release`` (or fails / runs forever when asked)."""

    def __init__(self):
        self.order = []
        self.release = {}
        self.fail = set()

    async def __call__(self, j):
        self.order.append(j.chapter_id)
        j.feed(Progress("start", total=2))
        j.feed(Progress("segment", done=1, total=2, position=0))
        gate = self.release.setdefault(j.chapter_id, asyncio.Event())
        await gate.wait()
        if j.chapter_id in self.fail:
            raise RuntimeError("Ollama is not running")
        j.feed(Progress("segment", done=2, total=2, position=1))


async def settle():
    for _ in range(20):
        await asyncio.sleep(0)


def test_one_chapter_at_a_time_in_order():
    async def go():
        runner = Runner()
        q = TranslationQueue(runner)
        a, b = q.add(job(1)), q.add(job(2))
        assert q.add(job(1)) is a  # already queued: the same job
        await settle()
        assert (a.state, b.state, a.done, a.remaining) == ("running", "queued", 1, {1})
        runner.release[1].set()
        await settle()
        assert (a.state, a.done, a.remaining, a.finished_at is not None) == ("done", 2, set(), True)
        assert b.state == "running"
        runner.release.setdefault(2, asyncio.Event()).set()
        await settle()
        assert b.state == "done" and runner.order == [1, 2]
        again = q.add(job(1))  # a finished chapter can be translated again
        assert again is not a and [j.chapter_id for j in q.list()] == [2, 1]
        await q.close()

    asyncio.run(go())


def test_stop_a_running_job_then_the_next_one_runs():
    async def go():
        runner = Runner()
        q = TranslationQueue(runner)
        a, b, c = q.add(job(1)), q.add(job(2)), q.add(job(3))
        await settle()
        await q.cancel(3)  # still queued: just leaves the queue
        assert c.state == "cancelled"
        await q.cancel(1)  # running
        assert (a.state, a.done, a.remaining) == ("cancelled", 1, set())
        await settle()
        assert b.state == "running" and runner.order == [1, 2]
        await q.cancel(3)  # finished: cleared from the list
        assert [j.chapter_id for j in q.list()] == [1, 2]
        assert await q.cancel(99) is None
        await q.close()

    asyncio.run(go())


def test_a_failure_is_reported_and_the_queue_goes_on():
    async def go():
        runner = Runner()
        runner.fail.add(1)
        q = TranslationQueue(runner)
        a, b = q.add(job(1)), q.add(job(2))
        await settle()
        runner.release[1].set()
        await settle()
        assert (a.state, a.error) == ("failed", "Ollama is not running")
        assert b.state == "running"
        await q.close()

    asyncio.run(go())


def test_closing_the_engine_stops_the_running_job():
    async def go():
        q = TranslationQueue(Runner())
        a, b = q.add(job(1)), q.add(job(2))
        await settle()
        await asyncio.wait_for(q.close(), 1)  # never hangs
        assert (a.state, b.state) == ("cancelled", "cancelled")

    asyncio.run(go())


# --- API ------------------------------------------------------------------------------------


@pytest.fixture
def app(tmp_path, transport):
    path = tmp_path / "lib.db"
    with db.connect(path) as conn:
        pid = db.create_project(conn, "P").id
        chapter = db.create_chapter(conn, pid, "C1", segment_chapter(SAMPLE)).id
    with TestClient(create_app(Settings(db_path=path), transport=transport)) as client:
        yield client, chapter


def wait_until_finished(client, chapter):
    for _ in range(300):
        (j,) = [j for j in client.get("/translations").json() if j["chapter_id"] == chapter]
        if j["state"] not in ("queued", "running"):
            return j
        time.sleep(0.01)
    raise AssertionError(j)


def test_api_translates_in_the_background(app):
    client, chapter = app
    r = client.post(f"/chapters/{chapter}/translation")
    assert r.status_code == 202
    started = r.json()
    assert (started["chapter_title"], started["total"], started["remaining"]) == (
        "C1",
        3,
        [0, 1, 2],
    )
    j = wait_until_finished(client, chapter)
    assert (j["state"], j["done"], j["failed"], j["remaining"], j["error"]) == (
        "done",
        3,
        0,
        [],
        None,
    )
    assert j["memory"] is not None  # suggestions and summary ran after the chapter
    segments = client.get(f"/chapters/{chapter}").json()["segments"]
    assert [s["status"] for s in segments] == ["machine_draft"] * 3
    # nothing left: an empty run; retranslate: everything again
    assert client.post(f"/chapters/{chapter}/translation").json()["total"] == 0
    wait_until_finished(client, chapter)
    assert (
        client.post(f"/chapters/{chapter}/translation", params={"retranslate": True}).json()[
            "total"
        ]
        == 3
    )
    wait_until_finished(client, chapter)
    assert client.delete(f"/chapters/{chapter}/translation").status_code == 204  # clear it
    assert client.get("/translations").json() == []


def test_api_errors(app):
    client, _chapter = app
    assert client.post("/chapters/999/translation").status_code == 404
    assert client.delete("/chapters/999/translation").status_code == 404


def test_api_refuses_without_ollama(tmp_path):
    def down(request):
        raise httpx.ConnectError("refused", request=request)

    path = tmp_path / "lib.db"
    with db.connect(path) as conn:
        pid = db.create_project(conn, "P").id
        chapter = db.create_chapter(conn, pid, "C1", segment_chapter(SAMPLE)).id
    app = create_app(Settings(db_path=path), transport=httpx.MockTransport(down))
    with TestClient(app) as client:
        assert client.post(f"/chapters/{chapter}/translation").status_code == 503
        assert client.get("/translations").json() == []
