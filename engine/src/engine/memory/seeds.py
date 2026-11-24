"""Load the global style rules and phrasebook shipped with the app (seed CSVs)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from engine.memory import csvio, store

SEED_FILES = {"style": "style_rules.csv", "phrasebook": "phrasebook.csv"}


@dataclass(frozen=True)
class SeedResult:
    kind: str
    path: Path
    existing: int = 0  # > 0: skipped, the global scope already has entries
    result: csvio.ImportResult | None = None

    @property
    def missing(self) -> bool:
        return self.result is None and not self.existing


def load_seeds(conn: sqlite3.Connection, folder: Path, force: bool = False) -> list[SeedResult]:
    """Import each seed file into the global scope, unless that scope already has
    entries (``force`` imports anyway). Raises ``csvio.CsvImportError``."""
    results = []
    for kind, name in SEED_FILES.items():
        path = folder / name
        if not path.is_file():
            results.append(SeedResult(kind, path))
            continue
        existing = len(store.list_entries(conn, kind, None))
        if existing and not force:
            results.append(SeedResult(kind, path, existing))
        else:
            results.append(SeedResult(kind, path, 0, csvio.import_csv(conn, kind, None, path)))
    return results
