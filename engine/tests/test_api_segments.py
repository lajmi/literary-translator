"""Desktop-UI endpoints: segment edits (with revisions), re-translation, context,
progress, images, CORS."""

import base64

import pytest
from conftest import FakeOllama, marked_reply
from fastapi.testclient import TestClient
from test_png import make_png, random_rows

from engine import db
from engine.api import TAURI_ORIGINS, create_app
from engine.config import Settings
from engine.fileio.png import PngInfo
from engine.memory import store
from engine.memory.store import Character, StyleRule, Term
from engine.translator.segmenter import segment_chapter


def reply(paras):
    # translation requests carry [[n]] paragraphs; vision (OCR) requests carry none
    return marked_reply(paras) if paras else "Chapter 9: Shot\nSunny smiled.\n\nRain fell."


@pytest.fixture
def env(tmp_path):
    dbp = tmp_path / "ui.db"
    conn = db.connect(dbp)
    pid = db.create_project(conn, "ظل العبد", "Shadow Slave", "Guiltythree").id
    store.add(conn, Character(pid, "Sunny", "صني", "male"))
    store.add(conn, Term(pid, "Nightmare Spell", "تعويذة الكابوس"))
    store.add(conn, Character(pid, "Nephis", "نيفيس", "female", status="suggested"))
    store.add(conn, StyleRule(None, "ضع الحوار بين « »."))
    ch = db.create_chapter(
        conn, pid, "C1", segment_chapter("Sunny met Nephis.\n\nThe Nightmare Spell came.")
    )
    conn.close()
    fake = FakeOllama(reply)
    app = create_app(Settings(db_path=dbp), transport=fake.transport)
    with TestClient(app) as client:
        yield client, fake, pid, ch.id, dbp


def seg_ids(c, chapter_id):
    return [s["id"] for s in c.get(f"/chapters/{chapter_id}").json()["segments"]]


def test_every_text_change_writes_a_revision(env):
    c, _, _, chapter_id, _ = env
    sid = seg_ids(c, chapter_id)[0]
    # machine translation -> revision from the model, with its name
    c.post(f"/chapters/{chapter_id}/translate", params={"extract": False, "summarize": False})
    revs = c.get(f"/segments/{sid}/revisions").json()
    assert [(r["before"], r["after"], r["source"], r["model"]) for r in revs] == [
        (None, "AR(Sunny met Nephis.)", "model", "gemma3:12b")
    ]
    # human edit -> status edited, user revision
    r = c.patch(f"/segments/{sid}", json={"final_text": "التقى صني بنيفيس."})
    assert r.status_code == 200 and r.json()["status"] == "edited"
    # approve only -> no revision; same text again -> no revision
    assert c.patch(f"/segments/{sid}", json={"status": "approved"}).json()["status"] == "approved"
    c.patch(f"/segments/{sid}", json={"final_text": "التقى صني بنيفيس.", "status": "approved"})
    # edit while approving -> one more user revision, status approved
    r = c.patch(f"/segments/{sid}", json={"final_text": "لقي صني نيفيس.", "status": "approved"})
    assert r.json()["status"] == "approved"
    revs = c.get(f"/segments/{sid}/revisions").json()
    assert [(r["source"], r["after"]) for r in revs] == [
        ("model", "AR(Sunny met Nephis.)"),
        ("user", "التقى صني بنيفيس."),
        ("user", "لقي صني نيفيس."),
    ]
    assert all(r["created_at"] for r in revs)
    assert revs[1]["before"] == "AR(Sunny met Nephis.)" and revs[2]["before"] == "التقى صني بنيفيس."


def test_patch_validation(env):
    c, _, _, chapter_id, _ = env
    sid = seg_ids(c, chapter_id)[0]
    assert c.patch(f"/segments/{sid}", json={}).status_code == 422
    assert c.patch(f"/segments/{sid}", json={"status": "failed"}).status_code == 422
    assert c.patch("/segments/999", json={"status": "approved"}).status_code == 404


def test_retranslate_one_segment_with_memory(env):
    c, fake, _, chapter_id, _ = env
    sid = seg_ids(c, chapter_id)[1]
    c.patch(f"/segments/{sid}", json={"final_text": "نصّي اليدوي"})
    r = c.post(f"/segments/{sid}/translate")
    assert r.status_code == 200, r.text
    seg = r.json()
    # memory was injected; the fake doesn't write «تعويذة الكابوس», so it retried and warned
    assert "Nightmare Spell ← تعويذة الكابوس" in fake.system_prompts[0]
    assert seg["machine_text"] == "AR(The Nightmare Spell came.)"
    assert seg["final_text"] is None and seg["status"] == "machine_draft"
    assert seg["glossary_warning"] == ["Nightmare Spell"]
    revs = c.get(f"/segments/{sid}/revisions").json()
    assert (revs[-1]["source"], revs[-1]["before"], revs[-1]["model"]) == (
        "model", "نصّي اليدوي", "gemma3:12b"
    )  # fmt: skip
    assert c.post("/segments/999/translate").status_code == 404


def test_segment_context(env):
    c, _, _, chapter_id, _ = env
    first, second = seg_ids(c, chapter_id)
    ctx = c.get(f"/segments/{first}/context").json()
    assert [(e["type"], e["en"], e["ar"]) for e in ctx["entries"]] == [
        ("character", "Sunny", "صني")
    ]
    assert ctx["suggestions"] == [
        {"sid": ctx["suggestions"][0]["sid"], "type": "character", "en": "Nephis", "ar": "نيفيس",
         "gender": "female"}
    ]  # fmt: skip
    assert ctx["style_rules"] == ["ضع الحوار بين « »."]
    ctx2 = c.get(f"/segments/{second}/context").json()
    assert ctx2["entries"][0]["forms"] == [{"en": "Nightmare Spell", "ar": "تعويذة الكابوس"}]
    assert ctx2["suggestions"] == []


def test_projects_progress_and_continue(env):
    c, _, pid, chapter_id, _ = env
    assert c.get("/continue").json() is None
    projects = c.get("/projects").json()
    assert projects[0]["status"] == "new" and projects[0]["original_title"] == "Shadow Slave"
    first, second = seg_ids(c, chapter_id)
    c.patch(f"/segments/{first}", json={"final_text": "أ", "status": "approved"})
    p = c.get(f"/projects/{pid}/progress").json()
    assert p["status"] == "active" and p["segments_approved"] == 1 and p["chapters_approved"] == 0
    assert p["chapters"][0]["counts"] == {"approved": 1, "pending": 1}
    c.patch(f"/segments/{second}", json={"final_text": "ب", "status": "approved"})
    assert c.get(f"/projects/{pid}/progress").json()["chapters_approved"] == 1
    cont = c.get("/continue").json()
    assert (cont["chapter_id"], cont["segments_approved"], cont["segments_total"]) == (
        chapter_id, 2, 2
    )  # fmt: skip
    assert cont["project_title"] == "ظل العبد"
    assert c.get("/projects/99/progress").status_code == 404


def test_image_upload_keeps_original(env):
    c, _, pid, _, dbp = env
    info = PngInfo(30, 20, 8, 2, 0)
    png = make_png(info, random_rows(info), [0] * 20)
    r = c.post("/chapters/import-image", json={
        "project_id": pid, "file_name": "page.webp", "png_base64": base64.b64encode(png).decode()
    })  # fmt: skip
    assert r.status_code == 201, r.text
    ch = r.json()
    assert ch["has_image"] and ch["title"] == "Chapter 9: Shot"
    img = c.get(f"/chapters/{ch['id']}/image")
    assert img.status_code == 200 and img.content == png
    assert (dbp.parent / "images" / f"chapter-{ch['id']}-p1.png").read_bytes() == png
    assert c.get(f"/chapters/{ch['id']}").json()["has_image"] is True
    bad = {
        "project_id": pid,
        "file_name": "x.jpg",
        "png_base64": base64.b64encode(b"jpeg").decode(),
    }
    assert c.post("/chapters/import-image", json=bad).status_code == 415
    assert c.post("/chapters/import-image", json={**bad, "png_base64": "%%%"}).status_code == 415
    first_chapter = c.get(f"/projects/{pid}/progress").json()["chapters"][0]["id"]
    assert c.get(f"/chapters/{first_chapter}/image").status_code == 404


def test_png_path_import_keeps_original(env, tmp_path):
    c, _, pid, _, _ = env
    info = PngInfo(30, 20, 8, 2, 0)
    path = tmp_path / "shot.png"
    path.write_bytes(make_png(info, random_rows(info), [0] * 20))
    r = c.post("/chapters/import", json={"project_id": pid, "path": str(path)})
    assert r.status_code == 201 and r.json()["has_image"]


def test_cors_only_for_tauri_origins_and_root_redirect(env):
    c, *_ = env
    for origin in TAURI_ORIGINS:
        r = c.options(
            "/projects", headers={"Origin": origin, "Access-Control-Request-Method": "GET"}
        )
        assert r.headers.get("access-control-allow-origin") == origin
    r = c.options("/projects", headers={"Origin": "https://evil.example",
                                         "Access-Control-Request-Method": "GET"})  # fmt: skip
    assert "access-control-allow-origin" not in r.headers
    r = c.get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/docs"


def test_create_project_with_metadata(env):
    c, *_ = env
    r = c.post("/projects", json={"title": "كبرياء وتحامل", "original_title": "Pride and Prejudice",
                                  "author": "Jane Austen"})  # fmt: skip
    assert r.status_code == 201 and r.json()["author"] == "Jane Austen"


def test_export_csv_to_path_and_settings(env, tmp_path):
    c, _, pid, _, dbp = env
    out = tmp_path / "out" / "chars.csv"
    r = c.post(f"/projects/{pid}/memory/characters/export", json={"path": str(out)})
    assert r.json()["rows"] == 2 and out.read_bytes().startswith(b"\xef\xbb\xbf")
    assert (
        c.post("/memory/global/style/export", json={"path": str(tmp_path / "s.csv")}).json()["rows"]
        == 1
    )
    s = c.get("/settings").json()
    assert s["model"] == "gemma3:12b" and s["db_path"] == str(dbp)
