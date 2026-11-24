"""Phase 7: daily backups, restore, export of everything, data folder, first run."""

import json
import sqlite3
import zipfile
from contextlib import closing
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from engine import backup, db
from engine.api import create_app
from engine.backup import BackupError
from engine.config import Settings
from engine.memory import store
from engine.translator.segmenter import segment_chapter

DAY = datetime(2026, 11, 24, 9, 0)


def titles(path):
    with closing(db.connect(path)) as conn:
        return [p.title for p in db.list_projects(conn)]


@pytest.fixture
def lib(tmp_path):
    path = tmp_path / "data" / "library.db"
    with closing(db.connect(path)) as conn:
        p = db.create_project(conn, "رواية: أولى/1")
        db.create_chapter(conn, p.id, "One", segment_chapter("The old policeman."))
        store.add(conn, store.Character(p.id, "Sunny", "صني", "male"))
        store.add(conn, store.StyleRule(None, "قاعدة عامة"))
    (path.parent / "images").mkdir()
    (path.parent / "images" / "p1.png").write_bytes(b"png")
    return path


def add_project(path, title):
    with closing(db.connect(path)) as conn:
        db.create_project(conn, title)


# --- backups ---------------------------------------------------------------------------


def test_one_daily_backup_per_day_and_the_last_seven_kept(lib):
    assert backup.daily(lib, DAY).kind == "daily"
    assert backup.daily(lib, DAY + timedelta(hours=8)) is None  # already done today
    backup.create(lib, "manual", DAY)
    for i in range(1, 10):
        backup.daily(lib, DAY + timedelta(days=i))
    found = backup.list_backups(lib)
    daily = [b for b in found if b.kind == "daily"]
    assert [b.created_at[:10] for b in daily] == [
        f"{DAY + timedelta(days=i):%Y-%m-%d}" for i in range(9, 2, -1)
    ]
    assert [b.kind for b in found].count("manual") == 1  # never pruned
    assert not list(backup.backups_dir(lib).glob("*.tmp"))


def test_no_library_no_backup(tmp_path):
    assert backup.daily(tmp_path / "none.db") is None
    with pytest.raises(BackupError, match="no library"):
        backup.create(tmp_path / "none.db")


def test_two_backups_in_the_same_second(lib):
    a, b = backup.create(lib, "manual", DAY), backup.create(lib, "manual", DAY)
    assert a.path != b.path and len(backup.list_backups(lib)) == 2


def test_migration_backups_are_listed(lib):
    old = lib.with_name("library.db.bak-v7-20261121-151436")
    old.write_bytes(lib.read_bytes())
    lib.with_name("library.db.bak-before-phase3").write_bytes(b"x")  # not ours: ignored
    assert [(b.kind, b.created_at) for b in backup.list_backups(lib)] == [
        ("migration", "2026-11-21T15:14:36")
    ]


# --- restore ---------------------------------------------------------------------------


def test_restore_keeps_the_replaced_library(lib):
    saved = backup.create(lib)
    add_project(lib, "later")
    previous = backup.restore(lib, saved.path)
    assert titles(lib) == ["رواية: أولى/1"]
    assert previous.kind == "before-restore" and len(titles(previous.path)) == 2


def test_restore_works_while_the_library_is_open(lib):
    saved = backup.create(lib)
    add_project(lib, "later")
    with closing(db.connect(lib)) as reader:
        assert len(db.list_projects(reader)) == 2
        backup.restore(lib, saved.path)
        assert len(db.list_projects(reader)) == 1


def test_restoring_an_old_backup_migrates_it(lib, tmp_path):
    old = tmp_path / "old.db"
    with closing(sqlite3.connect(old)) as raw:
        for i, sql in enumerate(db.MIGRATIONS[:7], start=1):
            raw.executescript(f"BEGIN;{sql};PRAGMA user_version = {i};COMMIT;")
        raw.execute("INSERT INTO projects (id, title) VALUES (1, 'Old')")
        raw.commit()
    backup.restore(lib, old)
    assert titles(lib) == ["Old"]
    with closing(db.connect(lib)) as conn:
        assert db.schema_version(conn) == len(db.MIGRATIONS)


@pytest.mark.parametrize("what", ["text", "empty", "other", "newer", "damaged", "badzip"])
def test_bad_backups_never_touch_the_library(lib, tmp_path, what):
    bad = tmp_path / "bad.db"
    if what == "text":
        bad.write_text("not a database " * 100, encoding="utf-8")
    elif what == "empty":
        bad.write_bytes(b"")
    elif what == "other":
        with closing(sqlite3.connect(bad)) as c:
            c.execute("CREATE TABLE x (y)")
    elif what == "newer":
        bad.write_bytes(lib.read_bytes())
        with closing(sqlite3.connect(bad)) as c:
            c.execute("PRAGMA user_version = 999")
    elif what == "damaged":
        data = bytearray(lib.read_bytes())
        data[4096 * 2 : 4096 * 6] = b"\xff" * (4096 * 4)
        bad.write_bytes(data)
    else:
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("readme.txt", "no library here")
    before = lib.read_bytes()
    with pytest.raises(BackupError):
        backup.restore(lib, bad)
    assert lib.read_bytes() == before and backup.list_backups(lib) == []


# --- export everything and move to another computer -----------------------------------------


def test_export_all_then_restore_on_another_computer(lib, tmp_path):
    out = tmp_path / "all.zip"
    info = backup.export_all(lib, out)
    assert (info["projects"], info["images"]) == (1, 1)
    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
        assert {"library.db", "images/p1.png", "manifest.json"} <= names
        assert "memory/global/style.csv" in names
        assert "memory/1-رواية_ أولى_1/characters.csv" in names
        csv = z.read("memory/1-رواية_ أولى_1/characters.csv").decode("utf-8-sig")
        assert "Sunny,صني,male" in csv
        assert json.loads(z.read("manifest.json"))["schema"] == len(db.MIGRATIONS)
    assert not out.with_name("all.zip.tmp").exists()

    other = tmp_path / "other" / "library.db"
    assert backup.restore(other, out) is None  # nothing was there before
    assert titles(other) == ["رواية: أولى/1"]
    assert (other.parent / "images" / "p1.png").read_bytes() == b"png"


def test_restoring_a_zip_never_writes_outside_the_data_folder(lib, tmp_path):
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as z:
        z.write(lib, "library.db")
        z.writestr("../evil.txt", "x")
        z.writestr("images/../../evil.txt", "x")
        z.writestr("images/..", "x")
        z.writestr("/abs.txt", "x")
    other = tmp_path / "other" / "library.db"
    backup.restore(other, evil)
    assert not list(tmp_path.rglob("evil.txt"))
    assert sorted(p.name for p in other.parent.iterdir()) == ["library.db"]


# --- data folder ---------------------------------------------------------------------------


def test_use_folder_new_copied_existing(lib, tmp_path):
    new = tmp_path / "new"
    assert backup.use_folder(tmp_path / "nothing.db", new) == (new / "library.db", "new")
    target, what = backup.use_folder(lib, new)
    assert what == "copied" and titles(target) == titles(lib)
    assert (new / "images" / "p1.png").is_file() and lib.is_file()  # the old one stays
    assert backup.use_folder(lib, new)[1] == "existing"
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "library.db").write_text("junk" * 300, encoding="utf-8")
    with pytest.raises(BackupError):
        backup.use_folder(lib, tmp_path / "bad")
    (tmp_path / "file").write_text("x", encoding="utf-8")
    with pytest.raises(BackupError, match="cannot write"):
        backup.use_folder(lib, tmp_path / "file")


# --- API --------------------------------------------------------------------------------------


@pytest.fixture
def api(lib):
    with TestClient(create_app(Settings(db_path=lib))) as c:
        yield c


def wait_daily(api):
    for _ in range(100):
        found = api.get("/data").json()["backups"]
        if found:
            return found
    raise AssertionError("no daily backup at startup")


def test_api_backup_restore_export(api, lib, tmp_path):
    assert [b["kind"] for b in wait_daily(api)] == ["daily"]  # made when the engine started
    made = api.post("/backups").json()
    api.post("/projects", json={"title": "later"})
    assert len(api.get("/projects").json()) == 2
    r = api.post("/backups/restore", json={"name": made["name"]})
    assert r.status_code == 200 and r.json()["previous"].startswith("before-restore-")
    assert len(api.get("/projects").json()) == 1
    assert api.post("/backups/restore", json={"name": "../x"}).status_code == 404
    assert api.post("/backups/restore", json={}).status_code == 422
    assert api.post("/backups/restore", json={"path": str(tmp_path / "no.db")}).status_code == 422
    out = api.post("/data/export", json={"path": str(tmp_path / "mine")}).json()
    assert out["path"].endswith("mine.zip")
    r = api.post("/backups/restore", json={"path": out["path"]})
    assert r.status_code == 200, r.text


def test_replacing_the_library_is_refused_during_a_translation(api, tmp_path):
    name = api.post("/backups").json()["name"]
    with api.app.state.jobs.job("translation"):
        r = api.post("/backups/restore", json={"name": name})
        assert r.status_code == 409 and "translation" in r.json()["detail"]
        assert api.put("/data/folder", json={"path": str(tmp_path / "x")}).status_code == 409
    assert api.post("/backups/restore", json={"name": name}).status_code == 200


def test_api_data_folder_and_first_run(api, tmp_path):
    target = tmp_path / "elsewhere"
    r = api.put("/data/folder", json={"path": str(target)})
    assert r.json() == {"folder": str(target), "result": "copied"}
    api.post("/projects", json={"title": "in the new folder"})
    assert "in the new folder" in titles(target / "library.db")
    assert Settings.load().db_path == target / "library.db"  # kept for the next start
    assert api.put("/data/folder", json={"path": "relative"}).status_code == 422


def test_first_run_wizard_is_needed_once(tmp_path):
    settings = Settings(db_path=tmp_path / "new" / "library.db")
    with TestClient(create_app(settings)) as c:
        assert c.get("/setup").json() == {"needed": True, "done": False, "projects": 0}
        seeded = c.post("/setup/seed").json()
        assert seeded["style"] > 0 and seeded["phrasebook"] > 0
        assert c.post("/setup/seed").json() == {"style": 0, "phrasebook": 0}  # once
        c.post("/setup/complete")
        assert c.get("/setup").json()["needed"] is False
        about = c.get("/about").json()
        assert about["version"] and about["log_dir"]
    assert Settings.load().setup_done is True


def test_existing_users_never_see_the_wizard(api):
    assert api.get("/setup").json()["needed"] is False
