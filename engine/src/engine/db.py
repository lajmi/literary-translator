"""SQLite storage. One database file per user.

Schema changes are plain-SQL migrations applied in order; the current version is
stored in ``PRAGMA user_version``. To change the schema, append a new string to
``MIGRATIONS`` — never edit an existing one.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from engine.translator.segmenter import Segment as SourceSegment

Status = Literal["pending", "machine_draft", "edited", "approved", "failed"]
STATUSES: tuple[Status, ...] = ("pending", "machine_draft", "edited", "approved", "failed")

MIGRATIONS: list[str] = [
    # 1 — initial schema
    """
    CREATE TABLE projects (
        id          INTEGER PRIMARY KEY,
        title       TEXT NOT NULL,
        source_lang TEXT NOT NULL DEFAULT 'en',
        target_lang TEXT NOT NULL DEFAULT 'ar',
        created_at  TEXT NOT NULL DEFAULT (datetime('now'))
    );

    CREATE TABLE chapters (
        id          INTEGER PRIMARY KEY,
        project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        position    INTEGER NOT NULL,
        title       TEXT NOT NULL,
        created_at  TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE (project_id, position)
    );

    CREATE TABLE segments (
        id           INTEGER PRIMARY KEY,
        chapter_id   INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
        position     INTEGER NOT NULL,
        kind         TEXT NOT NULL CHECK (kind IN ('dialogue', 'narration')),
        source_text  TEXT NOT NULL,
        machine_text TEXT,
        final_text   TEXT,
        status       TEXT NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'machine_draft', 'edited', 'approved')),
        updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE (chapter_id, position)
    );

    CREATE TABLE glossary (
        id          INTEGER PRIMARY KEY,
        project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        source_term TEXT NOT NULL,
        target_term TEXT NOT NULL,
        note        TEXT NOT NULL DEFAULT '',
        UNIQUE (project_id, source_term)
    );

    CREATE TABLE characters (
        id          INTEGER PRIMARY KEY,
        project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        name        TEXT NOT NULL,
        arabic_name TEXT NOT NULL DEFAULT '',
        gender      TEXT NOT NULL DEFAULT '',
        notes       TEXT NOT NULL DEFAULT '',
        UNIQUE (project_id, name)
    );

    CREATE TABLE revisions (
        id          INTEGER PRIMARY KEY,
        segment_id  INTEGER NOT NULL REFERENCES segments(id) ON DELETE CASCADE,
        before      TEXT,
        after       TEXT,
        created_at  TEXT NOT NULL DEFAULT (datetime('now'))
    );

    CREATE INDEX idx_chapters_project ON chapters(project_id);
    CREATE INDEX idx_segments_chapter ON segments(chapter_id, position);
    CREATE INDEX idx_revisions_segment ON revisions(segment_id);
    """,
    # 2 — segments: kind 'heading', status 'failed', error column.
    # SQLite cannot alter CHECK constraints, so the table is rebuilt
    # (runs with foreign_keys OFF, see migrate()).
    """
    CREATE TABLE segments_new (
        id           INTEGER PRIMARY KEY,
        chapter_id   INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
        position     INTEGER NOT NULL,
        kind         TEXT NOT NULL CHECK (kind IN ('dialogue', 'narration', 'heading')),
        source_text  TEXT NOT NULL,
        machine_text TEXT,
        final_text   TEXT,
        status       TEXT NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'machine_draft', 'edited', 'approved',
                                       'failed')),
        error        TEXT,
        updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE (chapter_id, position)
    );
    INSERT INTO segments_new (id, chapter_id, position, kind, source_text, machine_text,
                              final_text, status, updated_at)
        SELECT id, chapter_id, position, kind, source_text, machine_text,
               final_text, status, updated_at
        FROM segments;
    DROP TABLE segments;
    ALTER TABLE segments_new RENAME TO segments;
    CREATE INDEX idx_segments_chapter ON segments(chapter_id, position);
    """,
]


@dataclass(frozen=True)
class Project:
    id: int
    title: str
    created_at: str


@dataclass(frozen=True)
class Chapter:
    id: int
    project_id: int
    position: int
    title: str


@dataclass(frozen=True)
class Segment:
    id: int
    chapter_id: int
    position: int
    kind: str
    source_text: str
    machine_text: str | None
    final_text: str | None
    status: Status
    error: str | None = None


@dataclass(frozen=True)
class Revision:
    id: int
    segment_id: int
    before: str | None
    after: str | None
    created_at: str


def connect(path: Path | str) -> sqlite3.Connection:
    """Open (creating if needed) the database at ``path`` and apply migrations.
    Pass ``":memory:"`` for an in-memory database."""
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    migrate(conn)
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def migrate(conn: sqlite3.Connection) -> None:
    """Apply pending migrations, each in its own transaction.

    Foreign keys are switched off meanwhile (the SQLite-recommended way to
    rebuild a table): otherwise dropping a table would cascade-delete rows that
    reference it, e.g. revisions.
    """
    current = schema_version(conn)
    if current >= len(MIGRATIONS):
        return
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        for version, sql in enumerate(MIGRATIONS[current:], start=current + 1):
            with conn:
                conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;")
            broken = conn.execute("PRAGMA foreign_key_check").fetchall()
            if broken:
                raise sqlite3.IntegrityError(f"migration {version} broke foreign keys: {broken}")
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


# --- projects ---------------------------------------------------------------


def create_project(conn: sqlite3.Connection, title: str) -> Project:
    with conn:
        cur = conn.execute("INSERT INTO projects (title) VALUES (?)", (title,))
    project = get_project(conn, cur.lastrowid)
    assert project is not None
    return project


def get_project(conn: sqlite3.Connection, project_id: int) -> Project | None:
    row = conn.execute(
        "SELECT id, title, created_at FROM projects WHERE id = ?", (project_id,)
    ).fetchone()
    return Project(**row) if row else None


def list_projects(conn: sqlite3.Connection) -> list[Project]:
    rows = conn.execute("SELECT id, title, created_at FROM projects ORDER BY id").fetchall()
    return [Project(**r) for r in rows]


# --- chapters & segments ----------------------------------------------------


def create_chapter(
    conn: sqlite3.Connection,
    project_id: int,
    title: str,
    segments: Iterable[SourceSegment],
) -> Chapter:
    """Insert a chapter (appended after existing ones) with its source segments."""
    with conn:
        position = conn.execute(
            "SELECT COALESCE(MAX(position) + 1, 0) FROM chapters WHERE project_id = ?",
            (project_id,),
        ).fetchone()[0]
        cur = conn.execute(
            "INSERT INTO chapters (project_id, position, title) VALUES (?, ?, ?)",
            (project_id, position, title),
        )
        chapter_id = cur.lastrowid
        conn.executemany(
            "INSERT INTO segments (chapter_id, position, kind, source_text) VALUES (?, ?, ?, ?)",
            [(chapter_id, s.index, s.kind, s.text) for s in segments],
        )
    chapter = get_chapter(conn, chapter_id)
    assert chapter is not None
    return chapter


def get_chapter(conn: sqlite3.Connection, chapter_id: int) -> Chapter | None:
    row = conn.execute(
        "SELECT id, project_id, position, title FROM chapters WHERE id = ?", (chapter_id,)
    ).fetchone()
    return Chapter(**row) if row else None


def list_chapters(conn: sqlite3.Connection, project_id: int) -> list[Chapter]:
    rows = conn.execute(
        "SELECT id, project_id, position, title FROM chapters WHERE project_id = ? "
        "ORDER BY position",
        (project_id,),
    ).fetchall()
    return [Chapter(**r) for r in rows]


_SEGMENT_COLS = (
    "id, chapter_id, position, kind, source_text, machine_text, final_text, status, error"
)


def list_segments(
    conn: sqlite3.Connection,
    chapter_id: int,
    status: Status | Iterable[Status] | None = None,
) -> list[Segment]:
    """Segments of a chapter in order, optionally filtered by one or more statuses."""
    sql = f"SELECT {_SEGMENT_COLS} FROM segments WHERE chapter_id = ?"
    params: tuple = (chapter_id,)
    if status:
        wanted = (status,) if isinstance(status, str) else tuple(status)
        sql += f" AND status IN ({', '.join('?' * len(wanted))})"
        params += wanted
    rows = conn.execute(sql + " ORDER BY position", params).fetchall()
    return [Segment(**r) for r in rows]


def get_segment(conn: sqlite3.Connection, segment_id: int) -> Segment | None:
    row = conn.execute(
        f"SELECT {_SEGMENT_COLS} FROM segments WHERE id = ?", (segment_id,)
    ).fetchone()
    return Segment(**row) if row else None


def save_machine_text(conn: sqlite3.Connection, segment_id: int, text: str) -> None:
    """Store a machine draft (committed immediately) and clear any error.
    Segments already edited/approved by a human keep their status, so
    re-translation never silently overrides human work."""
    with conn:
        conn.execute(
            "UPDATE segments SET machine_text = ?, error = NULL, updated_at = datetime('now'), "
            "status = CASE WHEN status IN ('pending', 'failed') THEN 'machine_draft' "
            "ELSE status END "
            "WHERE id = ?",
            (text, segment_id),
        )


def mark_failed(conn: sqlite3.Connection, segment_id: int, error: str) -> None:
    """Record a translation error. Only untranslated segments become 'failed';
    an existing draft or human edit keeps its status (the error is still stored)."""
    with conn:
        conn.execute(
            "UPDATE segments SET error = ?, updated_at = datetime('now'), "
            "status = CASE WHEN status IN ('pending', 'failed') THEN 'failed' ELSE status END "
            "WHERE id = ?",
            (error, segment_id),
        )


def save_final_text(
    conn: sqlite3.Connection, segment_id: int, text: str, status: Status = "edited"
) -> None:
    """Record a human edit (with a revision row) and update the segment status."""
    if status not in STATUSES:
        raise ValueError(f"invalid status {status!r}")
    with conn:
        row = conn.execute(
            "SELECT final_text, machine_text FROM segments WHERE id = ?", (segment_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"segment {segment_id} not found")
        before = row["final_text"] if row["final_text"] is not None else row["machine_text"]
        conn.execute(
            "INSERT INTO revisions (segment_id, before, after) VALUES (?, ?, ?)",
            (segment_id, before, text),
        )
        conn.execute(
            "UPDATE segments SET final_text = ?, status = ?, updated_at = datetime('now') "
            "WHERE id = ?",
            (text, status, segment_id),
        )


def list_revisions(conn: sqlite3.Connection, segment_id: int) -> list[Revision]:
    rows = conn.execute(
        "SELECT id, segment_id, before, after, created_at FROM revisions "
        "WHERE segment_id = ? ORDER BY id",
        (segment_id,),
    ).fetchall()
    return [Revision(**r) for r in rows]
