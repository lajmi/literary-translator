import json
from pathlib import Path

import pytest
from conftest import SAMPLE, FakeOllama

from engine import cli
from engine.config import DEFAULT_MODEL, Settings, SettingsError, settings_path


def _write(path: Path, data) -> Path:
    path.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")
    return path


def test_defaults_without_file():
    s = Settings.load()
    assert DEFAULT_MODEL == "gemma3:12b"
    assert (s.model, s.num_ctx, s.ollama_url) == ("gemma3:12b", 8192, "http://localhost:11434")


def test_settings_path_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("LT_SETTINGS", str(tmp_path / "x.json"))
    assert settings_path() == tmp_path / "x.json"
    monkeypatch.delenv("LT_SETTINGS")
    assert settings_path().name == "settings.json"
    assert "literary-translator" in str(settings_path())


def test_file_values(tmp_path):
    f = _write(tmp_path / "s.json", {"model": "qwen3:8b", "num_ctx": 4096, "db_path": "lib.db"})
    s = Settings.load(f)
    assert (s.model, s.num_ctx, s.db_path) == ("qwen3:8b", 4096, Path("lib.db"))


def test_utf8_bom_file_is_accepted(tmp_path):
    f = tmp_path / "s.json"
    f.write_bytes(b"\xef\xbb\xbf" + json.dumps({"model": "aya-expanse:8b"}).encode())
    assert Settings.load(f).model == "aya-expanse:8b"  # Windows Notepad may add a BOM


def test_env_overrides_file(tmp_path, monkeypatch):
    f = _write(tmp_path / "s.json", {"model": "qwen3:8b", "num_ctx": 4096})
    monkeypatch.setenv("LT_MODEL", "aya-expanse:8b")
    monkeypatch.setenv("LT_NUM_CTX", "2048")
    s = Settings.load(f)
    assert (s.model, s.num_ctx) == ("aya-expanse:8b", 2048)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("{not json", "invalid JSON"),
        ("[1, 2]", "JSON object"),
        ({"modle": "x"}, "unknown key"),
        ({"num_ctx": "big"}, "must be a int"),
        ({"num_ctx": 0}, "positive"),
        ({"model": 3}, "must be a str"),
    ],
)
def test_invalid_file(tmp_path, content, message):
    f = _write(tmp_path / "s.json", content)
    with pytest.raises(SettingsError, match=message):
        Settings.load(f)


def test_cli_flag_overrides_file_and_reports_errors(tmp_path, monkeypatch, capsys):
    f = _write(tmp_path / "s.json", {"model": "qwen3:8b", "num_ctx": 4096})
    monkeypatch.setenv("LT_SETTINGS", str(f))
    assert cli.main(["--model", "aya-expanse:8b", "settings"]) == 0
    out = capsys.readouterr().out
    assert "model        = aya-expanse:8b" in out
    assert "num_ctx      = 4096" in out
    assert str(f) in out and "found" in out

    _write(f, {"modle": "typo"})
    assert cli.main(["settings"]) == 1
    assert "unknown key" in capsys.readouterr().err


def test_translate_uses_file_model_and_num_ctx_flag(tmp_path, monkeypatch):
    f = _write(tmp_path / "s.json", {"model": "qwen3:8b", "num_ctx": 4096})
    monkeypatch.setenv("LT_SETTINGS", str(f))
    fake = FakeOllama()
    real_client = cli.OllamaClient
    monkeypatch.setattr(
        cli, "OllamaClient", lambda **kw: real_client(transport=fake.transport, **kw)
    )
    src = tmp_path / "ch.txt"
    src.write_text(SAMPLE, encoding="utf-8")
    dbp = str(tmp_path / "t.db")
    cli.main(["--db", dbp, "new-project", "P"])
    cli.main(["--db", dbp, "import", "1", str(src)])

    assert cli.main(["--db", dbp, "translate", "1", "--quiet", "--no-extract", "--no-summary"]) == 0
    assert (fake.models_used, fake.num_ctx_used) == (["qwen3:8b"], [4096])

    fake.models_used.clear()
    fake.num_ctx_used.clear()
    args = ["--db", dbp, "translate", "1", "--retranslate", "--num-ctx", "2048"]
    assert cli.main([*args, "--no-extract", "--no-summary"]) == 0
    assert fake.num_ctx_used == [2048]
