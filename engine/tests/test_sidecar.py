"""Phase 7: the engine as the app's sidecar — handshake, ports, no orphan process.

These start the real engine as a subprocess (Ollama isn't needed)."""

import contextlib
import json
import os
import socket
import subprocess
import sys
import time

import httpx
import pytest

from engine import __version__
from engine.serve import bind


class Sidecar:
    def __init__(self, tmp_path, *args):
        env = os.environ | {
            "LT_SETTINGS": str(tmp_path / "settings.json"),
            # platformdirs: keep logs and data out of the real folders
            "XDG_STATE_HOME": str(tmp_path / "state"),
            "LOCALAPPDATA": str(tmp_path / "local"),
            "LT_OLLAMA_URL": "http://127.0.0.1:9",  # nothing listens: Ollama is missing
            "PYTHONUNBUFFERED": "1",
        }
        self.process = subprocess.Popen(
            [
                *(sys.executable, "-m", "engine.cli"),
                *("--db", str(tmp_path / "lib" / "library.db"), "serve"),
                *(args or ("--sidecar", "--port", "0")),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )

    def event(self):
        line = self.process.stdout.readline()
        assert line, self.process.stderr.read().decode()
        return json.loads(line)

    def wait_ready(self):
        self.starting = self.event()
        self.listening = self.event()
        url = f"http://127.0.0.1:{self.listening['port']}"
        for _ in range(200):
            with contextlib.suppress(httpx.TransportError):
                if httpx.get(f"{url}/health?engine_only=true").status_code == 200:
                    return url
            time.sleep(0.05)
        raise AssertionError("engine not ready")


@pytest.fixture
def start(tmp_path):
    started = []

    def run(*args):
        s = Sidecar(tmp_path, *args)
        started.append(s)
        return s

    yield run
    for s in started:
        s.process.kill()
        s.process.wait()
        for stream in (s.process.stdin, s.process.stdout, s.process.stderr):
            with contextlib.suppress(OSError):
                stream.close()


def test_handshake_free_port_and_health_without_ollama(start, tmp_path):
    s = start()
    url = s.wait_ready()
    assert s.starting["event"] == "starting" and s.starting["version"] == __version__
    assert s.starting["pid"] == s.process.pid
    assert s.listening["event"] == "listening" and s.listening["port"] > 1024
    health = httpx.get(f"{url}/health", timeout=20)
    assert health.status_code == 503 and health.json()["ollama"] is False
    assert (tmp_path / "lib" / "library.db").is_file()
    from pathlib import Path

    log = Path(s.starting["log_dir"]) / "engine.log"
    assert str(tmp_path) in str(log) and "starting" in log.read_text(encoding="utf-8")


def test_engine_exits_when_the_app_closes_its_stdin(start):
    s = start()
    s.wait_ready()
    s.process.stdin.close()
    assert s.process.wait(timeout=10) == 0


def test_engine_exits_even_if_a_request_never_ends(start):
    s = start()
    url = s.wait_ready()
    port = int(url.rsplit(":", 1)[1])
    with socket.create_connection(("127.0.0.1", port)) as hanging:
        hanging.sendall(b"POST /projects HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 99\r\n\r\n")
        time.sleep(0.2)
        s.process.stdin.close()
        s.process.wait(timeout=12)


def test_two_engines_get_different_ports(start, tmp_path):
    a, b = start(), start()
    assert a.wait_ready() != b.wait_ready()


def test_port_in_use_is_reported(start):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        s = start("--sidecar", "--port", str(taken.getsockname()[1]))
        _, err = s.process.communicate(timeout=20)
    assert s.process.returncode == 1 and b"cannot listen" in err


def test_startup_failure_says_why(start, tmp_path):
    """A library written by a newer version: the reason is on stderr."""
    import sqlite3

    (tmp_path / "lib").mkdir()
    with contextlib.closing(sqlite3.connect(tmp_path / "lib" / "library.db")) as conn:
        conn.execute("PRAGMA user_version = 999")
    s = start()
    _, err = s.process.communicate(timeout=20)
    assert s.process.returncode == 1 and b"newer version" in err


def test_bind_listens_on_localhost_only():
    sock = bind(0)
    try:
        assert sock.getsockname()[0] == "127.0.0.1" and sock.getsockname()[1] > 0
        with pytest.raises(OSError):
            bind(sock.getsockname()[1])
    finally:
        sock.close()
