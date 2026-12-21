"""Managing the local Ollama: what is installed and loaded, downloads, deletion.

Only model names go to Ollama here, never text. Downloads are run by Ollama itself
(``/api/pull``); ``PullManager`` follows them in the background so leaving a screen
doesn't cancel them, and an interrupted download resumes when started again.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
from collections.abc import AsyncIterable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from engine.config import LiveSettings, Settings
from engine.translator.ollama_client import OllamaClient, OllamaError, is_remote_model

log = logging.getLogger(__name__)

UNLOAD_TIMEOUT = 1.5  # seconds: graceful shutdown (2 s) + this < the forced exit (4 s)
ROLES = {"translation": "model", "vision": "vision_model", "embedding": "embed_model"}
# download sizes shown before a model is installed (bytes, from the Ollama library)
KNOWN_SIZES = {
    "gemma3:12b": 8_164_039_732,
    "gemma3:4b": 3_350_272_403,
    "bge-m3": 1_157_672_605,
    "qwen3:8b": 5_225_388_164,
    "aya-expanse:8b": 5_057_000_121,
}


def same_model(a: str, b: str) -> bool:
    """Ollama names without a tag mean ``:latest``."""

    def full(name: str) -> str:
        return name if ":" in name else f"{name}:latest"

    return full(a) == full(b)


def ollama_binary() -> str | None:
    """Where Ollama is installed, if it can be found (it may still not be running)."""
    found = shutil.which("ollama")
    if found:
        return found
    candidates = [Path("/usr/local/bin/ollama"), Path("/usr/bin/ollama")]
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        candidates = [Path(base) / "Programs" / "Ollama" / "ollama.exe"] if base else []
    return next((str(c) for c in candidates if c.is_file()), None)


# --- /api/pull progress -------------------------------------------------------------


@dataclass
class PullProgress:
    """State of one download, updated with each line of the ``/api/pull`` stream."""

    model: str
    state: str = "downloading"  # downloading | finishing | done | failed | cancelled
    status: str = ""  # Ollama's own words
    error: str | None = None
    layers: dict[str, tuple[int, int]] = field(default_factory=dict)  # digest → done, total

    @property
    def completed(self) -> int:
        return sum(done for done, _ in self.layers.values())

    @property
    def total(self) -> int:
        return sum(total for _, total in self.layers.values())

    @property
    def percent(self) -> float:
        if self.state == "done":
            return 100.0
        return round(100 * self.completed / self.total, 1) if self.total else 0.0

    @property
    def active(self) -> bool:
        return self.state in ("downloading", "finishing")

    def feed(self, line: str) -> None:
        """Apply one NDJSON line. Layers are counted once by digest; a line without
        ``completed`` (nothing received yet) counts as 0, never going backwards."""
        if not line.strip():
            return
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return  # a cut line is not worth failing a download
        if not isinstance(event, dict):
            return
        if event.get("error"):
            self.state, self.error = "failed", str(event["error"])
            return
        self.status = str(event.get("status", self.status))
        digest, total = event.get("digest"), event.get("total")
        if digest and total:
            before = self.layers.get(digest, (0, 0))[0]
            done = min(int(event.get("completed") or 0), int(total))
            self.layers[digest] = (max(before, done), int(total))
        if self.status == "success":
            self.state = "done"
        elif not self.status.startswith("pulling"):
            self.state = "finishing"  # verifying, writing the manifest

    def to_dict(self) -> dict:
        return {
            "model": self.model,
            "state": self.state,
            "status": self.status,
            "error": self.error,
            "completed": self.completed,
            "total": self.total,
            "percent": self.percent,
        }


async def follow_pull(progress: PullProgress, lines: AsyncIterable[str]) -> None:
    async for line in lines:
        progress.feed(line)
        if progress.state in ("done", "failed"):
            return
    if progress.active:
        progress.state, progress.error = "failed", "the download stopped before the end"


class PullManager:
    """Background downloads, one per model."""

    def __init__(self, client: Callable[[], OllamaClient]) -> None:
        self._client = client
        self._progress: dict[str, PullProgress] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    def list(self) -> list[PullProgress]:
        return list(self._progress.values())

    def start(self, model: str) -> PullProgress:
        current = self._progress.get(model)
        if current is not None and current.active:
            return current
        progress = self._progress[model] = PullProgress(model)
        self._tasks[model] = asyncio.create_task(self._run(progress))
        return progress

    async def cancel(self, model: str) -> None:
        """Stop a download (what was received is kept by Ollama), or clear a finished
        one from the list."""
        task, progress = self._tasks.pop(model, None), self._progress.get(model)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if progress is not None and not progress.active:
            self._progress.pop(model, None)

    async def close(self) -> None:
        for model in [m for m, p in self._progress.items() if p.active]:
            await self.cancel(model)

    async def _run(self, progress: PullProgress) -> None:
        client = self._client()
        timeout = httpx.Timeout(connect=5.0, read=None, write=30.0, pool=5.0)
        try:
            async with (
                httpx.AsyncClient(
                    base_url=client.base_url, timeout=timeout, transport=client.transport
                ) as http,
                http.stream("POST", "/api/pull", json={"model": progress.model}) as resp,
            ):
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", errors="replace")
                    progress.feed(body)
                    if progress.active:
                        progress.state = "failed"
                        progress.error = f"Ollama returned HTTP {resp.status_code}"
                    return
                await follow_pull(progress, resp.aiter_lines())
        except asyncio.CancelledError:
            progress.state = "cancelled"
            raise
        except httpx.TransportError as exc:
            progress.state, progress.error = "failed", f"lost contact with Ollama: {exc}"


# --- installed and loaded models -------------------------------------------------------


def loaded_model(entry: dict[str, Any]) -> dict:
    """One ``/api/ps`` entry with its GPU/CPU split."""
    size, vram = int(entry.get("size") or 0), int(entry.get("size_vram") or 0)
    gpu = round(100 * min(vram, size) / size) if size else 0
    return {
        "name": entry.get("name", ""),
        "size": size,
        "size_vram": vram,
        "gpu_percent": gpu,
        "cpu_percent": 100 - gpu,
        "context_length": entry.get("context_length"),
        "fits": gpu == 100,
        "expires_at": entry.get("expires_at"),
    }


async def _get(client: OllamaClient, path: str) -> dict:
    async with httpx.AsyncClient(
        base_url=client.base_url, timeout=5.0, transport=client.transport
    ) as http:
        resp = await http.get(path)
        resp.raise_for_status()
        return resp.json()


async def status(client: OllamaClient, settings: Settings | LiveSettings) -> dict:
    """Everything the Models screen shows. Never raises when Ollama is missing."""
    needed: dict[str, list[str]] = {}
    for role, key in ROLES.items():
        needed.setdefault(getattr(settings, key), []).append(role)
    out: dict[str, Any] = {
        "running": False,
        "version": None,
        "url": client.base_url,
        "binary": ollama_binary(),
        "installed": [],
        "loaded": [],
        "required": [
            {"model": m, "roles": r, "installed": False, "size": KNOWN_SIZES.get(m)}
            for m, r in needed.items()
        ],
    }
    try:
        tags = await client.list_tags()
        out["running"] = True
        out["version"] = (await _get(client, "/api/version")).get("version")
        ps = (await _get(client, "/api/ps")).get("models", [])
    except (OllamaError, httpx.HTTPError, ValueError):
        if not out["running"]:
            return out
        ps = []  # an older Ollama without /api/ps: the rest is still useful
    for t in tags:
        details = t.get("details") or {}
        out["installed"].append(
            {
                "name": t["name"],
                "size": t.get("size", 0),
                "parameter_size": details.get("parameter_size", ""),
                "quantization": details.get("quantization_level", ""),
                "capabilities": t.get("capabilities"),  # None: unknown (older Ollama)
                "remote": is_remote_model(t["name"], t),
                "roles": [r for m, rs in needed.items() if same_model(m, t["name"]) for r in rs],
            }
        )
    for item in out["required"]:
        match = next((t for t in tags if same_model(t["name"], item["model"])), None)
        if match is not None:
            item["installed"], item["size"] = True, match.get("size")
    out["loaded"] = [loaded_model(m) for m in ps]
    return out


async def delete_model(client: OllamaClient, model: str) -> None:
    try:
        async with httpx.AsyncClient(
            base_url=client.base_url, timeout=30.0, transport=client.transport
        ) as http:
            resp = await http.request("DELETE", "/api/delete", json={"model": model})
    except httpx.TransportError as exc:
        raise OllamaError(f"Cannot reach Ollama: {exc}") from exc
    if resp.status_code == 404:
        raise KeyError(f"model {model} is not installed")
    if resp.status_code >= 400:
        raise OllamaError(f"Ollama returned HTTP {resp.status_code}: {resp.text}")


async def unload_models(client: OllamaClient, models: list[str]) -> list[str]:
    """Free the memory of ``models`` that Ollama has loaded (``keep_alive: 0``), so
    closing the app frees the graphics card at once instead of after Ollama's idle
    timeout. Models of other programs stay. Never raises; gives up after
    ``UNLOAD_TIMEOUT``. Returns the names unloaded."""
    unloaded: list[str] = []

    async def run() -> None:
        async with httpx.AsyncClient(
            base_url=client.base_url, timeout=UNLOAD_TIMEOUT, transport=client.transport
        ) as http:
            resp = await http.get("/api/ps")
            resp.raise_for_status()
            for entry in resp.json().get("models", []):
                name = entry.get("name", "")
                if any(same_model(name, m) for m in models):
                    await http.post("/api/generate", json={"model": name, "keep_alive": 0})
                    unloaded.append(name)

    try:
        await asyncio.wait_for(run(), UNLOAD_TIMEOUT)
    except Exception as exc:  # Ollama gone, slow or old: nothing to free
        log.info("could not unload the models: %s", exc)
    if unloaded:
        log.info("unloaded %s", ", ".join(unloaded))
    return unloaded
