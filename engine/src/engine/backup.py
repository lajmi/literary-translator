"""Backups, restore, "export all data" and moving the data folder.

Backups are SQLite online copies in ``<data folder>/backups``:
``daily-<stamp>.db`` (one per day, the last ``KEEP_DAILY`` kept), ``manual-…`` and
``before-restore-…`` (never deleted automatically). The copies ``db.connect`` makes
before a migration (``library.db.bak-v<n>-<stamp>``, next to the library) are
listed too and can be restored.

Restoring never touches the library until the backup has been verified and
migrated on a temporary copy, and it first saves the current library as
``before-restore-…``.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from engine import __version__, db
from engine.memory import csvio, store

KEEP_DAILY = 7
KINDS = ("daily", "manual", "before-restore")
DB_NAME = "library.db"
IMAGES = "images"  # page images of chapters imported from screenshots, next to the library
_NAME = re.compile(r"(daily|manual|before-restore)-(\d{8}-\d{6})(?:-\d+)?\.db")
_MIGRATION = re.compile(r"\.bak-v\d+-(\d{8}-\d{6})$")
_REQUIRED_TABLES = {"projects", "chapters", "segments", "revisions"}


class BackupError(RuntimeError):
    """A backup can't be made, read or restored."""


@dataclass(frozen=True)
class Backup:
    name: str
    kind: str  # daily | manual | before-restore | migration
    path: Path
    created_at: str  # local time, ISO
    size: int


def backups_dir(db_path: Path) -> Path:
    return db_path.parent / "backups"


def images_path(db_path: Path) -> Path:
    return db_path.parent / IMAGES


def _copy_db(source: Path, dest: Path) -> None:
    """Consistent copy of a live database; ``dest`` appears only when complete."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.unlink(missing_ok=True)
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(tmp)) as out:
        src.backup(out)
    tmp.replace(dest)


def create(db_path: Path, kind: str = "manual", now: datetime | None = None) -> Backup:
    if kind not in KINDS:
        raise BackupError(f"unknown backup kind {kind!r}")
    if not db_path.is_file():
        raise BackupError("there is no library to back up yet")
    stamp = f"{now or datetime.now():%Y%m%d-%H%M%S}"
    dest, n = backups_dir(db_path) / f"{kind}-{stamp}.db", 1
    while dest.exists():  # two in the same second
        n += 1
        dest = dest.with_name(f"{kind}-{stamp}-{n}.db")
    _copy_db(db_path, dest)
    return next(b for b in list_backups(db_path) if b.path == dest)


def _iso(stamp: str) -> str:
    return datetime.strptime(stamp, "%Y%m%d-%H%M%S").isoformat()


def list_backups(db_path: Path) -> list[Backup]:
    """Every backup, newest first."""
    found = []
    folder = backups_dir(db_path)
    for path in folder.glob("*.db") if folder.is_dir() else []:
        if m := _NAME.fullmatch(path.name):
            found.append(Backup(path.name, m[1], path, _iso(m[2]), path.stat().st_size))
    for path in db_path.parent.glob(f"{db_path.name}.bak-v*"):
        if m := _MIGRATION.search(path.name):
            found.append(Backup(path.name, "migration", path, _iso(m[1]), path.stat().st_size))
    return sorted(found, key=lambda b: (b.created_at, b.name), reverse=True)


def daily(db_path: Path, now: datetime | None = None) -> Backup | None:
    """Today's backup, if there is none yet; then keep only the last ``KEEP_DAILY``
    daily ones."""
    if not db_path.is_file():
        return None
    now = now or datetime.now()
    days = [b for b in list_backups(db_path) if b.kind == "daily"]
    if any(date.fromisoformat(b.created_at[:10]) == now.date() for b in days):
        return None
    made = create(db_path, "daily", now)
    days = [b for b in list_backups(db_path) if b.kind == "daily"]
    for old in days[KEEP_DAILY:]:
        old.path.unlink(missing_ok=True)
    return made


# --- restore ---------------------------------------------------------------------


def _check_library(path: Path) -> None:
    try:
        with closing(sqlite3.connect(path)) as conn:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise BackupError("the backup is damaged (integrity check failed)")
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    except sqlite3.DatabaseError as exc:
        raise BackupError(f"not a library backup: {exc}") from exc
    if not tables >= _REQUIRED_TABLES:
        raise BackupError("not a library backup: it has no novels table")


def _extract(source: Path, work: Path) -> tuple[Path, list[Path]]:
    """The library (and page images) of a backup ``.db`` or an exported ``.zip``."""
    if not zipfile.is_zipfile(source):
        copy = work / DB_NAME
        shutil.copyfile(source, copy)
        return copy, []
    images = []
    with zipfile.ZipFile(source) as z:
        if DB_NAME not in z.namelist():
            raise BackupError(f"the zip has no {DB_NAME}: not an export of this app")
        (work / IMAGES).mkdir()
        for info in z.infolist():
            # only the two things we wrote, flat: nothing can land outside ``work``
            parts = info.filename.split("/")
            if info.filename == DB_NAME:
                target = work / DB_NAME
            elif len(parts) == 2 and parts[0] == IMAGES and re.fullmatch(r"\w[\w.-]*", parts[1]):
                target = work / IMAGES / Path(parts[1]).name
                images.append(target)
            else:
                continue
            with z.open(info) as src, target.open("wb") as out:
                shutil.copyfileobj(src, out)
    return work / DB_NAME, images


def restore(db_path: Path, source: Path) -> Backup | None:
    """Replace the library at ``db_path`` with ``source`` (a backup file or an
    exported zip). Returns the backup made of the previous library, if any."""
    if not source.is_file():
        raise BackupError(f"file not found: {source}")
    with tempfile.TemporaryDirectory(prefix="lt-restore-") as tmp:
        try:
            library, images = _extract(source, Path(tmp))
        except zipfile.BadZipFile as exc:
            raise BackupError(f"the zip is damaged: {exc}") from exc
        _check_library(library)
        try:
            db.connect(library).close()  # migrates an older backup; refuses a newer one
        except db.DatabaseTooNewError as exc:
            raise BackupError(str(exc)) from exc
        except sqlite3.DatabaseError as exc:
            raise BackupError(f"the backup can't be opened: {exc}") from exc
        previous = create(db_path, "before-restore") if db_path.is_file() else None
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with (
            closing(sqlite3.connect(library)) as src,
            closing(sqlite3.connect(db_path)) as out,
        ):
            src.backup(out)
        if images:
            images_path(db_path).mkdir(parents=True, exist_ok=True)
        for image in images:
            shutil.copyfile(image, images_path(db_path) / image.name)
    return previous


# --- export everything --------------------------------------------------------------


def _safe(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")[:60] or "novel"


def export_all(db_path: Path, dest: Path) -> dict:
    """Zip of the library, the page images and every memory as CSV."""
    if not db_path.is_file():
        raise BackupError("there is no library to export yet")
    tmp_zip = dest.with_name(dest.name + ".tmp")
    files = 0
    with tempfile.TemporaryDirectory(prefix="lt-export-") as tmp:
        copy = Path(tmp) / DB_NAME
        _copy_db(db_path, copy)
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(copy, DB_NAME)
            images = images_path(db_path)
            for image in sorted(images.iterdir()) if images.is_dir() else []:
                if image.is_file():
                    z.write(image, f"{IMAGES}/{image.name}", zipfile.ZIP_STORED)
                    files += 1
            with closing(db.connect(copy)) as conn:
                projects = db.list_projects(conn)
                scopes = [("global", None, store.GLOBAL_KINDS)]
                scopes += [(f"{p.id}-{_safe(p.title)}", p.id, store.KINDS) for p in projects]
                for folder, project_id, kinds in scopes:
                    for kind in kinds:
                        text, _rows = csvio.export_text(conn, kind, project_id)
                        z.writestr(f"memory/{folder}/{kind}.csv", "﻿" + text)
            manifest = {
                "app": "literary-translator",
                "version": __version__,
                "schema": len(db.MIGRATIONS),
                "created_at": datetime.now().isoformat(timespec="seconds"),
                "projects": len(projects),
            }
            z.writestr("manifest.json", json.dumps(manifest, indent=2))
    tmp_zip.replace(dest)
    return manifest | {"images": files, "path": str(dest), "size": dest.stat().st_size}


# --- moving the data folder --------------------------------------------------------


def use_folder(db_path: Path, folder: Path) -> tuple[Path, str]:
    """The library path in ``folder`` and what happened: ``existing`` (the folder
    already has a library: use it), ``copied`` (the current library and images were
    copied there; the old ones stay) or ``new`` (nothing to copy)."""
    target = folder / DB_NAME
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".lt-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise BackupError(f"cannot write in {folder}: {exc}") from exc
    if target.is_file():
        if target.resolve() != db_path.resolve():
            _check_library(target)
        return target, "existing"
    if not db_path.is_file():
        return target, "new"
    if images_path(db_path).is_dir():
        shutil.copytree(images_path(db_path), images_path(target), dirs_exist_ok=True)
    _copy_db(db_path, target)
    return target, "copied"
