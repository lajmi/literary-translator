"""Minimal async client for Ollama's /api/chat endpoint.

Only local endpoints are accepted: manuscript text must never leave the machine.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import httpx

from engine.config import DEFAULT_MODEL, DEFAULT_OLLAMA_URL

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_THINK_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL)


# A chat message: {"role": ..., "content": ...} plus optional "images"
# (list of base64-encoded images) for vision models.
Message = dict[str, Any]


class OllamaError(RuntimeError):
    """Base class for Ollama failures."""


class OllamaNotRunningError(OllamaError):
    """Ollama could not be reached."""


class ModelNotFoundError(OllamaError):
    """The requested model has not been pulled."""


class RemoteModelError(OllamaError):
    """The model runs on a remote server (an Ollama cloud model)."""


def is_remote_model(name: str, tag: dict[str, Any] | None = None) -> bool:
    """Ollama cloud models ("…:cloud", "…:120b-cloud") are listed like local ones but
    run elsewhere; ``tag`` is the model's /api/tags entry, if known."""
    _, _, version = name.partition(":")
    return version.lower().endswith("cloud") or bool(tag and tag.get("remote_host"))


def _remote_model(name: str) -> RemoteModelError:
    return RemoteModelError(
        f"Refusing model {name!r}: it runs on a remote server, and manuscript text must "
        "never leave this computer. Choose a local model."
    )


@dataclass
class ChatChunk:
    """One streamed piece of the reply. The final chunk has ``done=True`` and stats."""

    content: str
    done: bool = False
    eval_count: int = 0  # generated tokens
    eval_duration_ns: int = 0
    prompt_eval_count: int = 0


@dataclass
class ChatResult:
    text: str
    eval_count: int = 0
    eval_duration_ns: int = 0
    prompt_eval_count: int = 0

    @property
    def tokens_per_second(self) -> float:
        if not self.eval_duration_ns:
            return 0.0
        return self.eval_count / (self.eval_duration_ns / 1e9)


@dataclass
class OllamaClient:
    """Async Ollama chat client.

    Pass ``transport`` (e.g. ``httpx.MockTransport``) in tests to avoid a real server.
    """

    base_url: str = DEFAULT_OLLAMA_URL
    model: str = DEFAULT_MODEL
    temperature: float = 0.3
    num_ctx: int = 8192
    num_predict: int | None = None  # cap on generated tokens (None: model default)
    transport: httpx.AsyncBaseTransport | None = None
    timeout: httpx.Timeout = field(
        default_factory=lambda: httpx.Timeout(connect=5.0, read=600.0, write=30.0, pool=5.0)
    )

    def __post_init__(self) -> None:
        host = urlparse(self.base_url).hostname
        if host not in LOCAL_HOSTS:
            raise ValueError(
                f"Refusing non-local Ollama URL {self.base_url!r}: text may only be sent to "
                "a local endpoint (localhost / 127.0.0.1)."
            )
        self.base_url = self.base_url.rstrip("/")

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url, timeout=self.timeout, transport=self.transport
        )

    def _not_running(self, exc: Exception) -> OllamaNotRunningError:
        return OllamaNotRunningError(
            f"Cannot reach Ollama at {self.base_url}. Is it running? "
            f"Start it with `ollama serve` (or the Ollama desktop app). ({exc})"
        )

    def _model_missing(self) -> ModelNotFoundError:
        return ModelNotFoundError(
            f"Model {self.model!r} is not available in Ollama. Run: ollama pull {self.model}"
        )

    async def list_tags(self) -> list[dict[str, Any]]:
        """Pulled models with their details (GET /api/tags)."""
        try:
            async with self._client() as client:
                resp = await client.get("/api/tags")
                resp.raise_for_status()
        except httpx.TransportError as exc:
            raise self._not_running(exc) from exc
        return resp.json().get("models", [])

    async def list_models(self) -> list[str]:
        """Names of locally pulled models."""
        return [m["name"] for m in await self.list_tags()]

    async def check(self) -> None:
        """Raise if Ollama is down, or the model is not pulled or not local."""
        tags = {m["name"]: m for m in await self.list_tags()}
        tag = tags.get(self.model) or tags.get(f"{self.model}:latest")
        if tag is None:
            raise self._model_missing()
        if is_remote_model(tag["name"], tag):
            raise _remote_model(self.model)

    def _payload(
        self, messages: list[Message], stream: bool, fmt: str | None = None
    ) -> dict[str, Any]:
        extra = {"format": fmt} if fmt else {}
        return {
            **extra,
            "model": self.model,
            "messages": messages,
            "stream": stream,
            "think": False,
            "options": {
                "temperature": self.temperature,
                "num_ctx": self.num_ctx,
                **({"num_predict": self.num_predict} if self.num_predict else {}),
            },
        }

    async def stream_chat(
        self, messages: list[Message], fmt: str | None = None
    ) -> AsyncIterator[ChatChunk]:
        """Stream the assistant reply chunk by chunk (Ollama NDJSON stream).
        ``fmt="json"`` makes Ollama constrain the reply to valid JSON."""
        if is_remote_model(self.model):
            raise _remote_model(self.model)
        try:
            async with (
                self._client() as client,
                client.stream("POST", "/api/chat", json=self._payload(messages, True, fmt)) as resp,
            ):
                if resp.status_code == 404:
                    raise self._model_missing()
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", errors="replace")
                    raise OllamaError(f"Ollama returned HTTP {resp.status_code}: {body}")
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    data = json.loads(line)
                    if "error" in data:
                        raise OllamaError(f"Ollama error: {data['error']}")
                    yield ChatChunk(
                        content=data.get("message", {}).get("content", ""),
                        done=bool(data.get("done")),
                        eval_count=data.get("eval_count", 0),
                        eval_duration_ns=data.get("eval_duration", 0),
                        prompt_eval_count=data.get("prompt_eval_count", 0),
                    )
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise self._not_running(exc) from exc
        except httpx.TransportError as exc:
            # e.g. read timeout or dropped stream mid-generation: a per-request failure.
            raise OllamaError(f"Ollama request failed: {exc!r}") from exc

    async def embed(self, texts: list[str], *, cpu: bool = True) -> list[list[float]]:
        """Embedding vectors for ``texts`` (POST /api/embed), in order. With ``cpu``
        the model runs without the GPU (``num_gpu`` 0) so it never evicts the
        translation model from VRAM."""
        if is_remote_model(self.model):
            raise _remote_model(self.model)
        payload: dict[str, Any] = {"model": self.model, "input": texts, "truncate": True}
        if cpu:
            payload["options"] = {"num_gpu": 0}
        try:
            async with self._client() as client:
                resp = await client.post("/api/embed", json=payload)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise self._not_running(exc) from exc
        except httpx.TransportError as exc:
            raise OllamaError(f"Ollama request failed: {exc!r}") from exc
        if resp.status_code == 404:
            raise self._model_missing()
        if resp.status_code >= 400:
            raise OllamaError(f"Ollama returned HTTP {resp.status_code}: {resp.text}")
        vectors = resp.json().get("embeddings", [])
        if len(vectors) != len(texts):
            raise OllamaError(f"expected {len(texts)} embeddings, got {len(vectors)}")
        return vectors

    async def chat(
        self,
        messages: list[Message],
        on_token: Callable[[str], None] | None = None,
        fmt: str | None = None,
    ) -> ChatResult:
        """Run a chat request (streamed internally) and return the full reply + stats."""
        parts: list[str] = []
        result = ChatResult(text="")
        async for chunk in self.stream_chat(messages, fmt):
            if chunk.content:
                parts.append(chunk.content)
                if on_token:
                    on_token(chunk.content)
            if chunk.done:
                result.eval_count = chunk.eval_count
                result.eval_duration_ns = chunk.eval_duration_ns
                result.prompt_eval_count = chunk.prompt_eval_count
        result.text = clean_reply("".join(parts))
        return result


def clean_reply(text: str) -> str:
    """Drop any reasoning block (in case the model ignores think=false) and trim."""
    return _THINK_RE.sub("", text).strip()
