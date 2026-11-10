"""CSV import/export of memory entries, for editing in a spreadsheet.

Files are UTF-8 with a BOM (so Excel opens Arabic correctly) and a header row.
List fields use " | " between items; aliases are written "English=Arabic":

    name_en,name_ar,gender,aliases,description,status,notes
    Sunny,صني,male,Sunless=صنلس | the old policeman=الشرطي العجوز,,approved,

Import is all-or-nothing: every row is validated first, and if any row is
invalid nothing is written. Rows are matched to existing entries by their
English key (case-insensitive) and updated; new keys are added. Importing style
rules replaces the scope's whole ordered list.
"""

from __future__ import annotations

import csv
import io
import sqlite3
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from engine.memory import store
from engine.memory.store import Alias, InvalidEntryError

COLUMNS: dict[str, tuple[str, ...]] = {
    "characters": ("name_en", "name_ar", "gender", "aliases", "description", "status", "notes"),
    "glossary": ("term_en", "term_ar", "aliases", "category", "case_sensitive", "status", "notes"),
    "phrasebook": ("term_en", "variants", "term_ar", "notes"),
    "style": ("position", "rule_ar"),
}
REQUIRED: dict[str, tuple[str, ...]] = {
    "characters": ("name_en", "name_ar"),
    "glossary": ("term_en", "term_ar"),
    "phrasebook": ("term_en", "term_ar"),
    "style": ("rule_ar",),
}
# CSV column -> entry field, where they differ (the phrasebook uses the seed
# file's names); old exports with phrase_en/phrase_ar headers are still read.
FIELD_OF: dict[str, dict[str, str]] = {
    "phrasebook": {"term_en": "phrase_en", "term_ar": "phrase_ar"}
}
HEADER_ALIASES: dict[str, dict[str, str]] = {
    "phrasebook": {"phrase_en": "term_en", "phrase_ar": "term_ar"}
}
SEP = " | "
_TRUE = {"yes", "true", "1", "y", "نعم"}
_FALSE = {"no", "false", "0", "n", "", "لا"}


class CsvImportError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass
class ImportResult:
    added: int = 0
    updated: int = 0
    errors: list[str] = field(default_factory=list)


def _cell(kind: str, column: str, value: Any) -> str:
    if column == "aliases" and kind == "glossary":
        return SEP.join(value)
    if column == "aliases":
        return SEP.join(f"{a.en}={a.ar}" for a in value)
    if column == "variants":
        return SEP.join(value)
    if column == "case_sensitive":
        return "yes" if value else "no"
    return "" if value is None else str(value)


def _parse_cell(column: str, raw: str, kind: str = "characters") -> Any:
    raw = raw.strip()
    if column == "aliases" and kind == "glossary":
        return tuple(filter(None, (p.strip() for p in raw.split("|"))))
    if column == "aliases":
        aliases = []
        for item in filter(None, (p.strip() for p in raw.split("|"))):
            en, eq, ar = item.partition("=")
            if not eq or not en.strip() or not ar.strip():
                raise InvalidEntryError(f"alias {item!r} must look like English=Arabic")
            aliases.append(Alias(en.strip(), ar.strip()))
        return tuple(aliases)
    if column == "variants":
        return tuple(filter(None, (p.strip() for p in raw.split("|"))))
    if column == "case_sensitive":
        if raw.lower() in _TRUE:
            return True
        if raw.lower() in _FALSE:
            return False
        raise InvalidEntryError(f"case_sensitive must be yes/no, got {raw!r}")
    return raw


def export_text(conn: sqlite3.Connection, kind: str, project_id: int | None) -> tuple[str, int]:
    """CSV text (without BOM) of one scope's entries, and the number of rows."""
    entries = store.list_entries(conn, kind, project_id)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(COLUMNS[kind])
    for e in entries:
        writer.writerow(
            [_cell(kind, c, getattr(e, FIELD_OF.get(kind, {}).get(c, c))) for c in COLUMNS[kind]]
        )
    return buffer.getvalue(), len(entries)


def export_csv(conn: sqlite3.Connection, kind: str, project_id: int | None, path: Path) -> int:
    """Write one scope's entries (UTF-8 with BOM); returns the number of rows."""
    text, n = export_text(conn, kind, project_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        f.write(text)
    return n


def read_rows(kind: str, path: Path) -> list[tuple[int, dict[str, Any]]]:
    """(line number, parsed fields) for every non-empty row; raises CsvImportError."""
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        aliases = HEADER_ALIASES.get(kind, {})
        reader.fieldnames = [aliases.get(h.strip(), h.strip()) for h in reader.fieldnames or []]
        header = list(reader.fieldnames)
        missing = [c for c in REQUIRED[kind] if c not in header]
        unknown = [h for h in header if h and h not in COLUMNS[kind]]
        problems = [f"header: missing column(s) {missing}"] if missing else []
        problems += [f"header: unknown column(s) {unknown}"] if unknown else []
        if problems:
            raise CsvImportError(problems)
        rows, errors = [], []
        for raw in reader:
            line = reader.line_num
            values = {(k or "").strip(): (v or "") for k, v in raw.items()}
            if not any(v.strip() for v in values.values()):
                continue
            try:
                parsed = {c: _parse_cell(c, values[c], kind) for c in COLUMNS[kind] if c in values}
                # empty optional cells fall back to defaults
                parsed = {
                    FIELD_OF.get(kind, {}).get(k, k): v
                    for k, v in parsed.items()
                    if not (v == "" and k not in REQUIRED[kind])
                }
                rows.append((line, parsed))
            except InvalidEntryError as exc:
                errors.append(f"line {line}: {exc}")
    if errors:
        raise CsvImportError(errors)
    return rows


def import_csv(
    conn: sqlite3.Connection, kind: str, project_id: int | None, path: Path
) -> ImportResult:
    """Validate the whole file, then add/update entries (style: replace the list)."""
    rows = read_rows(kind, path)
    entries, errors, seen = [], [], set()
    for line, data in rows:
        try:
            entry = store.from_dict(kind, project_id, data)
        except (InvalidEntryError, ValueError, TypeError) as exc:
            errors.append(f"line {line}: {exc}")
            continue
        key = getattr(entry, store.SPECS[kind].key, "") if store.SPECS[kind].key else ""
        if key:
            if key.casefold() in seen:
                errors.append(f"line {line}: duplicate {key!r}")
                continue
            seen.add(key.casefold())
        entries.append(entry)
    if errors:
        raise CsvImportError(errors)

    result = ImportResult()
    if kind == "style":
        ordered = sorted(enumerate(entries), key=lambda p: (p[1].position or 10**9, p[0]))
        store.replace_style_rules(conn, project_id, [e.rule_ar for _, e in ordered])  # type: ignore[union-attr]
        result.added = len(entries)
        return result
    for entry in entries:
        existing = store.find_by_key(conn, kind, project_id, getattr(entry, store.SPECS[kind].key))
        if existing is None:
            store.add(conn, entry)
            result.added += 1
        else:
            keep = {"first_chapter_id": existing.first_chapter_id} if kind == "characters" else {}
            changes = {
                k: v
                for k, v in store.to_dict(replace(entry, **keep)).items()
                if k not in ("id", "kind", "project_id")
            }
            store.update(conn, kind, existing.id, **store.coerce(kind, changes))  # type: ignore[arg-type]
            result.updated += 1
    return result
