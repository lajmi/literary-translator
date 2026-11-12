"""Multi-file import (TXT, DOCX, images), natural ordering, page sources."""

import base64
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from test_png import make_png, random_rows

from engine import cli, db
from engine.api import create_app
from engine.config import Settings
from engine.fileio.png import PngInfo
from engine.importing import FileText, ImportItem, combine_texts, join_pages, natural_key


class FakeVision:
    """Mock Ollama answering every vision request with a numbered page text."""

    def __init__(self):
        self.images: list[bytes] = []

    def handler(self, request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "gemma3:12b"}]})
        msg = json.loads(request.content)["messages"][-1]
        self.images.append(base64.b64decode(msg["images"][0]))
        text = f"Scanned text number {len(self.images)}, read by the vision model."
        line = {"message": {"content": text}, "done": True}
        return httpx.Response(200, content=(json.dumps(line) + "\n").encode())

    @property
    def transport(self):
        return httpx.MockTransport(self.handler)


@pytest.fixture
def env(tmp_path):
    dbp = tmp_path / "i.db"
    conn = db.connect(dbp)
    pid = db.create_project(conn, "P").id
    conn.close()
    vision = FakeVision()
    with TestClient(create_app(Settings(db_path=dbp), transport=vision.transport)) as c:
        yield c, vision, pid, dbp, tmp_path


def run_import(c, pid, **body):
    r = c.post(f"/projects/{pid}/chapters/import", json=body)
    assert r.status_code == 200, r.text
    return [json.loads(line) for line in r.text.splitlines()]


def test_natural_key():
    names = ["ch10.txt", "Ch2.txt", "ch1.txt", "ch1b.txt"]
    assert sorted(names, key=natural_key) == ["ch1.txt", "ch1b.txt", "Ch2.txt", "ch10.txt"]


def test_join_pages():
    assert join_pages(["He walked to", "the door and left.", "", "New page."]) == (
        "He walked to the door and left.\n\nNew page."
    )


def test_chapter_per_file_in_natural_order(env):
    c, _, pid, _, tmp = env
    for name in ("part10.txt", "part2.txt", "part1.txt"):
        (tmp / name).write_text(f"Text of {name}.", encoding="utf-8")
    events = run_import(
        c, pid, paths=[str(tmp / n) for n in ("part10.txt", "part2.txt", "part1.txt")]
    )
    assert [e["name"] for e in events if e["event"] == "file"] == [
        "part1.txt",
        "part2.txt",
        "part10.txt",
    ]
    assert events[-1]["event"] == "done" and len(events[-1]["chapters"]) == 3
    rows = c.get(f"/projects/{pid}/chapters").json()
    assert [(r["title"], r["source_type"]) for r in rows] == [
        ("part1", "txt"), ("part2", "txt"), ("part10", "txt")
    ]  # fmt: skip


def test_one_chapter_from_several_files(env):
    c, _, pid, _, tmp = env
    (tmp / "b.txt").write_text("Second file.", encoding="utf-8")
    (tmp / "a.txt").write_text("First file.", encoding="utf-8")
    info = PngInfo(30, 20, 8, 2, 0)
    png = make_png(info, random_rows(info), [0] * 20)
    events = run_import(
        c, pid,
        paths=[str(tmp / "b.txt"), str(tmp / "a.txt")],
        images=[{"name": "c.jpg", "png_base64": base64.b64encode(png).decode()}],
        mode="one_chapter", title="الفصل 7",
    )  # fmt: skip
    (chapter,) = events[-1]["chapters"]
    assert chapter["title"] == "الفصل 7"
    segs = c.get(f"/chapters/{chapter['id']}").json()["segments"]
    assert [s["source_text"] for s in segs] == [
        "First file.", "Second file.", "Scanned text number 1, read by the vision model."
    ]  # fmt: skip
    row = c.get(f"/projects/{pid}/chapters").json()[0]
    assert (row["source_type"], row["pages"]) == ("mixed", 3)
    pages = c.get(f"/chapters/{chapter['id']}/sources").json()
    assert [(p["original_name"], p["method"], p["has_image"]) for p in pages] == [
        ("a.txt", "text", False), ("b.txt", "text", False), ("c.jpg", "ocr", True)
    ]  # fmt: skip
    img = c.get(f"/chapters/{chapter['id']}/sources/3/image")
    assert img.status_code == 200 and img.content == png
    assert c.get(f"/chapters/{chapter['id']}/sources/1/image").status_code == 404


def test_import_errors(env):
    c, _, pid, _, tmp = env
    (tmp / "ok.txt").write_text("Fine.", encoding="utf-8")
    (tmp / "bad.docx").write_bytes(b"not really a docx")
    (tmp / "book.pdf").write_bytes(b"%PDF-1.4")
    for unsupported in ("x.epub", "book.pdf"):
        r = c.post(f"/projects/{pid}/chapters/import", json={"paths": [str(tmp / unsupported)]})
        assert r.status_code == 415
    r = c.post(f"/projects/{pid}/chapters/import", json={"paths": [str(tmp / "missing.txt")]})
    assert r.status_code == 400
    assert c.post(f"/projects/{pid}/chapters/import", json={}).status_code == 422
    # a broken file is reported and the others are still imported
    events = run_import(c, pid, paths=[str(tmp / "bad.docx"), str(tmp / "ok.txt")])
    assert [e["name"] for e in events if e["event"] == "error"] == ["bad.docx"]
    assert len(events[-1]["chapters"]) == 1


def test_cli_imports_several_files(tmp_path, capsys):
    dbp = str(tmp_path / "cli.db")
    conn = db.connect(dbp)
    db.create_project(conn, "P")
    conn.close()
    for name in ("b2.txt", "b10.txt"):
        (tmp_path / name).write_text(f"From {name}.", encoding="utf-8")
    files = [str(tmp_path / "b10.txt"), str(tmp_path / "b2.txt")]
    assert cli.main(["--db", dbp, "import", "1", *files, "--mode", "one_chapter"]) == 0
    assert "2 segments" in capsys.readouterr().out
    conn = db.connect(dbp)
    (ch,) = db.list_chapters(conn, 1)
    assert [s.source_text for s in db.list_segments(conn, ch.id)] == [
        "From b2.txt.",
        "From b10.txt.",
    ]
    conn.close()


def test_overlapping_screenshots_are_merged_without_duplicates():
    """Found in a real run: two scrolling screenshots of one chapter repeated the
    paragraph at their border."""
    top = (
        "Chapter 1\n\nA frail young man sat on a rusty bench.\n\n"
        "Giving the cup an intense look, he sighed."
    )
    bottom = 'Giving the cup an intense look, he sighed.\n\n"Tsk. What a rip-off."'
    note = "A typed note between the screenshots."
    files = [
        FileText(ImportItem("a.png", png=b"x"), top),
        FileText(ImportItem("b.png", png=b"x"), bottom),
        FileText(ImportItem("c.txt"), note),
    ]
    text = combine_texts(files)
    assert text.count("Giving the cup an intense look") == 1
    assert (
        text.index("rusty bench")
        < text.index("Giving")
        < text.index("Tsk")
        < text.index("typed note")
    )
