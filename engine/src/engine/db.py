"""SQLite storage. One database file per user.

Schema changes are plain-SQL migrations applied in order; the current version is
stored in ``PRAGMA user_version``. To change the schema, append a new string to
``MIGRATIONS`` — never edit an existing one.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal

from engine.search import fold_ar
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
    # 7 — chapter management: source type, last change, trash purge; per-page
    # sources (images, PDF pages); deleted segments leave the ordering (their
    # place is remembered for undo); revisions record deletes/restores.
    """
    ALTER TABLE chapters ADD COLUMN source_type TEXT;  -- text|txt|docx|epub|pdf|image|mixed
    ALTER TABLE chapters ADD COLUMN updated_at TEXT;
    ALTER TABLE chapters ADD COLUMN purged_at TEXT;    -- left the trash; rows kept (Phase 5)
    UPDATE chapters SET source_type = 'image' WHERE source_image IS NOT NULL;
    UPDATE chapters SET updated_at = COALESCE(
        (SELECT MAX(s.updated_at) FROM segments s WHERE s.chapter_id = chapters.id), created_at);

    CREATE TABLE chapter_sources (
        id            INTEGER PRIMARY KEY,
        chapter_id    INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
        page_no       INTEGER NOT NULL,          -- 1-based, in reading order
        original_name TEXT NOT NULL DEFAULT '',  -- file the page came from
        file_name     TEXT,                      -- page image in <data dir>/images, if any
        method        TEXT NOT NULL,             -- text (extracted) | ocr (vision model)
        UNIQUE (chapter_id, page_no)
    );
    INSERT INTO chapter_sources (chapter_id, page_no, file_name, method)
        SELECT id, 1, source_image, 'ocr' FROM chapters WHERE source_image IS NOT NULL;

    ALTER TABLE segments ADD COLUMN deleted_position INTEGER;
    -- hidden segments move out of the ordering (position = -id; ids < 1e9)
    UPDATE segments SET deleted_position = position, position = -id WHERE deleted_at IS NOT NULL;

    ALTER TABLE revisions ADD COLUMN action TEXT NOT NULL DEFAULT 'edit';  -- edit|deleted|restored
    ALTER TABLE revisions ADD COLUMN source_snapshot TEXT;  -- source text when deleted/restored

    CREATE TRIGGER segments_touch_chapter_insert AFTER INSERT ON segments
    BEGIN UPDATE chapters SET updated_at = datetime('now') WHERE id = NEW.chapter_id; END;
    CREATE TRIGGER segments_touch_chapter_update AFTER UPDATE ON segments
    BEGIN UPDATE chapters SET updated_at = datetime('now') WHERE id = NEW.chapter_id; END;
    """,
    # 8 — learning from edits (Phase 5): embeddings of approved sources for example
    # retrieval, and substitutions learned from the user's edits (suggestions).
    """
    CREATE TABLE segment_embeddings (
        segment_id  INTEGER PRIMARY KEY REFERENCES segments(id) ON DELETE CASCADE,
        model       TEXT NOT NULL,
        dim         INTEGER NOT NULL,
        vector      BLOB NOT NULL,      -- float32 little-endian, L2-normalised
        text_hash   TEXT NOT NULL,      -- sha1 of the embedded source text
        created_at  TEXT NOT NULL DEFAULT (datetime('now'))
    );

    CREATE TABLE learned_suggestions (
        id          INTEGER PRIMARY KEY,
        project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        key         TEXT NOT NULL,      -- normalised "machine→final"
        kind        TEXT NOT NULL,      -- glossary | phrasebook | style
        machine_ar  TEXT NOT NULL,      -- what the model wrote
        final_ar    TEXT NOT NULL,      -- what the user wrote instead
        en          TEXT,               -- English word/phrase common to the sources
        count       INTEGER NOT NULL,   -- segments with this substitution
        examples    TEXT NOT NULL DEFAULT '[]',  -- JSON list of segment ids
        status      TEXT NOT NULL DEFAULT 'suggested',
        created_at  TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at  TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE (project_id, key)
    );
    CREATE TRIGGER learned_valid_insert BEFORE INSERT ON learned_suggestions
    WHEN NEW.kind NOT IN ('glossary', 'phrasebook', 'style')
      OR NEW.status NOT IN ('approved', 'suggested', 'rejected')
    BEGIN SELECT RAISE(ABORT, 'invalid learned suggestion kind or status'); END;
    CREATE TRIGGER learned_valid_update BEFORE UPDATE ON learned_suggestions
    WHEN NEW.kind NOT IN ('glossary', 'phrasebook', 'style')
      OR NEW.status NOT IN ('approved', 'suggested', 'rejected')
    BEGIN SELECT RAISE(ABORT, 'invalid learned suggestion kind or status'); END;
    """,
    # 9 — learned suggestions that correct an approved character/term form: kind
    # 'update' names the entry and its old and proposed Arabic forms.
    """
    ALTER TABLE learned_suggestions ADD COLUMN target_kind TEXT;  -- characters | glossary
    ALTER TABLE learned_suggestions ADD COLUMN target_id INTEGER;
    ALTER TABLE learned_suggestions ADD COLUMN target_en TEXT;    -- name, alias or term
    ALTER TABLE learned_suggestions ADD COLUMN target_old TEXT;   -- approved Arabic form
    ALTER TABLE learned_suggestions ADD COLUMN target_new TEXT;   -- proposed Arabic form
    DROP TRIGGER learned_valid_insert;
    DROP TRIGGER learned_valid_update;
    CREATE TRIGGER learned_valid_insert BEFORE INSERT ON learned_suggestions
    WHEN NEW.kind NOT IN ('glossary', 'phrasebook', 'style', 'update')
      OR NEW.status NOT IN ('approved', 'suggested', 'rejected')
      OR (NEW.kind = 'update') != (COALESCE(NEW.target_kind, '') IN ('characters', 'glossary'))
    BEGIN SELECT RAISE(ABORT, 'invalid learned suggestion kind, status or target'); END;
    CREATE TRIGGER learned_valid_update BEFORE UPDATE ON learned_suggestions
    WHEN NEW.kind NOT IN ('glossary', 'phrasebook', 'style', 'update')
      OR NEW.status NOT IN ('approved', 'suggested', 'rejected')
      OR (NEW.kind = 'update') != (COALESCE(NEW.target_kind, '') IN ('characters', 'glossary'))
    BEGIN SELECT RAISE(ABORT, 'invalid learned suggestion kind, status or target'); END;
    """,
    # 10 — full-text search across chapters (FTS5). English source with unicode61
    # (prefix queries); the displayed Arabic folded by lt_fold_ar() (diacritics,
    # alef/hamza, taa marbuta, alef maqsura; registered by connect()) with the
    # trigram tokenizer, so a word is found inside و/ب/ال-prefixed forms. Rows are
    # keyed by segment id and kept in sync by triggers; deleted segments and
    # chapters are filtered at query time. A future rebuild of `segments` must
    # recreate these triggers.
    """
    CREATE VIRTUAL TABLE search_en USING fts5(en, tokenize = 'unicode61 remove_diacritics 2');
    CREATE VIRTUAL TABLE search_ar USING fts5(ar, tokenize = 'trigram');
    INSERT INTO search_en (rowid, en) SELECT id, source_text FROM segments;
    INSERT INTO search_ar (rowid, ar)
        SELECT id, lt_fold_ar(COALESCE(final_text, machine_text, '')) FROM segments;
    CREATE TRIGGER segments_search_insert AFTER INSERT ON segments BEGIN
        INSERT INTO search_en (rowid, en) VALUES (NEW.id, NEW.source_text);
        INSERT INTO search_ar (rowid, ar)
            VALUES (NEW.id, lt_fold_ar(COALESCE(NEW.final_text, NEW.machine_text, '')));
    END;
    CREATE TRIGGER segments_search_update
    AFTER UPDATE OF source_text, machine_text, final_text ON segments BEGIN
        DELETE FROM search_en WHERE rowid = OLD.id;
        DELETE FROM search_ar WHERE rowid = OLD.id;
        INSERT INTO search_en (rowid, en) VALUES (NEW.id, NEW.source_text);
        INSERT INTO search_ar (rowid, ar)
            VALUES (NEW.id, lt_fold_ar(COALESCE(NEW.final_text, NEW.machine_text, '')));
    END;
    CREATE TRIGGER segments_search_delete AFTER DELETE ON segments BEGIN
        DELETE FROM search_en WHERE rowid = OLD.id;
        DELETE FROM search_ar WHERE rowid = OLD.id;
    END;
    """,
    # 11: projects can be deleted (trash, like chapters): deleting one moves its
    # visible chapters to the trash with the same deleted_at, so restoring it brings
    # back exactly those. Nothing is ever removed (learning data).
    """
    ALTER TABLE projects ADD COLUMN deleted_at TEXT;
    ALTER TABLE projects ADD COLUMN purged_at TEXT;
    """,
    # 12: the user's own Arabic translation of a chapter, kept as given until it is
    # aligned with the English paragraphs and approved (``engine.align``).
    """
    CREATE TABLE chapter_references (
        chapter_id INTEGER PRIMARY KEY REFERENCES chapters(id),
        text TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        applied_at TEXT
    );
    """,
]


MIGRATION_WAIT_MS = 60_000  # another engine may be migrating the same library


class DatabaseTooNewError(RuntimeError):
    """The database was written by a newer version of the app."""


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
    action: str = "edit"  # edit | deleted | restored
    source_snapshot: str | None = None  # source text, for deleted/restored


def connect(path: Path | str) -> sqlite3.Connection:
    """Open (creating if needed) the database at ``path`` and apply migrations.
    Pass ``":memory:"`` for an in-memory database."""
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.row_factory = sqlite3.Row
        # used by the search-index triggers (migration 10)
        conn.create_function("lt_fold_ar", 1, fold_ar, deterministic=True)
        conn.execute("PRAGMA foreign_keys = ON")
        migrate(conn, backup_of=None if path == ":memory:" else Path(path))
    except BaseException:
        conn.close()  # an open file is locked on Windows
        raise
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def backup(conn: sqlite3.Connection, dest: Path) -> Path:
    """Consistent copy of the open database (SQLite online backup)."""
    with closing(sqlite3.connect(dest)) as target:
        conn.backup(target)
    return dest


def _statements(sql: str) -> Iterator[str]:
    """The statements of a migration script (triggers contain ``;``)."""
    pending = ""
    for part in sql.split(";"):
        pending += part + ";"
        if sqlite3.complete_statement(pending):
            yield pending
            pending = ""


def migrate(conn: sqlite3.Connection, backup_of: Path | None = None) -> None:
    """Apply pending migrations, each in its own transaction.

    With ``backup_of`` (the database file), an existing database is first copied
    to ``<name>.bak-v<old version>-<timestamp>`` next to it.

    Each migration takes the write lock and checks the version again, so two
    engines opening the same library at once don't both apply it.

    Foreign keys are switched off meanwhile (the SQLite-recommended way to
    rebuild a table): otherwise dropping a table would cascade-delete rows that
    reference it, e.g. revisions.
    """
    current = schema_version(conn)
    if current > len(MIGRATIONS):
        raise DatabaseTooNewError(
            f"this library was written by a newer version of the app (schema {current}, "
            f"this version supports up to {len(MIGRATIONS)}); update the app to open it"
        )
    if current == len(MIGRATIONS):
        return
    if backup_of is not None and current > 0:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup(conn, backup_of.with_name(f"{backup_of.name}.bak-v{current}-{stamp}"))
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(f"PRAGMA busy_timeout = {MIGRATION_WAIT_MS}")
    try:
        for version, sql in enumerate(MIGRATIONS[current:], start=current + 1):
            conn.execute("BEGIN IMMEDIATE")
            with conn:  # commits, or rolls the whole migration back
                if schema_version(conn) >= version:
                    continue  # another engine did it while we waited
                for statement in _statements(sql):
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {version}")
                broken = conn.execute("PRAGMA foreign_key_check").fetchall()
                if broken:
                    raise sqlite3.IntegrityError(
                        f"migration {version} broke foreign keys: {broken}"
                    )
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")


# --- projects ---------------------------------------------------------------


_PROJECT_COLS = "id, title, created_at, original_title, author"
TRASH_DAYS = 30  # deleted chapters and projects can be restored for this long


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
    """A visible project (not in the trash)."""
    row = conn.execute(
        f"SELECT {_PROJECT_COLS} FROM projects WHERE id = ? AND deleted_at IS NULL",
        (project_id,),
    ).fetchone()
    return Project(**row) if row else None


def list_projects(conn: sqlite3.Connection) -> list[Project]:
    rows = conn.execute(
        f"SELECT {_PROJECT_COLS} FROM projects WHERE deleted_at IS NULL ORDER BY id"
    ).fetchall()
    return [Project(**r) for r in rows]


def update_project(
    conn: sqlite3.Connection,
    project_id: int,
    *,
    title: str | None = None,
    original_title: str | None = None,
    author: str | None = None,
) -> Project:
    """Change a visible project's title, original title or author (None: unchanged)."""
    changes = {
        k: v.strip()
        for k, v in (("title", title), ("original_title", original_title), ("author", author))
        if v is not None
    }
    if changes.get("title") == "":
        raise ValueError("the title can't be empty")
    with conn:
        if changes:
            sets = ", ".join(f"{k} = ?" for k in changes)
            conn.execute(
                f"UPDATE projects SET {sets} WHERE id = ? AND deleted_at IS NULL",
                [*changes.values(), project_id],
            )
    project = get_project(conn, project_id)
    if project is None:
        raise KeyError(f"project {project_id} not found")
    return project


def delete_project(conn: sqlite3.Connection, project_id: int) -> None:
    """Move a project to the trash with its visible chapters (rows, memory and
    revisions kept). Its chapters get the project's deleted_at, which tells them
    apart from chapters that were already in the trash."""
    with write_transaction(conn):
        # milliseconds: chapters deleted on their own have whole seconds, so a chapter
        # deleted just before its project can't share this stamp
        stamp = conn.execute("SELECT strftime('%Y-%m-%d %H:%M:%f', 'now')").fetchone()[0]
        cur = conn.execute(
            "UPDATE projects SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
            (stamp, project_id),
        )
        if cur.rowcount == 0:
            raise KeyError(f"project {project_id} not found")
        conn.execute(
            "UPDATE chapters SET deleted_at = ? WHERE project_id = ? AND deleted_at IS NULL",
            (stamp, project_id),
        )


def restore_project(conn: sqlite3.Connection, project_id: int) -> Project:
    """Take a project out of the trash, with the chapters deleted along with it."""
    with write_transaction(conn):
        row = conn.execute(
            "SELECT deleted_at FROM projects WHERE id = ? "
            "AND deleted_at IS NOT NULL AND purged_at IS NULL",
            (project_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"project {project_id} is not in the trash")
        conn.execute(
            "UPDATE chapters SET deleted_at = NULL WHERE project_id = ? AND deleted_at = ? "
            "AND purged_at IS NULL",
            (project_id, row[0]),
        )
        conn.execute("UPDATE projects SET deleted_at = NULL WHERE id = ?", (project_id,))
    project = get_project(conn, project_id)
    assert project is not None
    return project


@dataclass(frozen=True)
class TrashedProject:
    id: int
    title: str
    deleted_at: str
    days_left: int
    chapters: int


def list_deleted_projects(conn: sqlite3.Connection, days: int = TRASH_DAYS) -> list[TrashedProject]:
    rows = conn.execute(
        "SELECT p.id, p.title, p.deleted_at, "
        "CAST(ROUND(? - (julianday('now') - julianday(p.deleted_at))) AS INTEGER) AS days_left, "
        "(SELECT COUNT(*) FROM chapters c WHERE c.project_id = p.id "
        " AND c.deleted_at = p.deleted_at AND c.purged_at IS NULL) AS chapters "
        "FROM projects p WHERE p.deleted_at IS NOT NULL AND p.purged_at IS NULL "
        "ORDER BY p.deleted_at DESC, p.id DESC",
        (days,),
    ).fetchall()
    return [TrashedProject(**{**dict(r), "days_left": max(0, r["days_left"])}) for r in rows]


# --- chapters & segments ----------------------------------------------------


def create_chapter(
    conn: sqlite3.Connection,
    project_id: int,
    title: str,
    segments: Iterable[SourceSegment],
    source_type: str | None = None,
) -> Chapter:
    """Insert a chapter (appended after existing ones) with its source segments."""
    with conn:
        position = conn.execute(
            "SELECT COALESCE(MAX(position) + 1, 0) FROM chapters WHERE project_id = ?",
            (project_id,),
        ).fetchone()[0]
        cur = conn.execute(
            "INSERT INTO chapters (project_id, position, title, source_type, updated_at) "
            "VALUES (?, ?, ?, ?, datetime('now'))",
            (project_id, position, title, source_type),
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
    action: str = "edit",
    source_snapshot: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO revisions (segment_id, before, after, source, model, action, source_snapshot) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (segment_id, before, after, source, model, action, source_snapshot),
    )


def set_reference(conn: sqlite3.Connection, chapter_id: int, text: str) -> None:
    """Store (or replace) the user's own translation of a chapter."""
    with conn:
        conn.execute(
            "INSERT INTO chapter_references (chapter_id, text) VALUES (?, ?) "
            "ON CONFLICT(chapter_id) DO UPDATE SET text = excluded.text, "
            "created_at = datetime('now'), applied_at = NULL",
            (chapter_id, text),
        )


def get_reference(conn: sqlite3.Connection, chapter_id: int) -> sqlite3.Row | None:
    """``text``, ``created_at`` and ``applied_at`` of a chapter's own translation."""
    return conn.execute(
        "SELECT text, created_at, applied_at FROM chapter_references WHERE chapter_id = ?",
        (chapter_id,),
    ).fetchone()


def mark_reference_applied(conn: sqlite3.Connection, chapter_id: int) -> None:
    with conn:
        conn.execute(
            "UPDATE chapter_references SET applied_at = datetime('now') WHERE chapter_id = ?",
            (chapter_id,),
        )


def add_revision(
    conn: sqlite3.Connection,
    segment_id: int,
    before: str | None,
    after: str | None,
    source: str,
    model: str | None = None,
) -> None:
    """A text revision written by a caller that changes a segment's text itself
    (inside its own transaction), e.g. ``memory.rename``."""
    _add_revision(conn, segment_id, before, after, source, model)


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
        "SELECT id, segment_id, before, after, created_at, source, model, action, "
        "source_snapshot FROM revisions "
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


# --- chapter management: trash, sources, inserting/deleting segments ---------------

_SHIFT = 1_000_000_000  # temporary offset; hidden segments sit at -id (> -1e9)


@contextmanager
def write_transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """BEGIN IMMEDIATE: take the write lock before reading positions, so concurrent
    inserts/deletes in the same chapter can't both use a stale position."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def _shift(conn: sqlite3.Connection, chapter_id: int, from_position: int, delta: int) -> None:
    """Move visible segments at ``from_position`` and after by ``delta``. Two steps
    through a negative range, so UNIQUE(chapter_id, position) never sees a clash."""
    conn.execute(
        "UPDATE segments SET position = -(position + ?) - ? "
        "WHERE chapter_id = ? AND deleted_at IS NULL AND position >= ?",
        (delta, _SHIFT, chapter_id, from_position),
    )
    conn.execute(
        "UPDATE segments SET position = -(position + ?) "
        "WHERE chapter_id = ? AND deleted_at IS NULL AND position <= ?",
        (_SHIFT, chapter_id, -_SHIFT),
    )


def insert_segment(
    conn: sqlite3.Connection,
    chapter_id: int,
    source_text: str,
    after_segment_id: int | None = None,
    final_text: str | None = None,
) -> Segment:
    """Insert a segment after ``after_segment_id`` (None: at the top) and renumber
    the following ones, in one transaction. With ``final_text`` the segment starts
    as a human translation ("edited", with a revision); otherwise it is pending."""
    text = source_text.strip()
    if not text:
        raise ValueError("source_text must not be empty")
    human = final_text is not None and final_text.strip() != ""
    with write_transaction(conn):
        if after_segment_id is None:
            position = 0
        else:
            row = conn.execute(
                "SELECT position FROM segments WHERE id = ? AND chapter_id = ? "
                "AND deleted_at IS NULL",
                (after_segment_id, chapter_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"segment {after_segment_id} not in chapter {chapter_id}")
            position = row["position"] + 1
        _shift(conn, chapter_id, position, +1)
        cur = conn.execute(
            "INSERT INTO segments (chapter_id, position, kind, source_text, final_text, status) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                chapter_id,
                position,
                classify(text),
                text,
                final_text if human else None,
                "edited" if human else "pending",
            ),
        )
        if human:
            _add_revision(conn, cur.lastrowid, None, final_text, "user")
    segment = get_segment(conn, cur.lastrowid)
    assert segment is not None
    return segment


def delete_segment(conn: sqlite3.Connection, segment_id: int) -> None:
    """Remove a segment from its chapter and renumber the following ones. The row
    stays (hidden), with a revision "deleted" holding its source and translation,
    so it can be restored."""
    with write_transaction(conn):
        row = conn.execute(
            "SELECT chapter_id, position, source_text, final_text, machine_text FROM segments "
            "WHERE id = ? AND deleted_at IS NULL",
            (segment_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"segment {segment_id} not found")
        _add_revision(
            conn,
            segment_id,
            _displayed(row),
            None,
            "user",
            action="deleted",
            source_snapshot=row["source_text"],
        )
        conn.execute(
            "UPDATE segments SET deleted_at = datetime('now'), deleted_position = position, "
            "position = -id, updated_at = datetime('now') WHERE id = ?",
            (segment_id,),
        )
        _shift(conn, row["chapter_id"], row["position"] + 1, -1)


def restore_segment(conn: sqlite3.Connection, segment_id: int) -> Segment:
    """Undo a delete: put the segment back at its old place (or at the end if the
    chapter got shorter meanwhile) and renumber."""
    with write_transaction(conn):
        row = conn.execute(
            "SELECT chapter_id, deleted_position, source_text, final_text, machine_text "
            "FROM segments WHERE id = ? AND deleted_at IS NOT NULL",
            (segment_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"deleted segment {segment_id} not found")
        end = conn.execute(
            "SELECT COALESCE(MAX(position) + 1, 0) FROM segments "
            "WHERE chapter_id = ? AND deleted_at IS NULL",
            (row["chapter_id"],),
        ).fetchone()[0]
        position = min(row["deleted_position"] or 0, end)
        _shift(conn, row["chapter_id"], position, +1)
        conn.execute(
            "UPDATE segments SET deleted_at = NULL, deleted_position = NULL, position = ?, "
            "updated_at = datetime('now') WHERE id = ?",
            (position, segment_id),
        )
        _add_revision(
            conn,
            segment_id,
            None,
            _displayed(row),
            "user",
            action="restored",
            source_snapshot=row["source_text"],
        )
    segment = get_segment(conn, segment_id)
    assert segment is not None
    return segment


def delete_chapter(conn: sqlite3.Connection, chapter_id: int) -> None:
    """Move a chapter to the trash (hidden everywhere; rows and revisions kept)."""
    with conn:
        cur = conn.execute(
            "UPDATE chapters SET deleted_at = datetime('now') WHERE id = ? AND deleted_at IS NULL",
            (chapter_id,),
        )
    if cur.rowcount == 0:
        raise KeyError(f"chapter {chapter_id} not found")


def restore_chapter(conn: sqlite3.Connection, chapter_id: int) -> Chapter:
    """Take a chapter out of the trash (not possible once purged)."""
    with conn:
        cur = conn.execute(
            "UPDATE chapters SET deleted_at = NULL WHERE id = ? "
            "AND deleted_at IS NOT NULL AND purged_at IS NULL "
            "AND project_id IN (SELECT id FROM projects WHERE deleted_at IS NULL)",
            (chapter_id,),
        )
    if cur.rowcount == 0:
        raise KeyError(f"chapter {chapter_id} is not in the trash")
    chapter = get_chapter(conn, chapter_id)
    assert chapter is not None
    return chapter


@dataclass(frozen=True)
class TrashedChapter:
    id: int
    project_id: int
    title: str
    deleted_at: str
    days_left: int


def list_trash(
    conn: sqlite3.Connection, project_id: int, days: int = TRASH_DAYS
) -> list[TrashedChapter]:
    rows = conn.execute(
        "SELECT id, project_id, title, deleted_at, "
        "CAST(ROUND(? - (julianday('now') - julianday(deleted_at))) AS INTEGER) AS days_left "
        "FROM chapters WHERE project_id = ? AND deleted_at IS NOT NULL AND purged_at IS NULL "
        "ORDER BY deleted_at DESC, id DESC",
        (days, project_id),
    ).fetchall()
    return [TrashedChapter(**{**dict(r), "days_left": max(0, r["days_left"])}) for r in rows]


def purge_trash(conn: sqlite3.Connection, days: int = TRASH_DAYS) -> list[str]:
    """Empty the trash of chapters (and projects) deleted more than ``days`` ago: they can no
    longer be listed or restored, but their segments and revisions are kept as
    learning data (Phase 5). Returns the page-image file names to delete."""
    with conn:
        ids = [
            r[0]
            for r in conn.execute(
                "SELECT id FROM chapters WHERE deleted_at IS NOT NULL AND purged_at IS NULL "
                "AND julianday('now') - julianday(deleted_at) > ?",
                (days,),
            )
        ]
        conn.execute(
            "UPDATE projects SET purged_at = datetime('now') WHERE deleted_at IS NOT NULL "
            "AND purged_at IS NULL AND julianday('now') - julianday(deleted_at) > ?",
            (days,),
        )
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        files = [
            r[0]
            for r in conn.execute(
                f"SELECT file_name FROM chapter_sources "
                f"WHERE file_name IS NOT NULL AND chapter_id IN ({marks})",
                ids,
            )
        ]
        conn.execute(f"UPDATE chapters SET purged_at = datetime('now') WHERE id IN ({marks})", ids)
        conn.execute(
            f"UPDATE chapter_sources SET file_name = NULL WHERE chapter_id IN ({marks})", ids
        )
        conn.execute(f"UPDATE chapters SET source_image = NULL WHERE id IN ({marks})", ids)
    return files


@dataclass(frozen=True)
class ChapterSource:
    page_no: int
    original_name: str
    file_name: str | None
    method: str  # text (extracted) | ocr (vision model)


def add_chapter_sources(
    conn: sqlite3.Connection, chapter_id: int, sources: Iterable[ChapterSource]
) -> None:
    with conn:
        conn.executemany(
            "INSERT INTO chapter_sources (chapter_id, page_no, original_name, file_name, method) "
            "VALUES (?, ?, ?, ?, ?)",
            [(chapter_id, s.page_no, s.original_name, s.file_name, s.method) for s in sources],
        )


def chapter_sources(conn: sqlite3.Connection, chapter_id: int) -> list[ChapterSource]:
    rows = conn.execute(
        "SELECT page_no, original_name, file_name, method FROM chapter_sources "
        "WHERE chapter_id = ? ORDER BY page_no",
        (chapter_id,),
    ).fetchall()
    return [ChapterSource(**r) for r in rows]


@dataclass(frozen=True)
class ChapterRow:
    """One line of a project's chapter table."""

    number: int  # 1-based, in reading order
    id: int
    title: str
    source_type: str | None
    pages: int
    total: int
    counts: dict[str, int]
    created_at: str
    updated_at: str | None


def list_chapter_rows(conn: sqlite3.Connection, project_id: int) -> list[ChapterRow]:
    chapters = conn.execute(
        "SELECT c.id, c.title, c.source_type, c.created_at, c.updated_at, "
        "(SELECT COUNT(*) FROM chapter_sources cs WHERE cs.chapter_id = c.id) AS pages "
        "FROM chapters c WHERE c.project_id = ? AND c.deleted_at IS NULL ORDER BY c.position",
        (project_id,),
    ).fetchall()
    counts: dict[int, dict[str, int]] = {}
    for r in conn.execute(
        "SELECT s.chapter_id, s.status, COUNT(*) AS n FROM segments s "
        "JOIN chapters c ON c.id = s.chapter_id "
        "WHERE c.project_id = ? AND s.deleted_at IS NULL GROUP BY s.chapter_id, s.status",
        (project_id,),
    ):
        counts.setdefault(r["chapter_id"], {})[r["status"]] = r["n"]
    return [
        ChapterRow(
            number=i,
            id=c["id"],
            title=c["title"],
            source_type=c["source_type"],
            pages=c["pages"],
            total=sum(counts.get(c["id"], {}).values()),
            counts=counts.get(c["id"], {}),
            created_at=c["created_at"],
            updated_at=c["updated_at"],
        )
        for i, c in enumerate(chapters, start=1)
    ]
