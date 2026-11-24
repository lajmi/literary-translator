"""The version number, kept in one place: ``app/package.json``.

Tauri reads it from there (``tauri.conf.json`` → ``"version": "../package.json"``).
In a checkout the engine reads the same file; the frozen engine carries a
``VERSION`` file written by the PyInstaller spec from it.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def bundle_dir() -> Path | None:
    """Data folder of the frozen (PyInstaller) engine; None in a checkout."""
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) if getattr(sys, "frozen", False) and base else None


def app_version() -> str:
    bundle = bundle_dir()
    try:
        if bundle is not None:
            return (bundle / "VERSION").read_text(encoding="utf-8").strip()
        package = Path(__file__).resolve().parents[3] / "app" / "package.json"
        return json.loads(package.read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError):
        return "0.0.0"  # installed outside the repository


def seeds_dir() -> Path:
    """Folder of the global seed CSVs (bundled, or ``engine/seeds`` in a checkout)."""
    return (bundle_dir() or Path(__file__).resolve().parents[2]) / "seeds"
