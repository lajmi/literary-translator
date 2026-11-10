"""Storage for the per-novel memory: characters, glossary, phrasebook, style rules
and chapter summaries.

Scoping and isolation:
- characters and glossary always belong to one project;
- phrasebook and style rules belong to a project, or are global (project_id None)
  and shared by all novels. A project phrasebook entry overrides a global entry
  with the same English phrase.
Every query is filtered by project_id; nothing crosses projects.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import MISSING, asdict, dataclass, fields, replace
from typing import Any, Literal

Gender = Literal["male", "female", "unknown"]
EntryStatus = Literal["approved", "suggested", "rejected"]
Category = Literal["place", "term", "title", "item", "other"]
Kind = Literal["characters", "glossary", "phrasebook", "style"]

GENDERS: tuple[str, ...] = ("male", "female", "unknown")
STATUSES: tuple[str, ...] = ("approved", "suggested", "rejected")
CATEGORIES: tuple[str, ...] = ("place", "term", "title", "item", "other")
KINDS: tuple[str, ...] = ("characters", "glossary", "phrasebook", "style")
GLOBAL_KINDS: tuple[str, ...] = ("phrasebook", "style")  # may have project_id None


class InvalidEntryError(ValueError):
    """An entry has missing or invalid fields."""


@dataclass(frozen=True)
class Alias:
    en: str
    ar: str


@dataclass(frozen=True)
class Character:
    project_id: int
    name_en: str
    name_ar: str
    gender: Gender = "unknown"
    aliases: tuple[Alias, ...] = ()
    description: str = ""
    first_chapter_id: int | None = None
    status: EntryStatus = "approved"
    notes: str = ""
    id: int | None = None

    def forms(self) -> list[tuple[str, str]]:
        """(English, Arabic) pairs: the name, then every alias."""
        return [(self.name_en, self.name_ar)] + [(a.en, a.ar) for a in self.aliases]


@dataclass(frozen=True)
class Term:
    project_id: int
    term_en: str
    term_ar: str
    category: Category = "other"
    case_sensitive: bool = False
    notes: str = ""
    status: EntryStatus = "approved"
    aliases: tuple[str, ...] = ()  # other accepted Arabic forms, e.g. broken plurals
    id: int | None = None

    def arabic_forms(self) -> tuple[str, ...]:
        return (self.term_ar, *self.aliases)


@dataclass(frozen=True)
class Phrase:
    project_id: int | None
    phrase_en: str
    phrase_ar: str
    variants: tuple[str, ...] = ()  # inflected forms, e.g. ("shrug", "shrugs", "shrugging")
    notes: str = ""
    id: int | None = None

    def forms(self) -> list[str]:
        return [self.phrase_en, *self.variants]


@dataclass(frozen=True)
class StyleRule:
    project_id: int | None
    rule_ar: str
    position: int = 0
    id: int | None = None


@dataclass(frozen=True)
class Summary:
    chapter_id: int
    summary_ar: str
    generated_by_model: str
    created_at: str = ""


Entry = Character | Term | Phrase | StyleRule


@dataclass(frozen=True)
class _Spec:
    table: str
    cls: type
    key: str  # natural key column (unique within a scope); "" if none
    json_cols: tuple[str, ...] = ()
    bool_cols: tuple[str, ...] = ()
    order_by: str = "id"


SPECS: dict[str, _Spec] = {
    "characters": _Spec("characters", Character, "name_en", json_cols=("aliases",)),
    "glossary": _Spec(
        "glossary", Term, "term_en", json_cols=("aliases",), bool_cols=("case_sensitive",)
    ),
    "phrasebook": _Spec("phrasebook", Phrase, "phrase_en", json_cols=("variants",)),
    "style": _Spec("style_rules", StyleRule, "", order_by="position, id"),
}


def kind_of(entry: Entry) -> str:
    return next(k for k, spec in SPECS.items() if isinstance(entry, spec.cls))


def _columns(cls: type) -> list[str]:
    return [f.name for f in fields(cls) if f.name != "id"]


def _to_row(entry: Entry) -> dict[str, Any]:
    spec = SPECS[kind_of(entry)]
    row = {k: v for k, v in asdict(entry).items() if k != "id"}
    for col in spec.json_cols:
        row[col] = json.dumps(row[col], ensure_ascii=False)
    for col in spec.bool_cols:
        row[col] = int(row[col])
    return row


def _from_row(kind: str, row: sqlite3.Row) -> Entry:
    spec = SPECS[kind]
    wanted = {f.name for f in fields(spec.cls)}
    data = {k: row[k] for k in row.keys() if k in wanted}  # noqa: SIM118 (sqlite3.Row)
    if "aliases" in data:
        raw = json.loads(data["aliases"])
        data["aliases"] = tuple(Alias(**a) if isinstance(a, dict) else str(a) for a in raw)
    if "variants" in data:
        data["variants"] = tuple(json.loads(data["variants"]))
    for col in spec.bool_cols:
        data[col] = bool(data[col])
    return spec.cls(**data)


def validate(entry: Entry) -> Entry:
    """Strip whitespace and check required fields / allowed values."""
    if isinstance(entry, Character):
        entry = replace(
            entry,
            name_en=entry.name_en.strip(),
            name_ar=entry.name_ar.strip(),
            aliases=tuple(Alias(a.en.strip(), a.ar.strip()) for a in entry.aliases),
        )
        if not entry.name_en or not entry.name_ar:
            raise InvalidEntryError("a character needs name_en and name_ar")
        if entry.gender not in GENDERS:
            raise InvalidEntryError(f"gender must be one of {GENDERS}")
        if any(not a.en or not a.ar for a in entry.aliases):
            raise InvalidEntryError("every alias needs both en and ar")
    elif isinstance(entry, Term):
        term_ar = entry.term_ar.strip()
        aliases = tuple(dict.fromkeys(a.strip() for a in entry.aliases if a.strip()))
        entry = replace(
            entry,
            term_en=entry.term_en.strip(),
            term_ar=term_ar,
            aliases=tuple(a for a in aliases if a != term_ar),
        )
        if not entry.term_en or not entry.term_ar:
            raise InvalidEntryError("a glossary term needs term_en and term_ar")
        if entry.category not in CATEGORIES:
            raise InvalidEntryError(f"category must be one of {CATEGORIES}")
    elif isinstance(entry, Phrase):
        variants = tuple(dict.fromkeys(v.strip() for v in entry.variants if v.strip()))
        entry = replace(
            entry,
            phrase_en=entry.phrase_en.strip(),
            phrase_ar=entry.phrase_ar.strip(),
            variants=tuple(
                v for v in variants if v.casefold() != entry.phrase_en.strip().casefold()
            ),
        )
        if not entry.phrase_en or not entry.phrase_ar:
            raise InvalidEntryError("a phrase needs phrase_en and phrase_ar")
    elif isinstance(entry, StyleRule):
        entry = replace(entry, rule_ar=entry.rule_ar.strip())
        if not entry.rule_ar:
            raise InvalidEntryError("a style rule needs rule_ar")
    if getattr(entry, "status", "approved") not in STATUSES:
        raise InvalidEntryError(f"status must be one of {STATUSES}")
    if entry.project_id is None and kind_of(entry) not in GLOBAL_KINDS:
        raise InvalidEntryError(f"{kind_of(entry)} entries must belong to a project")
    return entry


def add(conn: sqlite3.Connection, entry: Entry) -> Entry:
    """Insert ``entry``; style rules without a position are appended."""
    entry = validate(entry)
    kind = kind_of(entry)
    spec = SPECS[kind]
    if isinstance(entry, StyleRule) and entry.position <= 0:
        entry = replace(entry, position=_next_position(conn, entry.project_id))
    row = _to_row(entry)
    cols = ", ".join(row)
    try:
        with conn:
            cur = conn.execute(
                f"INSERT INTO {spec.table} ({cols}) VALUES ({', '.join('?' * len(row))})",
                tuple(row.values()),
            )
    except sqlite3.IntegrityError as exc:
        raise InvalidEntryError(f"cannot add {kind} entry: {exc}") from exc
    return replace(entry, id=cur.lastrowid)


def get(conn: sqlite3.Connection, kind: str, entry_id: int) -> Entry | None:
    spec = SPECS[kind]
    row = conn.execute(f"SELECT * FROM {spec.table} WHERE id = ?", (entry_id,)).fetchone()
    return _from_row(kind, row) if row else None


def update(conn: sqlite3.Connection, kind: str, entry_id: int, **changes: Any) -> Entry:
    """Change fields of an entry (its project cannot be changed)."""
    current = get(conn, kind, entry_id)
    if current is None:
        raise KeyError(f"{kind} entry {entry_id} not found")
    unknown = set(changes) - set(_columns(SPECS[kind].cls))
    if unknown or "project_id" in changes:
        raise InvalidEntryError(
            f"cannot change {sorted(unknown | ({'project_id'} & set(changes)))}"
        )
    entry = validate(replace(current, **changes))
    row = _to_row(entry)
    try:
        with conn:
            conn.execute(
                f"UPDATE {SPECS[kind].table} SET {', '.join(f'{c} = ?' for c in row)} WHERE id = ?",
                (*row.values(), entry_id),
            )
    except sqlite3.IntegrityError as exc:
        raise InvalidEntryError(f"cannot update {kind} entry: {exc}") from exc
    return entry


def delete(conn: sqlite3.Connection, kind: str, entry_id: int) -> None:
    with conn:
        cur = conn.execute(f"DELETE FROM {SPECS[kind].table} WHERE id = ?", (entry_id,))
    if cur.rowcount == 0:
        raise KeyError(f"{kind} entry {entry_id} not found")


def list_entries(
    conn: sqlite3.Connection,
    kind: str,
    project_id: int | None,
    status: str | None = None,
) -> list[Entry]:
    """Entries of exactly one scope: a project, or global (``project_id=None``,
    phrasebook/style only). See ``effective_*`` for global + project merged."""
    spec = SPECS[kind]
    if project_id is None and kind not in GLOBAL_KINDS:
        raise InvalidEntryError(f"{kind} entries belong to a project; give a project id")
    sql = f"SELECT * FROM {spec.table} WHERE project_id IS ?"
    params: list[Any] = [project_id]
    if status is not None:
        sql += " AND status = ?"
        params.append(status)
    rows = conn.execute(f"{sql} ORDER BY {spec.order_by}", params).fetchall()
    return [_from_row(kind, r) for r in rows]


def find_by_key(
    conn: sqlite3.Connection, kind: str, project_id: int | None, key: str
) -> Entry | None:
    """Look up by natural key (English name/term/phrase), case-insensitively."""
    spec = SPECS[kind]
    row = conn.execute(
        f"SELECT * FROM {spec.table} WHERE project_id IS ? AND {spec.key} = ? COLLATE NOCASE",
        (project_id, key.strip()),
    ).fetchone()
    return _from_row(kind, row) if row else None


def _next_position(conn: sqlite3.Connection, project_id: int | None) -> int:
    return conn.execute(
        "SELECT COALESCE(MAX(position), 0) + 1 FROM style_rules WHERE project_id IS ?",
        (project_id,),
    ).fetchone()[0]


def replace_style_rules(conn: sqlite3.Connection, project_id: int | None, rules: list[str]) -> None:
    """Replace a scope's ordered style rules in one transaction."""
    rules = [r.strip() for r in rules if r.strip()]
    with conn:
        conn.execute("DELETE FROM style_rules WHERE project_id IS ?", (project_id,))
        conn.executemany(
            "INSERT INTO style_rules (project_id, position, rule_ar) VALUES (?, ?, ?)",
            [(project_id, i, r) for i, r in enumerate(rules, start=1)],
        )


# --- merged views used for translation -----------------------------------------


def effective_phrasebook(conn: sqlite3.Connection, project_id: int) -> list[Phrase]:
    """Global phrases plus the project's; a project entry overrides a global one
    with the same English phrase (case-insensitive)."""
    merged: dict[str, Phrase] = {}
    for scope in (None, project_id):
        for p in list_entries(conn, "phrasebook", scope):
            merged[p.phrase_en.casefold()] = p  # type: ignore[union-attr]
    return list(merged.values())  # type: ignore[return-value]


def effective_style_rules(conn: sqlite3.Connection, project_id: int) -> list[StyleRule]:
    """Global rules first, then the project's own, each in order."""
    return [*list_entries(conn, "style", None), *list_entries(conn, "style", project_id)]  # type: ignore[list-item]


# --- chapter summaries ------------------------------------------------------------


def save_summary(conn: sqlite3.Connection, summary: Summary) -> None:
    with conn:
        conn.execute(
            "INSERT INTO chapter_summaries (chapter_id, summary_ar, generated_by_model) "
            "VALUES (?, ?, ?) ON CONFLICT (chapter_id) DO UPDATE SET "
            "summary_ar = excluded.summary_ar, generated_by_model = excluded.generated_by_model, "
            "created_at = datetime('now')",
            (summary.chapter_id, summary.summary_ar, summary.generated_by_model),
        )


def get_summary(conn: sqlite3.Connection, chapter_id: int) -> Summary | None:
    row = conn.execute(
        "SELECT chapter_id, summary_ar, generated_by_model, created_at "
        "FROM chapter_summaries WHERE chapter_id = ?",
        (chapter_id,),
    ).fetchone()
    return Summary(**row) if row else None


# --- plain-dict conversion (CLI, CSV, API) ---------------------------------------


def to_dict(entry: Entry) -> dict[str, Any]:
    """JSON-friendly dict, including ``id`` and ``kind``."""
    data = asdict(entry)
    for key in ("aliases", "variants"):
        if key in data:
            data[key] = list(data[key])
    return {"kind": kind_of(entry), **data}


def from_dict(kind: str, project_id: int | None, data: dict[str, Any]) -> Entry:
    """Build (and validate) an entry of ``kind`` in scope ``project_id``.
    Unknown keys are an error; ``id``/``kind``/``project_id`` in ``data`` are ignored."""
    if kind not in SPECS:
        raise InvalidEntryError(f"unknown kind {kind!r}; expected one of {KINDS}")
    data = {k: v for k, v in data.items() if k not in ("id", "kind", "project_id")}
    allowed = set(_columns(SPECS[kind].cls)) - {"project_id"}
    unknown = set(data) - allowed
    if unknown:
        raise InvalidEntryError(f"unknown field(s) for {kind}: {sorted(unknown)}")
    required = [
        f.name
        for f in fields(SPECS[kind].cls)
        if f.name not in ("project_id", "id") and f.default is MISSING
    ]
    missing = [name for name in required if name not in data]
    if missing:
        raise InvalidEntryError(f"missing required field(s) for {kind}: {missing}")
    return validate(SPECS[kind].cls(project_id=project_id, **coerce(kind, data)))


def coerce(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    """Convert loosely typed values (JSON lists, strings) to dataclass field types."""
    out = dict(data)
    if "aliases" in out and kind == "glossary":
        out["aliases"] = tuple(str(a) for a in out["aliases"] or ())
    elif "aliases" in out:
        aliases = []
        for a in out["aliases"] or ():
            if isinstance(a, Alias):
                aliases.append(a)
            elif isinstance(a, dict) and set(a) == {"en", "ar"}:
                aliases.append(Alias(str(a["en"]), str(a["ar"])))
            else:
                raise InvalidEntryError('each alias must be {"en": ..., "ar": ...}')
        out["aliases"] = tuple(aliases)
    if "variants" in out:
        out["variants"] = tuple(str(v) for v in out["variants"] or ())
    if "case_sensitive" in out and not isinstance(out["case_sensitive"], bool):
        raise InvalidEntryError("case_sensitive must be true or false")
    if "position" in out:
        try:
            out["position"] = int(out["position"])
        except (TypeError, ValueError) as exc:
            raise InvalidEntryError("position must be an integer") from exc
    for key in ("first_chapter_id",):
        if key in out and out[key] not in (None, ""):
            out[key] = int(out[key])
        elif key in out:
            out[key] = None
    return out
