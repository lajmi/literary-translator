import asyncio
import json

import pytest
from conftest import SAMPLE, fake_ollama
from fastapi.testclient import TestClient

from engine import cli, db, pipeline
from engine.api import create_app
from engine.config import Settings
from engine.translator.ollama_client import OllamaClient
from engine.translator.postprocess import normalize_quotes
from engine.translator.segmenter import segment_chapter


def _chapter(conn):
    p = db.create_project(conn, "P")
    return db.create_chapter(conn, p.id, "C1", segment_chapter(SAMPLE))


async def _collect(conn, client, chapter_id, **kw):
    return [ev async for ev in pipeline.translate_chapter(conn, client, chapter_id, **kw)]


@pytest.mark.parametrize("merge", [False, True])
def test_pipeline_translates_and_saves(tmp_path, merge):
    conn = db.connect(tmp_path / "t.db")
    ch = _chapter(conn)
    client = OllamaClient(transport=fake_ollama(merge_batches=merge))
    events = asyncio.run(_collect(conn, client, ch.id))

    segs = db.list_segments(conn, ch.id)
    assert [s.machine_text for s in segs] == [
        normalize_quotes(f"AR({s.source_text})") for s in segs
    ]
    assert segs[1].machine_text.startswith("AR(«My dear Mr. Bennet,»")
    assert all(s.status == "machine_draft" for s in segs)
    assert events[0].event == "start" and events[0].total == 3
    assert any(e.event == "token" for e in events)
    groups = [e for e in events if e.event == "group"]
    assert all(g.fallback == merge for g in groups)
    done = events[-1]
    assert done.event == "done" and done.done == 3
    assert done.tokens_per_second == pytest.approx(20.0)

    # Second run: nothing pending.
    again = asyncio.run(_collect(conn, client, ch.id))
    assert again[0].total == 0
    # --retranslate redoes everything.
    redo = asyncio.run(_collect(conn, client, ch.id, retranslate=True))
    assert redo[0].total == 3


def test_api_flow(tmp_path, transport):
    src = tmp_path / "chapter1.txt"
    src.write_text(SAMPLE, encoding="utf-8")
    app = create_app(Settings(db_path=tmp_path / "api.db"), transport=transport)
    with TestClient(app) as c:
        assert c.get("/health").json()["status"] == "ok"

        pid = c.post("/projects", json={"title": "Pride and Prejudice"}).json()["id"]
        r = c.post("/chapters/import", json={"project_id": pid, "path": str(src)})
        assert r.status_code == 201, r.text
        chapter = r.json()
        assert chapter["title"] == "chapter1" and chapter["segment_count"] == 3

        r = c.post(f"/chapters/{chapter['id']}/translate")
        assert r.headers["content-type"].startswith("application/x-ndjson")
        events = [json.loads(line) for line in r.text.splitlines()]
        assert [e["event"] for e in events][-2:] == ["done", "memory"]

        detail = c.get(f"/chapters/{chapter['id']}").json()
        assert [s["status"] for s in detail["segments"]] == ["machine_draft"] * 3
        assert detail["segments"][1]["kind"] == "dialogue"


def test_api_errors(tmp_path, transport):
    app = create_app(Settings(db_path=tmp_path / "api.db"), transport=transport)
    with TestClient(app) as c:
        assert c.get("/chapters/99").status_code == 404
        assert c.post("/chapters/99/translate").status_code == 404
        r = c.post("/chapters/import", json={"project_id": 1, "path": str(tmp_path / "no.txt")})
        assert r.status_code == 400


def test_health_reports_missing_model(tmp_path):
    app = create_app(
        Settings(db_path=tmp_path / "x.db", model="qwen3:8b"),
        transport=fake_ollama(models=("other:1b",)),
    )
    with TestClient(app) as c:
        r = c.get("/health")
    assert r.status_code == 503
    assert r.json()["model_available"] is False
    assert "ollama pull qwen3:8b" in r.json()["detail"]


def test_cli_new_import_show(tmp_path, capsys):
    dbp = str(tmp_path / "cli.db")
    src = tmp_path / "ch.txt"
    src.write_text(SAMPLE, encoding="utf-8")
    assert cli.main(["--db", dbp, "new-project", "Pride and Prejudice"]) == 0
    assert cli.main(["--db", dbp, "import", "1", str(src)]) == 0
    assert "3 segments (1 dialogue, 2 narration)" in capsys.readouterr().out
    assert cli.main(["--db", dbp, "show", "1", "--width", "80"]) == 0
    out = capsys.readouterr().out
    assert "#1 dialogue · pending" in out
    assert cli.main(["--db", dbp, "import", "42", str(src)]) == 1


def test_import_uses_heading_as_title(tmp_path, capsys):
    dbp = str(tmp_path / "h.db")
    src = tmp_path / "Chapter1.txt"
    src.write_text("Chapter 1: Nightmare Begins\nA young man.\n\n“Hi.”", encoding="utf-8")
    cli.main(["--db", dbp, "new-project", "P"])
    assert cli.main(["--db", dbp, "import", "1", str(src)]) == 0
    out = capsys.readouterr().out
    assert "'Chapter 1: Nightmare Begins': 3 segments (1 dialogue, 1 narration, 1 heading)" in out
    conn = db.connect(dbp)
    assert db.list_segments(conn, 1)[0].kind == "heading"
    conn.close()
