import json
import re
from collections.abc import Callable

import httpx
import pytest

from engine.config import DEFAULT_MODEL

_PARA_RE = re.compile(r"\[\[(\d+)\]\]\n(.*?)(?=\n\n\[\[|\Z)", re.DOTALL)

Reply = Callable[[list[str]], str]


def marked_reply(paras: list[str]) -> str:
    """Well-behaved model: one marked AR(...) per paragraph."""
    return "\n\n".join(f"[[{n}]]\nAR({p})" for n, p in enumerate(paras, start=1))


EMBED_DIM = 32
_WORD_RE = re.compile(r"[a-z]+")


def fake_embedding(text: str) -> list[float]:
    """Deterministic bag-of-words vector: texts sharing words are similar."""
    vec = [0.0] * EMBED_DIM
    for word in _WORD_RE.findall(text.lower()):
        vec[sum(map(ord, word)) % EMBED_DIM] += 1.0
    return vec


class FakeOllama:
    """Scriptable stand-in for Ollama.

    ``reply(paragraphs) -> str`` produces the model output for each chat request;
    ``fail_on_request`` (1-based) makes that request fail with a connection error.
    Every request's paragraphs are recorded in ``requests``.
    """

    def __init__(
        self,
        reply: Reply = marked_reply,
        models: tuple[str, ...] = (DEFAULT_MODEL, "qwen3:8b"),
        fail_on_request: int | None = None,
    ) -> None:
        self.reply = reply
        self.models = models
        self.fail_on_request = fail_on_request
        self.requests: list[list[str]] = []
        self.models_used: list[str] = []
        self.num_ctx_used: list[int] = []
        self.system_prompts: list[str] = []
        self.reminders: list[str] = []  # consistency-retry reminder per request ("" if none)
        self.user_messages: list[str] = []
        self.embed_requests: list[dict] = []  # bodies of /api/embed requests

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": m} for m in self.models]})
        body = json.loads(request.content)
        if request.url.path == "/api/embed":
            self.embed_requests.append(body)
            return httpx.Response(
                200, json={"embeddings": [fake_embedding(t) for t in body["input"]]}
            )
        user = body["messages"][-1]["content"]
        self.user_messages.append(user)
        user, _, reminder = user.partition("\n\nتنبيه مهم")
        self.reminders.append(reminder)
        self.system_prompts.append(body["messages"][0]["content"])
        paras = [p for _, p in _PARA_RE.findall(user)]
        self.requests.append(paras)
        self.models_used.append(body["model"])
        self.num_ctx_used.append(body["options"]["num_ctx"])
        if self.fail_on_request == len(self.requests):
            raise httpx.ConnectError("connection refused", request=request)
        text = self.reply(paras)
        mid = len(text) // 2
        lines = [
            {"message": {"content": text[:mid]}, "done": False},
            {"message": {"content": text[mid:]}, "done": False},
            {
                "message": {"content": ""},
                "done": True,
                "eval_count": 10,
                "eval_duration": 500_000_000,
            },
        ]
        return httpx.Response(200, content="".join(json.dumps(x) + "\n" for x in lines).encode())

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def merged_reply(paras: list[str]) -> str:
    """Model that ignores markers when given several paragraphs."""
    if len(paras) == 1:
        return marked_reply(paras)
    return " ".join(f"AR({p})" for p in paras)


def fake_ollama(
    merge_batches: bool = False, models=(DEFAULT_MODEL, "qwen3:8b")
) -> httpx.MockTransport:
    return FakeOllama(merged_reply if merge_batches else marked_reply, models).transport


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    """Never read the developer's real settings file or LT_* environment."""
    for var in (
        "LT_MODEL", "LT_OLLAMA_URL", "LT_NUM_CTX", "LT_DB_PATH", "LT_VISION_MODEL",
        "LT_CONTEXT_BUDGET", "LT_EMBED_MODEL", "LT_EXAMPLE_THRESHOLD",
    ):  # fmt: skip
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LT_SETTINGS", str(tmp_path / "no-settings.json"))


@pytest.fixture
def transport():
    return fake_ollama()


SAMPLE = (
    "It is a truth universally acknowledged.\n\n"
    "“My dear Mr. Bennet,” said his lady to him one day.\n\n"
    "Mr. Bennet replied that he had not."
)
