import asyncio
import json

import httpx
import pytest

from engine.translator.ollama_client import (
    ModelNotFoundError,
    OllamaClient,
    OllamaError,
    OllamaNotRunningError,
)


def ndjson(*objs: dict) -> bytes:
    return "".join(json.dumps(o, ensure_ascii=False) + "\n" for o in objs).encode("utf-8")


def run(coro):
    return asyncio.run(coro)


def test_chat_streams_and_collects_stats():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        body = ndjson(
            {"message": {"role": "assistant", "content": "مرحبًا "}, "done": False},
            {"message": {"role": "assistant", "content": "بالعالم"}, "done": False},
            {
                "message": {"role": "assistant", "content": ""},
                "done": True,
                "eval_count": 50,
                "eval_duration": 2_000_000_000,
                "prompt_eval_count": 120,
            },
        )
        return httpx.Response(200, content=body)

    client = OllamaClient(model="m", num_ctx=4096, transport=httpx.MockTransport(handler))
    tokens: list[str] = []
    result = run(client.chat([{"role": "user", "content": "hi"}], on_token=tokens.append))

    assert result.text == "مرحبًا بالعالم"
    assert tokens == ["مرحبًا ", "بالعالم"]
    assert result.eval_count == 50
    assert result.tokens_per_second == pytest.approx(25.0)
    payload = seen[0]
    assert payload["think"] is False
    assert payload["stream"] is True
    assert payload["model"] == "m"
    assert payload["options"]["num_ctx"] == 4096


def test_default_num_ctx_is_8192():
    assert OllamaClient().num_ctx == 8192


def test_think_block_is_stripped():
    def handler(request):
        return httpx.Response(
            200,
            content=ndjson(
                {"message": {"content": "<think>\nhmm\n</think>\n\nالنص"}, "done": True}
            ),
        )

    client = OllamaClient(transport=httpx.MockTransport(handler))
    assert run(client.chat([])).text == "النص"


def test_model_not_found_on_404():
    def handler(request):
        return httpx.Response(404, json={"error": "model 'nope' not found"})

    client = OllamaClient(model="nope", transport=httpx.MockTransport(handler))
    with pytest.raises(ModelNotFoundError, match="ollama pull nope"):
        run(client.chat([]))


def test_not_running_on_connect_error():
    def handler(request):
        raise httpx.ConnectError("connection refused", request=request)

    client = OllamaClient(transport=httpx.MockTransport(handler))
    with pytest.raises(OllamaNotRunningError, match="ollama serve"):
        run(client.chat([]))
    with pytest.raises(OllamaNotRunningError):
        run(client.check())


def test_stream_error_line_raises():
    def handler(request):
        return httpx.Response(200, content=ndjson({"error": "out of memory"}))

    client = OllamaClient(transport=httpx.MockTransport(handler))
    with pytest.raises(OllamaError, match="out of memory"):
        run(client.chat([]))


def test_check_model_present_and_missing():
    def handler(request):
        assert request.url.path == "/api/tags"
        return httpx.Response(
            200, json={"models": [{"name": "qwen3:8b"}, {"name": "bge-m3:latest"}]}
        )

    transport = httpx.MockTransport(handler)
    run(OllamaClient(model="qwen3:8b", transport=transport).check())
    run(OllamaClient(model="bge-m3", transport=transport).check())
    with pytest.raises(ModelNotFoundError):
        run(OllamaClient(model="llama3", transport=transport).check())


def test_rejects_non_local_url():
    with pytest.raises(ValueError, match="non-local"):
        OllamaClient(base_url="https://api.example.com")
    OllamaClient(base_url="http://127.0.0.1:11434/")
