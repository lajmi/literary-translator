"""Long-running work (translation, import) that must not overlap with replacing the
library: restoring a backup or changing the data folder is refused meanwhile."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager


class Jobs:
    def __init__(self) -> None:
        self._running: list[str] = []

    @property
    def running(self) -> list[str]:
        return list(self._running)

    @contextmanager
    def job(self, name: str) -> Iterator[None]:
        self._running.append(name)
        try:
            yield
        finally:
            self._running.remove(name)
