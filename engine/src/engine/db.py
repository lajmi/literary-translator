"""SQLite storage. One database file per user.

Schema changes are plain-SQL migrations applied in order; the current version is
stored in ``PRAGMA user_version``. To change the schema, append a new string to
``MIGRATIONS`` — never edit an existing one.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from engine.translator.segmenter import Segment as SourceSegment
from engine.translator.segmenter import classify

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
    # 3 — per-novel memory (Phase 3). ALTER/CREATE only, no table rebuilds.
    # Allowed values are enforced with triggers (CHECK can't be added in place).
    """
    ALTER TABLE characters RENAME COLUMN name TO name_en;
    ALTER TABLE characters RENAME COLUMN arabic_name TO name_ar;
    ALTER TABLE characters ADD COLUMN aliases TEXT NOT NULL DEFAULT '[]';
    ALTER TABLE characters ADD COLUMN description TEXT NOT NULL DEFAULT '';
    ALTER TABLE characters ADD COLUMN first_chapter_id INTEGER
        REFERENCES chapters(id) ON DELETE SET NULL;
    ALTER TABLE characters ADD COLUMN status TEXT NOT NULL DEFAULT 'approved';
    UPDATE characters SET gender = 'unknown' WHERE gender NOT IN ('male', 'female', 'unknown');

    ALTER TABLE glossary RENAME COLUMN source_term TO term_en;
    ALTER TABLE glossary RENAME COLUMN target_term TO term_ar;
    ALTER TABLE glossary RENAME COLUMN note TO notes;
    ALTER TABLE glossary ADD COLUMN category TEXT NOT NULL DEFAULT 'other';
    ALTER TABLE glossary ADD COLUMN case_sensitive INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE glossary ADD COLUMN status TEXT NOT NULL DEFAULT 'approved';

    CREATE TABLE phrasebook (
        id          INTEGER PRIMARY KEY,
        project_id  INTEGER REFERENCES projects(id) ON DELETE CASCADE,  -- NULL = global
        phrase_en   TEXT NOT NULL,
        phrase_ar   TEXT NOT NULL,
        variants    TEXT NOT NULL DEFAULT '[]',  -- JSON list of inflected forms
        notes       TEXT NOT NULL DEFAULT ''
    );
    CREATE UNIQUE INDEX uq_phrasebook
        ON phrasebook (COALESCE(project_id, 0), phrase_en COLLATE NOCASE);

    CREATE TABLE style_rules (
        id          INTEGER PRIMARY KEY,
        project_id  INTEGER REFERENCES projects(id) ON DELETE CASCADE,  -- NULL = global
        position    INTEGER NOT NULL,
        rule_ar     TEXT NOT NULL
    );
    CREATE INDEX idx_style_rules_scope ON style_rules (project_id, position);

    CREATE TABLE chapter_summaries (
        chapter_id          INTEGER PRIMARY KEY REFERENCES chapters(id) ON DELETE CASCADE,
        summary_ar          TEXT NOT NULL,
        generated_by_model  TEXT NOT NULL,
        created_at          TEXT NOT NULL DEFAULT (datetime('now'))
    );

    -- JSON list of approved English names/terms missing from the translation; NULL = none
    ALTER TABLE segments ADD COLUMN glossary_warning TEXT;

    CREATE TRIGGER characters_valid_insert BEFORE INSERT ON characters
    WHEN NEW.gender NOT IN ('male', 'female', 'unknown')
      OR NEW.status NOT IN ('approved', 'suggested', 'rejected')
    BEGIN SELECT RAISE(ABORT, 'invalid character gender or status'); END;
    CREATE TRIGGER characters_valid_update BEFORE UPDATE ON characters
    WHEN NEW.gender NOT IN ('male', 'female', 'unknown')
      OR NEW.status NOT IN ('approved', 'suggested', 'rejected')
    BEGIN SELECT RAISE(ABORT, 'invalid character gender or status'); END;
    CREATE TRIGGER glossary_valid_insert BEFORE INSERT ON glossary
    WHEN NEW.category NOT IN ('place', 'term', 'title', 'item', 'other')
      OR NEW.status NOT IN ('approved', 'suggested', 'rejected')
    BEGIN SELECT RAISE(ABORT, 'invalid glossary category or status'); END;
    CREATE TRIGGER glossary_valid_update BEFORE UPDATE ON glossary
    WHEN NEW.category NOT IN ('place', 'term', 'title', 'item', 'other')
      OR NEW.status NOT IN ('approved', 'suggested', 'rejected')
    BEGIN SELECT RAISE(ABORT, 'invalid glossary category or status'); END;
    """,
    # 4 — glossary aliases (extra accepted Arabic forms, e.g. broken plurals) and
    # per-segment gender warnings.
    """
    ALTER TABLE glossary ADD COLUMN aliases TEXT NOT NULL DEFAULT '[]';
    -- JSON list of English character names with a wrong-gender form; NULL = none
    ALTER TABLE segments ADD COLUMN gender_warning TEXT;
    """,
    # 5 — desktop UI: edit history with its origin (user|model, model name) for
    # learning in Phase 5; original image of chapters imported from screenshots;
    # English title and author of a project.
    """
    ALTER TABLE revisions ADD COLUMN source TEXT NOT NULL DEFAULT 'user';
    ALTER TABLE revisions ADD COLUMN model TEXT;
    ALTER TABLE chapters ADD COLUMN source_image TEXT;  -- file name in <data dir>/images
    ALTER TABLE projects ADD COLUMN original_title TEXT NOT NULL DEFAULT '';
    ALTER TABLE projects ADD COLUMN author TEXT NOT NULL DEFAULT '';
    CREATE INDEX idx_revisions_source ON revisions(source, id);
    CREATE TRIGGER revisions_valid_source BEFORE INSERT ON revisions
    WHEN NEW.source NOT IN ('user', 'model')
    BEGIN SELECT RAISE(ABORT, 'invalid revision source'); END;
    """,
    # 6 — soft delete: deleted chapters/segments are hidden everywhere but kept,
    # with their revisions (training data for Phase 5).
    """
    ALTER TABLE chapters ADD COLUMN deleted_at TEXT;
    ALTER TABLE segments ADD COLUMN deleted_at TEXT;
    """,
]


@dataclass(frozen=True)
class Project:
    id: int
    title: str
    created_at: str
    original_title: str = ""  # e.g. "Pride and Prejudice"
    author: str = ""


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
    glossary_warning: list[str] | None = None  # approved names/terms missing in output
    gender_warning: list[str] | None = None  # characters with a wrong-gender form


@dataclass(frozen=True)
class Revision:
    id: int
    segment_id: int
    before: str | None
    after: str | None
    created_at: str
    source: str = "user"  # "user" (human edit) or "model" (machine translation)
    model: str | None = None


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


_PROJECT_COLS = "id, title, created_at, original_title, author"


def create_project(
    conn: sqlite3.Connection, title: str, original_title: str = "", author: str = ""
) -> Project:
    with conn:
        cur = conn.execute(
            "INSERT INTO projects (title, original_title, author) VALUES (?, ?, ?)",
            (title, original_title.strip(), author.strip()),
        )
    project = get_project(conn, cur.lastrowid)
    assert project is not None
    return project


def get_project(conn: sqlite3.Connection, project_id: int) -> Project | None:
    row = conn.execute(
        f"SELECT {_PROJECT_COLS} FROM projects WHERE id = ?", (project_id,)
    ).fetchone()
    return Project(**row) if row else None


def list_projects(conn: sqlite3.Connection) -> list[Project]:
    rows = conn.execute(f"SELECT {_PROJECT_COLS} FROM projects ORDER BY id").fetchall()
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
        "SELECT id, project_id, position, title FROM chapters WHERE id = ? AND deleted_at IS NULL",
        (chapter_id,),
    ).fetchone()
    return Chapter(**row) if row else None


def previous_chapter(conn: sqlite3.Connection, chapter_id: int) -> Chapter | None:
    """The chapter just before ``chapter_id`` in the same project, if any."""
    row = conn.execute(
        "SELECT p.id, p.project_id, p.position, p.title FROM chapters c "
        "JOIN chapters p ON p.project_id = c.project_id AND p.position < c.position "
        "AND p.deleted_at IS NULL "
        "WHERE c.id = ? ORDER BY p.position DESC LIMIT 1",
        (chapter_id,),
    ).fetchone()
    return Chapter(**row) if row else None


def list_chapters(conn: sqlite3.Connection, project_id: int) -> list[Chapter]:
    rows = conn.execute(
        "SELECT id, project_id, position, title FROM chapters "
        "WHERE project_id = ? AND deleted_at IS NULL "
        "ORDER BY position",
        (project_id,),
    ).fetchall()
    return [Chapter(**r) for r in rows]


_SEGMENT_COLS = (
    "id, chapter_id, position, kind, source_text, machine_text, final_text, status, error, "
    "glossary_warning, gender_warning"
)


def _segment(row: sqlite3.Row) -> Segment:
    data = dict(row)
    for key in ("glossary_warning", "gender_warning"):  # JSON lists stored as text
        data[key] = json.loads(data[key]) if data[key] else None
    return Segment(**data)


def list_segments(
    conn: sqlite3.Connection,
    chapter_id: int,
    status: Status | Iterable[Status] | None = None,
) -> list[Segment]:
    """Segments of a chapter in order, optionally filtered by one or more statuses."""
    sql = f"SELECT {_SEGMENT_COLS} FROM segments WHERE chapter_id = ? AND deleted_at IS NULL"
    params: tuple = (chapter_id,)
    if status:
        wanted = (status,) if isinstance(status, str) else tuple(status)
        sql += f" AND status IN ({', '.join('?' * len(wanted))})"
        params += wanted
    rows = conn.execute(sql + " ORDER BY position", params).fetchall()
    return [_segment(r) for r in rows]


def get_segment(conn: sqlite3.Connection, segment_id: int) -> Segment | None:
    row = conn.execute(
        f"SELECT {_SEGMENT_COLS} FROM segments WHERE id = ? AND deleted_at IS NULL",
        (segment_id,),
    ).fetchone()
    return _segment(row) if row else None


def save_machine_text(
    conn: sqlite3.Connection,
    segment_id: int,
    text: str,
    glossary_warning: Sequence[str] | None = None,
    gender_warning: Sequence[str] | None = None,
    model: str | None = None,
) -> None:
    """Store a machine draft (committed immediately) with a revision row (source
    "model") if the machine text changed, clear any error and set or clear the
    warnings. Segments already edited/approved by a human
    keep their status, so re-translation never silently overrides human work."""

    def as_json(items: Sequence[str] | None) -> str | None:
        return json.dumps(list(items), ensure_ascii=False) if items else None

    with conn:
        old = conn.execute(
            "SELECT machine_text FROM segments WHERE id = ?", (segment_id,)
        ).fetchone()
        if old is not None and old["machine_text"] != text:
            _add_revision(conn, segment_id, old["machine_text"], text, "model", model)
        conn.execute(
            "UPDATE segments SET machine_text = ?, error = NULL, glossary_warning = ?, "
            "gender_warning = ?, "
            "updated_at = datetime('now'), "
            "status = CASE WHEN status IN ('pending', 'failed') THEN 'machine_draft' "
            "ELSE status END "
            "WHERE id = ?",
            (text, as_json(glossary_warning), as_json(gender_warning), segment_id),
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
    """Record a human edit and set the status. A revision row (source "user") is
    written whenever the displayed text actually changes."""
    if status not in STATUSES:
        raise ValueError(f"invalid status {status!r}")
    with conn:
        row = conn.execute(
            "SELECT final_text, machine_text FROM segments WHERE id = ?", (segment_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"segment {segment_id} not found")
        before = _displayed(row)
        if before != text:  # every change of text is recorded (source "user")
            _add_revision(conn, segment_id, before, text, "user")
        conn.execute(
            "UPDATE segments SET final_text = ?, status = ?, updated_at = datetime('now') "
            "WHERE id = ?",
            (text, status, segment_id),
        )


def _displayed(row: sqlite3.Row) -> str | None:
    return row["final_text"] if row["final_text"] is not None else row["machine_text"]


def _add_revision(
    conn: sqlite3.Connection,
    segment_id: int,
    before: str | None,
    after: str | None,
    source: str,
    model: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO revisions (segment_id, before, after, source, model) VALUES (?, ?, ?, ?, ?)",
        (segment_id, before, after, source, model),
    )


def set_status(conn: sqlite3.Connection, segment_id: int, status: Status) -> None:
    """Change only the status (e.g. approve without editing)."""
    if status not in STATUSES:
        raise ValueError(f"invalid status {status!r}")
    with conn:
        cur = conn.execute(
            "UPDATE segments SET status = ?, updated_at = datetime('now') WHERE id = ?",
            (status, segment_id),
        )
    if cur.rowcount == 0:
        raise KeyError(f"segment {segment_id} not found")


def replace_with_machine_text(
    conn: sqlite3.Connection,
    segment_id: int,
    text: str,
    model: str,
    warnings: Sequence[str] | None = None,
    gender: Sequence[str] | None = None,
) -> None:
    """Explicit re-translation of one segment: the new machine text replaces what
    was displayed (a human final text is cleared, but kept in the revisions) and
    the status returns to machine_draft."""
    with conn:
        row = conn.execute(
            "SELECT final_text, machine_text FROM segments WHERE id = ?", (segment_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"segment {segment_id} not found")
        _add_revision(conn, segment_id, _displayed(row), text, "model", model)
        conn.execute(
            "UPDATE segments SET machine_text = ?, final_text = NULL, status = 'machine_draft', "
            "error = NULL, glossary_warning = ?, gender_warning = ?, updated_at = datetime('now') "
            "WHERE id = ?",
            (
                text,
                json.dumps(list(warnings), ensure_ascii=False) if warnings else None,
                json.dumps(list(gender), ensure_ascii=False) if gender else None,
                segment_id,
            ),
        )


def list_revisions(conn: sqlite3.Connection, segment_id: int) -> list[Revision]:
    rows = conn.execute(
        "SELECT id, segment_id, before, after, created_at, source, model FROM revisions "
        "WHERE segment_id = ? ORDER BY id",
        (segment_id,),
    ).fetchall()
    return [Revision(**r) for r in rows]


# --- chapter images and progress (desktop UI) ------------------------------------


def set_chapter_image(conn: sqlite3.Connection, chapter_id: int, file_name: str | None) -> None:
    with conn:
        conn.execute("UPDATE chapters SET source_image = ? WHERE id = ?", (file_name, chapter_id))


def chapter_image(conn: sqlite3.Connection, chapter_id: int) -> str | None:
    row = conn.execute("SELECT source_image FROM chapters WHERE id = ?", (chapter_id,)).fetchone()
    return row["source_image"] if row else None


@dataclass
class ChapterProgress:
    id: int
    position: int
    title: str
    has_image: bool
    created_at: str = ""
    total: int = 0
    counts: dict[str, int] = field(default_factory=dict)  # status -> segments

    @property
    def approved(self) -> bool:
        return self.total > 0 and self.counts.get("approved", 0) == self.total


def project_progress(conn: sqlite3.Connection, project_id: int) -> list[ChapterProgress]:
    """Per chapter, in order: number of segments by status."""
    rows = conn.execute(
        "SELECT c.id, c.position, c.title, c.source_image, c.created_at, s.status, "
        "COUNT(s.id) AS n FROM chapters c "
        "LEFT JOIN segments s ON s.chapter_id = c.id AND s.deleted_at IS NULL "
        "WHERE c.project_id = ? AND c.deleted_at IS NULL "
        "GROUP BY c.id, s.status ORDER BY c.position",
        (project_id,),
    ).fetchall()
    chapters: dict[int, ChapterProgress] = {}
    for r in rows:
        ch = chapters.setdefault(
            r["id"],
            ChapterProgress(
                r["id"], r["position"], r["title"], bool(r["source_image"]), r["created_at"]
            ),
        )
        if r["status"] is not None:
            ch.counts[r["status"]] = r["n"]
            ch.total += r["n"]
    return list(chapters.values())


@dataclass(frozen=True)
class LastEdit:
    project_id: int
    chapter_id: int
    chapter_title: str
    segment_id: int
    at: str


def last_user_edit(conn: sqlite3.Connection, project_id: int | None = None) -> LastEdit | None:
    """The most recent human edit, overall or within one project."""
    sql = (
        "SELECT c.project_id, c.id AS chapter_id, c.title AS chapter_title, "
        "s.id AS segment_id, r.created_at AS at FROM revisions r "
        "JOIN segments s ON s.id = r.segment_id JOIN chapters c ON c.id = s.chapter_id "
        "WHERE r.source = 'user' AND s.deleted_at IS NULL AND c.deleted_at IS NULL"
    )
    params: tuple = ()
    if project_id is not None:
        sql += " AND c.project_id = ?"
        params = (project_id,)
    row = conn.execute(sql + " ORDER BY r.id DESC LIMIT 1", params).fetchone()
    return LastEdit(**row) if row else None


# --- soft delete and editing a chapter's segments ----------------------------------


def delete_chapter(conn: sqlite3.Connection, chapter_id: int) -> None:
    """Hide a chapter everywhere. Its rows and revisions are kept (Phase 5 data)."""
    with conn:
        cur = conn.execute(
            "UPDATE chapters SET deleted_at = datetime('now') WHERE id = ? AND deleted_at IS NULL",
            (chapter_id,),
        )
    if cur.rowcount == 0:
        raise KeyError(f"chapter {chapter_id} not found")


def delete_segment(conn: sqlite3.Connection, segment_id: int) -> None:
    """Hide a segment everywhere. Its row and revisions are kept (Phase 5 data)."""
    with conn:
        cur = conn.execute(
            "UPDATE segments SET deleted_at = datetime('now'), updated_at = datetime('now') "
            "WHERE id = ? AND deleted_at IS NULL",
            (segment_id,),
        )
    if cur.rowcount == 0:
        raise KeyError(f"segment {segment_id} not found")


def insert_segment(
    conn: sqlite3.Connection,
    chapter_id: int,
    source_text: str,
    after_segment_id: int | None = None,
    at_start: bool = False,
) -> Segment:
    """Add a pending segment to a chapter: after ``after_segment_id``, at the start,
    or (default) at the end. Later segments move down by one position."""
    text = source_text.strip()
    if not text:
        raise ValueError("source_text must not be empty")
    with conn:
        if at_start:
            position = 0
        elif after_segment_id is not None:
            row = conn.execute(
                "SELECT position FROM segments WHERE id = ? AND chapter_id = ? "
                "AND deleted_at IS NULL",
                (after_segment_id, chapter_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"segment {after_segment_id} not in chapter {chapter_id}")
            position = row["position"] + 1
        else:
            position = conn.execute(
                "SELECT COALESCE(MAX(position) + 1, 0) FROM segments WHERE chapter_id = ?",
                (chapter_id,),
            ).fetchone()[0]
        # Shift later positions by one in two steps, so UNIQUE(chapter_id, position)
        # never sees a duplicate (hidden segments move too, keeping the order).
        conn.execute(
            "UPDATE segments SET position = -position - 1 WHERE chapter_id = ? AND position >= ?",
            (chapter_id, position),
        )
        conn.execute(
            "UPDATE segments SET position = -position WHERE chapter_id = ? AND position < 0",
            (chapter_id,),
        )
        cur = conn.execute(
            "INSERT INTO segments (chapter_id, position, kind, source_text) VALUES (?, ?, ?, ?)",
            (chapter_id, position, classify(text), text),
        )
    segment = get_segment(conn, cur.lastrowid)
    assert segment is not None
    return segment
