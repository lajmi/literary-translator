"""Runtime settings.

Precedence (highest first): command-line flags > environment variables >
settings file > built-in defaults.

Settings file: JSON at ``<platformdirs user config dir>/settings.json``
(Linux ``~/.config/literary-translator/settings.json``, Windows
``%LOCALAPPDATA%\\literary-translator\\settings.json``), or the path in
``LT_SETTINGS``. Example::

    {"model": "gemma3:12b", "num_ctx": 8192}

Keys / environment variables:
    model         LT_MODEL         translation model (default gemma3:12b)
    vision_model  LT_VISION_MODEL  model that reads images for PNG import (default gemma3:12b)
    ollama_url    LT_OLLAMA_URL    Ollama base URL, must be local (default http://localhost:11434)
    num_ctx       LT_NUM_CTX       context window in tokens (default 8192)
    db_path       LT_DB_PATH       SQLite file (default <user data dir>/library.db)
    context_budget LT_CONTEXT_BUDGET max tokens of novel memory per request (default 800)
    embed_model   LT_EMBED_MODEL   embedding model for examples, run on the CPU (default bge-m3)
    example_threshold LT_EXAMPLE_THRESHOLD  min. cosine similarity of an example (default 0.75)
    setup_done    (file only)      the first-run wizard was completed or skipped

The app changes settings through ``save_settings`` (the file) and ``LiveSettings``
(the running engine), so a new default model needs no restart.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any

from platformdirs import user_config_dir, user_data_dir

APP_NAME = "literary-translator"
DEFAULT_OLLAMA_URL = "http://localhost:11434"
DEFAULT_MODEL = "gemma3:12b"
DEFAULT_VISION_MODEL = "gemma3:12b"
DEFAULT_NUM_CTX = 8192
DEFAULT_CONTEXT_BUDGET = 800
DEFAULT_EMBED_MODEL = "bge-m3"
DEFAULT_EXAMPLE_THRESHOLD = 0.75

_FILE_KEYS: dict[str, type] = {
    "model": str,
    "vision_model": str,
    "ollama_url": str,
    "num_ctx": int,
    "db_path": str,
    "context_budget": int,
    "embed_model": str,
    "example_threshold": float,
    "setup_done": bool,
}
_ENV_KEYS = {
    "model": "LT_MODEL",
    "vision_model": "LT_VISION_MODEL",
    "ollama_url": "LT_OLLAMA_URL",
    "num_ctx": "LT_NUM_CTX",
    "db_path": "LT_DB_PATH",
    "context_budget": "LT_CONTEXT_BUDGET",
    "embed_model": "LT_EMBED_MODEL",
    "example_threshold": "LT_EXAMPLE_THRESHOLD",
}


class SettingsError(ValueError):
    """The settings file or an environment variable is invalid."""


def default_db_path() -> Path:
    """Per-user database location (e.g. ~/.local/share/... or %LOCALAPPDATA%\\...)."""
    return Path(user_data_dir(APP_NAME, appauthor=False)) / "library.db"


def settings_path() -> Path:
    env = os.environ.get("LT_SETTINGS")
    if env:
        return Path(env)
    return Path(user_config_dir(APP_NAME, appauthor=False)) / "settings.json"


def _read_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise SettingsError(f"{path}: invalid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise SettingsError(f"{path}: expected a JSON object")
    unknown = set(data) - set(_FILE_KEYS)
    if unknown:
        raise SettingsError(
            f"{path}: unknown key(s) {sorted(unknown)}; allowed: {sorted(_FILE_KEYS)}"
        )
    for key, value in data.items():
        expected = _FILE_KEYS[key]
        if expected is float and isinstance(value, int):
            value = float(value)
        if not isinstance(value, expected) or (isinstance(value, bool) and expected is not bool):
            raise SettingsError(f"{path}: {key!r} must be a {expected.__name__}")
    return data


def _positive(name: str, value: int) -> int:
    if value < 1:
        raise SettingsError(f"{name} must be a positive integer, got {value}")
    return value


@dataclass(frozen=True)
class Settings:
    ollama_url: str = DEFAULT_OLLAMA_URL
    model: str = DEFAULT_MODEL
    vision_model: str = DEFAULT_VISION_MODEL
    num_ctx: int = DEFAULT_NUM_CTX
    db_path: Path | None = None
    context_budget: int = DEFAULT_CONTEXT_BUDGET
    embed_model: str = DEFAULT_EMBED_MODEL
    example_threshold: float = DEFAULT_EXAMPLE_THRESHOLD
    setup_done: bool = False

    @property
    def resolved_db_path(self) -> Path:
        return self.db_path or default_db_path()

    @classmethod
    def load(cls, path: Path | None = None) -> Settings:
        """Defaults, overridden by the settings file, overridden by environment."""
        values: dict[str, Any] = _read_file(path or settings_path())
        for key, var in _ENV_KEYS.items():
            if os.environ.get(var):
                values[key] = os.environ[var]
        settings = cls(setup_done=bool(values.get("setup_done", False)))
        if "model" in values:
            settings = replace(settings, model=str(values["model"]))
        if "vision_model" in values:
            settings = replace(settings, vision_model=str(values["vision_model"]))
        if "ollama_url" in values:
            settings = replace(settings, ollama_url=str(values["ollama_url"]))
        if "num_ctx" in values:
            try:
                num_ctx = int(values["num_ctx"])
            except ValueError as exc:
                raise SettingsError(f"num_ctx must be an integer: {values['num_ctx']!r}") from exc
            settings = replace(settings, num_ctx=_positive("num_ctx", num_ctx))
        if "context_budget" in values:
            try:
                budget = int(values["context_budget"])
            except ValueError as exc:
                raise SettingsError(
                    f"context_budget must be an integer: {values['context_budget']!r}"
                ) from exc
            settings = replace(settings, context_budget=_positive("context_budget", budget))
        if "embed_model" in values:
            settings = replace(settings, embed_model=str(values["embed_model"]))
        if "example_threshold" in values:
            try:
                threshold = float(values["example_threshold"])
            except ValueError as exc:
                raise SettingsError(
                    f"example_threshold must be a number: {values['example_threshold']!r}"
                ) from exc
            if not 0.0 <= threshold <= 1.0:
                raise SettingsError(f"example_threshold must be between 0 and 1, got {threshold}")
            settings = replace(settings, example_threshold=threshold)
        if "db_path" in values:
            settings = replace(settings, db_path=Path(values["db_path"]))
        return settings


def save_settings(changes: dict[str, Any], path: Path | None = None) -> Path:
    """Merge ``changes`` into the settings file (written atomically; None removes a
    key). The result is validated first, so a bad value never reaches the file."""
    path = path or settings_path()
    data = {**_read_file(path), **changes}
    data = {k: v for k, v in data.items() if v is not None}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        _read_file(tmp)
    except SettingsError:
        tmp.unlink()
        raise
    os.replace(tmp, path)
    return path


class LiveSettings:
    """The running engine's settings: reads like ``Settings`` and can be changed
    while it runs (default models, data folder)."""

    def __init__(self, current: Settings) -> None:
        self.current = current

    def __getattr__(self, name: str) -> Any:
        return getattr(self.current, name)

    def update(self, **changes: Any) -> None:
        unknown = set(changes) - {f.name for f in fields(Settings)}
        if unknown:
            raise SettingsError(f"unknown setting(s) {sorted(unknown)}")
        self.current = replace(self.current, **changes)
