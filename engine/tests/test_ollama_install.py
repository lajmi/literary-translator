"""Installing Ollama from the wizard (Windows): download, resume, checks, install.
GitHub, the signature check and the installer are all faked."""

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from engine import ollama_install
from engine.api import create_app
from engine.config import Settings
from engine.ollama_install import InstallError, OllamaInstaller, checksum_for

PAYLOAD = b"MZ fake installer " * 5000  # 90 kB
TAG = "v9.9.9"
BASE = f"https://github.com/ollama/ollama/releases/download/{TAG}"


class GitHub:
    """Ollama's releases: the latest redirect, the checksums and the installer
    (with HTTP Range). ``cut_at`` ends the first download early."""

    def __init__(self, payload=PAYLOAD, digest=None, cut_at=None, ranges=True):
        self.payload = payload
        self.digest = digest or hashlib.sha256(payload).hexdigest()
        self.cut_at = cut_at
        self.ranges = ranges
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        assert request.method == "GET" and not request.content  # nothing is ever sent
        if url == "https://github.com/ollama/ollama/releases/latest":
            return httpx.Response(
                302, headers={"location": f"https://github.com/ollama/ollama/releases/tag/{TAG}"}
            )
        if url == f"{BASE}/sha256sum.txt":
            return httpx.Response(200, text=f"abc  ./other.zip\n{self.digest}  ./OllamaSetup.exe\n")
        if url == f"{BASE}/OllamaSetup.exe":
            return httpx.Response(302, headers={"location": "https://assets.example/setup"})
        if url == "https://assets.example/setup":
            start = 0
            header = request.headers.get("range")
            if header and self.ranges:
                start = int(header.removeprefix("bytes=").rstrip("-"))
                if start >= len(self.payload):
                    return httpx.Response(416)
            body = self.payload[start:]
            length = len(body)
            if self.cut_at is not None:
                body, self.cut_at = body[: self.cut_at], None  # the connection drops
            status = 206 if start else 200
            return httpx.Response(status, headers={"content-length": str(length)}, content=body)
        return httpx.Response(404)


class Machine:
    """The signature check, the installer and Ollama coming up afterwards."""

    def __init__(self, signature_ok=True, exit_code=0, ollama_starts=True):
        self.signature_ok = signature_ok
        self.exit_code = exit_code
        self.ollama_starts = ollama_starts
        self.verified: list[bytes] = []
        self.installed: list[bytes] = []
        self.ollama_up = False

    def verify(self, path):
        self.verified.append(path.read_bytes())
        if not self.signature_ok:
            raise InstallError("the installer is signed by someone else: CN=Mallory")

    def install(self, path):
        self.installed.append(path.read_bytes())
        self.ollama_up = self.ollama_starts and self.exit_code == 0
        return self.exit_code

    async def running(self):
        return self.ollama_up


def installer(tmp_path, github, machine, wait=0.05):
    return OllamaInstaller(
        machine.running,
        transport=httpx.MockTransport(github),
        folder=tmp_path / "cache",
        verify=machine.verify,
        install=machine.install,
        wait_seconds=wait,
    )


def run(inst: OllamaInstaller):
    async def go():
        inst.start()
        await inst._task

    asyncio.run(go())
    return inst.progress


# --- the whole way ----------------------------------------------------------------------


def test_download_check_install_and_wait_for_ollama(tmp_path):
    github, machine = GitHub(), Machine()
    inst = installer(tmp_path, github, machine)
    p = run(inst)
    assert (p.state, p.version, p.error) == ("done", TAG, None)
    assert (p.completed, p.total, p.to_dict()["percent"]) == (len(PAYLOAD), len(PAYLOAD), 100.0)
    assert machine.verified == [PAYLOAD] and machine.installed == [PAYLOAD]
    assert list((tmp_path / "cache").iterdir()) == []  # the 2 GB file is removed
    assert {r.url.host for r in github.requests} == {"github.com", "assets.example"}


def test_checksum_file_parsing():
    digest = "a" * 64
    assert checksum_for(f"{digest}  ./OllamaSetup.exe\n") == digest
    assert checksum_for(f"{digest.upper()} *OllamaSetup.exe") == digest
    for text in ("", f"{digest}  ./OllamaSetup.exe.sig", "xyz  ./OllamaSetup.exe"):
        with pytest.raises(InstallError):
            checksum_for(text)


# --- never run a file that isn't Ollama's --------------------------------------------------


def test_a_wrong_checksum_is_deleted_and_never_run(tmp_path):
    machine = Machine()
    p = run(installer(tmp_path, GitHub(digest="0" * 64), machine))
    assert p.state == "failed" and "checksum" in p.error
    assert machine.verified == machine.installed == []
    assert list((tmp_path / "cache").iterdir()) == []


def test_a_bad_signature_is_deleted_and_never_run(tmp_path):
    machine = Machine(signature_ok=False)
    p = run(installer(tmp_path, GitHub(), machine))
    assert p.state == "failed" and "Mallory" in p.error
    assert machine.installed == [] and list((tmp_path / "cache").iterdir()) == []


@pytest.mark.parametrize(
    ("status", "subject", "ok"),
    [
        ("Valid", "CN=Ollama Inc., O=Ollama Inc., L=Palo Alto, S=California, C=US", True),
        ("Valid", 'CN="Ollama Inc.", O="Ollama Inc.", C=US', True),
        ("Valid", "CN=Not Ollama Inc. Ltd, O=Mallory, C=US", False),
        ("Valid", "CN=Mallory, O=Ollama Incorporated Fakes", False),
        ("HashMismatch", "CN=Ollama Inc., O=Ollama Inc.", False),
        ("NotSigned", "", False),
    ],
)
def test_signature_rules(monkeypatch, tmp_path, status, subject, ok):
    seen = {}

    def fake_run(args, **kw):
        seen.update(args=args, env=kw["env"])
        out = json.dumps({"status": status, "subject": subject})
        return subprocess.CompletedProcess(args, 0, stdout=out, stderr="")

    monkeypatch.setattr(ollama_install.subprocess, "run", fake_run)
    path = tmp_path / "OllamaSetup.exe"
    if ok:
        ollama_install.verify_signature(path)
    else:
        with pytest.raises(InstallError):
            ollama_install.verify_signature(path)
    assert seen["env"]["LT_VERIFY_PATH"] == str(path)  # the path is never in the code
    assert str(path) not in " ".join(seen["args"])


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own signature check")
def test_real_signature_check_on_windows(tmp_path):
    """The PowerShell call works: an unsigned file and a Microsoft-signed one are both
    refused, for the right reason."""
    unsigned = tmp_path / "OllamaSetup.exe"
    unsigned.write_bytes(b"MZ not really a program")
    with pytest.raises(InstallError, match="not valid"):
        ollama_install.verify_signature(unsigned)
    notepad = Path(os.environ["SYSTEMROOT"]) / "System32" / "notepad.exe"
    with pytest.raises(InstallError, match=r"signed by someone else|not valid") as caught:
        ollama_install.verify_signature(notepad)
    assert "cannot check" not in str(caught.value)


# --- resuming, cancelling, failures -------------------------------------------------------


def test_a_dropped_download_resumes_where_it_stopped(tmp_path):
    github, machine = GitHub(cut_at=30_000), Machine()
    inst = installer(tmp_path, github, machine)
    p = run(inst)
    assert p.state == "failed" and "resume" in p.error
    assert (tmp_path / "cache" / f"OllamaSetup-{TAG}.exe.part").stat().st_size == 30_000
    p = run(inst)
    assert p.state == "done" and machine.installed == [PAYLOAD]
    asset_requests = [r for r in github.requests if r.url.host == "assets.example"]
    assert asset_requests[-1].headers["range"] == "bytes=30000-"


def test_a_server_ignoring_range_starts_again(tmp_path):
    folder = tmp_path / "cache"
    folder.mkdir()
    (folder / f"OllamaSetup-{TAG}.exe.part").write_bytes(b"garbage")
    machine = Machine()
    p = run(installer(tmp_path, GitHub(ranges=False), machine))
    assert p.state == "done" and machine.installed == [PAYLOAD]


def test_old_versions_leftovers_are_removed(tmp_path):
    folder = tmp_path / "cache"
    folder.mkdir()
    (folder / "OllamaSetup-v0.1.0.exe.part").write_bytes(b"old")
    p = run(installer(tmp_path, GitHub(), Machine()))
    assert p.state == "done" and list(folder.iterdir()) == []


def test_installer_failure_and_ollama_not_answering(tmp_path):
    p = run(installer(tmp_path, GitHub(), Machine(exit_code=5)))
    assert p.state == "failed" and "exit code 5" in p.error
    p = run(installer(tmp_path / "b", GitHub(), Machine(ollama_starts=False)))
    assert p.state == "failed" and "Start menu" in p.error


def test_github_unreachable(tmp_path):
    def down(request):
        raise httpx.ConnectError("no network", request=request)

    p = run(installer(tmp_path, down, Machine()))
    assert p.state == "failed" and "no network" in p.error


def test_cancel_keeps_the_part_and_clears_the_state(tmp_path):
    async def go():
        machine = Machine()
        inst = installer(tmp_path, GitHub(), machine)

        original = inst._download

        async def stalled(http, url, path, p):
            part = path.with_name(path.name + ".part")
            part.parent.mkdir(parents=True, exist_ok=True)
            part.write_bytes(b"x" * 10)
            p.completed, p.total = 10, 100
            await asyncio.sleep(30)

        inst._download = stalled
        inst.start()
        await asyncio.sleep(0.05)
        assert inst.progress.state == "downloading" and inst.progress.completed == 10
        assert await inst.cancel()
        assert inst.progress.state == "idle"
        assert (tmp_path / "cache" / f"OllamaSetup-{TAG}.exe.part").is_file()
        inst._download = original
        return machine

    machine = asyncio.run(go())
    assert machine.installed == []


def test_the_installer_cant_be_cancelled_once_it_runs(tmp_path):
    inst = installer(tmp_path, GitHub(), Machine())
    inst.progress.state = "installing"
    assert asyncio.run(inst.cancel()) is False


# --- API ----------------------------------------------------------------------------------


def ollama_down(request):
    raise httpx.ConnectError("refused", request=request)


def api(tmp_path, inst, ollama=ollama_down):
    app = create_app(
        Settings(db_path=tmp_path / "lib.db"), transport=httpx.MockTransport(ollama), installer=inst
    )
    return TestClient(app)


def test_api_installs_on_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(ollama_install, "supported", lambda: True)
    monkeypatch.setattr("engine.api_system.supported", lambda: True)
    machine = Machine()
    with api(tmp_path, installer(tmp_path, GitHub(), machine)) as c:
        body = c.get("/ollama/install").json()
        assert (body["supported"], body["state"], body["total"]) == (True, "idle", 2_000_000_000)
        assert c.post("/ollama/install").status_code == 202
        for _ in range(200):
            body = c.get("/ollama/install").json()
            if body["state"] in ("done", "failed"):
                break
            time.sleep(0.01)
        assert (body["state"], body["percent"], body["version"]) == ("done", 100.0, TAG)
        assert c.delete("/ollama/install").status_code == 204
        assert c.get("/ollama/install").json()["state"] == "idle"


def test_api_refuses_elsewhere_and_when_ollama_runs(tmp_path, monkeypatch):
    machine = Machine()
    monkeypatch.setattr("engine.api_system.supported", lambda: False)
    with api(tmp_path, installer(tmp_path, GitHub(), machine)) as c:
        assert c.post("/ollama/install").status_code == 422
    monkeypatch.setattr("engine.api_system.supported", lambda: True)

    def ollama_up(request):
        return httpx.Response(200, json={"models": []})

    with api(tmp_path, installer(tmp_path, GitHub(), machine), ollama_up) as c:
        assert c.post("/ollama/install").status_code == 409
    assert machine.installed == []
