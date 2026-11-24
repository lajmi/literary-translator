"""Engine log files in the platformdirs log folder (Linux
``~/.local/state/literary-translator/log``, Windows
``%LOCALAPPDATA%\\literary-translator\\Logs``), or ``LT_LOG_DIR`` (tests).

Privacy: logs hold lifecycle messages and errors, never requests. Uvicorn's access
log is off because URLs can contain search words from the manuscript.
"""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

from platformdirs import user_log_dir

from engine.config import APP_NAME

MAX_BYTES = 1_000_000
KEEP = 5


def log_dir() -> Path:
    return Path(os.environ.get("LT_LOG_DIR") or user_log_dir(APP_NAME, appauthor=False))


def setup_logging(folder: Path | None = None) -> Path:
    """Send the root logger to ``engine.log`` (rotating). Returns the folder."""
    folder = folder or log_dir()
    folder.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        folder / "engine.log", maxBytes=MAX_BYTES, backupCount=KEEP, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    for noisy in ("httpx", "httpcore"):  # one line per request to Ollama
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return folder
