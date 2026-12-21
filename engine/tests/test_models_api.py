"""Phase 7: Ollama detection, model manager, pull progress, settings (mocked Ollama)."""

import asyncio
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from engine import ollama_admin
from engine.api import create_app
from engine.config import Settings, SettingsError, save_settings, settings_path
from engine.ollama_admin import PullProgress, follow_pull, loaded_model, same_model
from engine.translator.ollama_client import OllamaClient, RemoteModelError, is_remote_model

GB = 1_000_000_000


def line(**event):
    return json.dumps(event)


# --- pull progress ---------------------------------------------------------------------


def test_pull_progress_sums_layers_and_finishes():
    p = PullProgress("m")
    p.feed(line(status="pulling manifest"))
    assert (p.percent, p.state) == (0.0, "downloading")
    p.feed(line(status="pulling aaa", digest="a", total=900))  # nothing received yet
    assert (p.completed, p.total, p.percent) == (0, 900, 0.0)
    p.feed(line(status="pulling aaa", digest="a", total=900, completed=450))
    assert p.percent == 50.0
    p.feed(line(status="pulling aaa", digest="a", total=900, completed=900))
    p.feed(line(status="pulling bbb", digest="b", total=100, completed=50))
    assert (p.completed, p.total, p.percent) == (950, 1000, 95.0)
    p.feed(line(status="verifying sha256 digest"))
    assert p.state == "finishing" and p.active
    p.feed(line(status="success"))
    assert (p.state, p.percent, p.active) == ("done", 100.0, False)


def test_pull_progress_never_goes_backwards_and_ignores_noise():
    p = PullProgress("m")
    p.feed(line(status="pulling a", digest="a", total=100, completed=80))
    p.feed(line(status="pulling a", digest="a", total=100))  # repeated without completed
    p.feed("")
    p.feed('{"status": "pulling a", "dig')  # cut line
    p.feed("[1, 2]")
    assert p.completed == 80 and p.state == "downloading"
    p.feed(line(status="pulling a", digest="a", total=100, completed=250))
    assert p.percent == 100.0 and p.active  # more than total is clamped, not "done"


def test_pull_progress_error_line():
    p = PullProgress("nope")
    p.feed(line(error="pull model manifest: file does not exist"))
    assert p.state == "failed" and "manifest" in p.error and not p.active


def test_a_stream_that_stops_early_is_a_failure():
    async def lines():
        yield line(status="pulling a", digest="a", total=100, completed=10)

    p = PullProgress("m")
    asyncio.run(follow_pull(p, lines()))
    assert p.state == "failed" and "stopped" in p.error


# --- a scriptable Ollama -----------------------------------------------------------------


class Ollama:
    def __init__(self, models=("gemma3:12b",), pull=None, down=False, ps=()):
        self.models = [m if isinstance(m, dict) else {"name": m, "size": 8 * GB} for m in models]
        self.pull = pull or [line(status="success")]
        self.down = down
        self.ps = list(ps)
        self.bodies = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        path = request.url.path
        if request.content:
            self.bodies.append((path, json.loads(request.content)))
        if path == "/api/tags":
            return httpx.Response(200, json={"models": self.models})
        if path == "/api/version":
            return httpx.Response(200, json={"version": "0.40.16"})
        if path == "/api/ps":
            return httpx.Response(200, json={"models": self.ps})
        if path == "/api/pull":
            return httpx.Response(200, content="\n".join(self.pull) + "\n")
        if path == "/api/delete":
            name = json.loads(request.content)["model"]
            if not any(m["name"] == name for m in self.models):
                return httpx.Response(404, json={"error": "not found"})
            self.models = [m for m in self.models if m["name"] != name]
            return httpx.Response(200)
        raise AssertionError(path)


def client(tmp_path, ollama, **settings):
    app = create_app(
        Settings(db_path=tmp_path / "lib.db", **settings), transport=httpx.MockTransport(ollama)
    )
    return TestClient(app)


# --- detection -----------------------------------------------------------------------------


def test_ollama_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(ollama_admin, "ollama_binary", lambda: None)
    with client(tmp_path, Ollama(down=True)) as c:
        body = c.get("/ollama").json()
        assert (body["running"], body["binary"], body["installed"]) == (False, None, [])
        assert [(r["model"], r["roles"], r["installed"]) for r in body["required"]] == [
            ("gemma3:12b", ["translation", "vision"], False),
            ("bge-m3", ["embedding"], False),
        ]
        health = c.get("/health")
        assert health.status_code == 503 and health.json()["ollama"] is False
        assert c.get("/health", params={"engine_only": True}).status_code == 200
        assert c.delete("/ollama/models", params={"model": "x"}).status_code == 503


def test_required_installed_and_loaded_models(tmp_path):
    ps = [{"name": "gemma3:12b", "size": 8 * GB, "size_vram": 5 * GB, "context_length": 8192}]
    fake = Ollama(models=("gemma3:12b", "bge-m3:latest", "gemma3:4b"), ps=ps)
    with client(tmp_path, fake, vision_model="gemma3:4b") as c:
        body = c.get("/ollama").json()
    assert body["running"] and body["version"] == "0.40.16"
    assert all(r["installed"] for r in body["required"])  # bge-m3 = bge-m3:latest
    assert {m["name"]: m["roles"] for m in body["installed"]} == {
        "gemma3:12b": ["translation"],
        "bge-m3:latest": ["embedding"],
        "gemma3:4b": ["vision"],
    }
    (loaded,) = body["loaded"]
    assert (loaded["gpu_percent"], loaded["cpu_percent"], loaded["fits"]) == (62, 38, False)


def test_loaded_model_split():
    assert loaded_model({"name": "a", "size": 10, "size_vram": 10})["fits"]
    assert loaded_model({"name": "a", "size": 10, "size_vram": 0})["cpu_percent"] == 100
    assert loaded_model({"name": "a"})["gpu_percent"] == 0


def test_same_model():
    assert same_model("bge-m3", "bge-m3:latest") and not same_model("gemma3:4b", "gemma3:12b")


# --- downloads and deletion ---------------------------------------------------------------


def wait_pull(c, model):
    for _ in range(100):
        found = next(p for p in c.get("/ollama/pulls").json() if p["model"] == model)
        if found["state"] not in ("downloading", "finishing"):
            return found
        time.sleep(0.02)
    raise AssertionError(found)


def test_download_progress_over_the_api(tmp_path):
    pull = [
        line(status="pulling manifest"),
        line(status="pulling a", digest="a", total=100, completed=100),
        line(status="success"),
    ]
    fake = Ollama(pull=pull)
    with client(tmp_path, fake) as c:
        assert c.post("/ollama/pulls", json={"model": "bge-m3"}).status_code == 202
        done = wait_pull(c, "bge-m3")
        assert (done["state"], done["percent"], done["total"]) == ("done", 100.0, 100)
        assert ("/api/pull", {"model": "bge-m3"}) in fake.bodies
        c.delete("/ollama/pulls", params={"model": "bge-m3"})  # clears it from the list
        assert c.get("/ollama/pulls").json() == []


def test_failed_download_and_retry(tmp_path):
    fake = Ollama(pull=[line(error="no space left on device")])
    with client(tmp_path, fake) as c:
        c.post("/ollama/pulls", json={"model": "bge-m3"})
        assert "no space" in wait_pull(c, "bge-m3")["error"]
        fake.pull = [line(status="success")]
        c.post("/ollama/pulls", json={"model": "bge-m3"})
        assert wait_pull(c, "bge-m3")["state"] == "done"
        fake.down = True
        c.post("/ollama/pulls", json={"model": "bge-m3"})
        assert "lost contact" in wait_pull(c, "bge-m3")["error"]


def test_a_running_download_can_be_cancelled():
    async def run():
        release = asyncio.Event()

        async def slow(request):
            await release.wait()
            return httpx.Response(200, content=line(status="success"))

        pulls = ollama_admin.PullManager(lambda: OllamaClient(transport=httpx.MockTransport(slow)))
        first = pulls.start("bge-m3")
        assert pulls.start("bge-m3") is first  # no second download of the same model
        await asyncio.sleep(0)
        await pulls.cancel("bge-m3")
        return first

    assert asyncio.run(run()).state == "cancelled"


def test_delete_model(tmp_path):
    fake = Ollama(models=("gemma3:12b", "qwen3:8b"))
    with client(tmp_path, fake) as c:
        assert c.delete("/ollama/models", params={"model": "qwen3:8b"}).status_code == 204
        assert [m["name"] for m in c.get("/ollama").json()["installed"]] == ["gemma3:12b"]
        assert c.delete("/ollama/models", params={"model": "qwen3:8b"}).status_code == 404


# --- cloud models are refused --------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "tag", "remote"),
    [
        ("gemma3:12b", None, False),
        ("gpt-oss:120b-cloud", None, True),
        ("qwen3-coder:cloud", None, True),
        ("mine:latest", {"remote_host": "https://ollama.com:443"}, True),
        ("cloudy:7b", None, False),
    ],
)
def test_is_remote_model(name, tag, remote):
    assert is_remote_model(name, tag) is remote


def test_remote_models_never_get_text(tmp_path):
    sneaky = {"name": "mine:latest", "size": 1, "remote_host": "https://ollama.com:443"}
    fake = Ollama(models=("gemma3:12b", sneaky))
    with client(tmp_path, fake) as c:
        for model in ("gpt-oss:120b-cloud", "mine:latest"):
            assert c.patch("/settings", json={"model": model}).status_code == 422
        assert c.post("/ollama/pulls", json={"model": "x:cloud"}).status_code == 422
        assert c.get("/ollama").json()["installed"][1]["remote"] is True
    bad = OllamaClient(model="gpt-oss:120b-cloud", transport=httpx.MockTransport(fake))
    with pytest.raises(RemoteModelError):
        asyncio.run(bad.chat([{"role": "user", "content": "secret"}]))
    with pytest.raises(RemoteModelError):
        asyncio.run(bad.embed(["secret"]))
    renamed = OllamaClient(model="mine", transport=httpx.MockTransport(fake))
    with pytest.raises(RemoteModelError):
        asyncio.run(renamed.check())
    assert not any("chat" in path or "embed" in path for path, _ in fake.bodies)


# --- settings -------------------------------------------------------------------------------


def test_default_models_change_live_and_are_saved(tmp_path):
    with client(tmp_path, Ollama(models=("gemma3:4b",))) as c:
        assert c.get("/health").status_code == 503  # gemma3:12b isn't installed
        r = c.patch("/settings", json={"model": "gemma3:4b", "vision_model": "gemma3:4b"})
        assert r.json() == {
            "model": "gemma3:4b",
            "vision_model": "gemma3:4b",
            "embed_model": "bge-m3",
        }
        assert c.get("/health").json()["model"] == "gemma3:4b"  # no restart needed
        assert c.get("/health").status_code == 200
    assert Settings.load().vision_model == "gemma3:4b"


def test_serve_keeps_every_saved_setting(monkeypatch):
    from engine import cli

    save_settings({"vision_model": "gemma3:4b", "embed_model": "e", "example_threshold": 0.9})
    args = cli.build_parser().parse_args(["serve"])
    s = cli._settings(args)
    assert (s.vision_model, s.embed_model, s.example_threshold) == ("gemma3:4b", "e", 0.9)


def test_save_settings_merges_validates_and_removes():
    save_settings({"model": "a", "num_ctx": 4096})
    save_settings({"model": "b"})
    assert json.loads(settings_path().read_text(encoding="utf-8")) == {
        "model": "b",
        "num_ctx": 4096,
    }
    with pytest.raises(SettingsError):
        save_settings({"num_ctx": "many"})
    assert Settings.load().num_ctx == 4096  # the bad value never reached the file
    save_settings({"num_ctx": None})
    assert Settings.load().num_ctx == 8192
    assert list(settings_path().parent.glob("*.tmp")) == []


# --- only the app may call the engine --------------------------------------------------------


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({}, 200),
        ({"Origin": "tauri://localhost"}, 200),
        ({"Origin": "http://tauri.localhost"}, 200),
        ({"Origin": "http://testserver"}, 200),  # the engine's own /docs page
        ({"Origin": "https://evil.example"}, 403),
        ({"Origin": "null"}, 403),
        ({"Host": "evil.example:8765"}, 403),  # DNS rebinding
        ({"Host": "127.0.0.1:5123"}, 200),
    ],
)
def test_requests_from_other_sites_are_refused(tmp_path, headers, status):
    with client(tmp_path, Ollama()) as c:
        assert c.get("/projects", headers=headers).status_code == status


# --- freeing memory when the app closes ----------------------------------------------------


class Loaded:
    """Ollama with some models in memory; records unload requests."""

    def __init__(self, loaded=("gemma3:12b", "llama3:8b", "bge-m3:latest"), delay=0.0):
        self.loaded = list(loaded)
        self.delay = delay
        self.calls = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(self.delay)
        self.calls.append(request.url.path)
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": m} for m in self.loaded]})
        if request.url.path == "/api/generate":
            body = json.loads(request.content)
            assert body == {"model": body["model"], "keep_alive": 0}  # no prompt, no text
            self.loaded.remove(body["model"])
            return httpx.Response(200, json={"done": True, "done_reason": "unload"})
        return httpx.Response(200, json={"models": []})


def unload(ollama, models):
    client = OllamaClient(transport=httpx.MockTransport(ollama))
    return asyncio.run(ollama_admin.unload_models(client, models))


def test_unload_frees_only_this_apps_models():
    ollama = Loaded()
    assert unload(ollama, ["gemma3:12b", "bge-m3"]) == ["gemma3:12b", "bge-m3:latest"]
    assert ollama.loaded == ["llama3:8b"]  # another program's model stays


def test_unload_never_fails_or_hangs(monkeypatch):
    assert unload(Ollama(down=True), ["gemma3:12b"]) == []
    monkeypatch.setattr(ollama_admin, "UNLOAD_TIMEOUT", 0.05)
    started = time.monotonic()
    assert unload(Loaded(delay=5), ["gemma3:12b"]) == []
    assert time.monotonic() - started < 1


@pytest.mark.parametrize("on_exit", [True, False])
def test_the_app_frees_its_models_when_it_stops(tmp_path, on_exit):
    ollama = Loaded()
    app = create_app(
        Settings(db_path=tmp_path / "lib.db", embed_model="bge-m3"),
        transport=httpx.MockTransport(ollama),
        unload_on_exit=on_exit,
    )
    with TestClient(app):
        pass
    assert ollama.loaded == (
        ["llama3:8b"] if on_exit else ["gemma3:12b", "llama3:8b", "bge-m3:latest"]
    )
