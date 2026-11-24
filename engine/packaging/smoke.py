"""Smoke test of the frozen engine (standard library only, run in CI on every OS):

    python packaging/smoke.py [path/to/lt-engine] [--runs 3]

Starts it as the app does (free port, handshake), uses the parts that depend on
bundled files or native libraries (SQLite FTS5, DOCX, EPUB fonts, seeds), closes its
stdin and checks that it exits. Prints the cold-start time of each run.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

EXE = "lt-engine.exe" if sys.platform == "win32" else "lt-engine"
DEFAULT = Path(__file__).resolve().parents[1] / "dist" / "lt-engine" / EXE


def call(url, method="GET", body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data, {"Content-Type": "application/json"}, method=method)
    with urllib.request.urlopen(req, timeout=60) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else None


def run(exe: Path, first: bool) -> float:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        env = os.environ | {
            "LT_SETTINGS": str(Path(tmp) / "settings.json"),
            "XDG_STATE_HOME": str(Path(tmp) / "state"),
            "LT_OLLAMA_URL": "http://127.0.0.1:9",
        }
        started = time.perf_counter()
        process = subprocess.Popen(
            [str(exe), "--db", str(Path(tmp) / "library.db"), "serve", "--sidecar", "--port", "0"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env=env,
        )
        try:
            starting = json.loads(process.stdout.readline())
            port = json.loads(process.stdout.readline())["port"]
            url = f"http://127.0.0.1:{port}"
            while True:
                try:
                    call(f"{url}/health?engine_only=true")
                    break
                except urllib.error.URLError:
                    if time.perf_counter() - started > 60:
                        raise
                    time.sleep(0.02)
            cold = time.perf_counter() - started
            if first:
                check(url, Path(tmp), starting)
        finally:
            process.stdin.close()
            try:
                code = process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                raise
            process.stdout.close()
        assert code == 0, f"exit code {code}"
        return cold


def check(url: str, tmp: Path, starting: dict) -> None:
    assert starting["version"] != "0.0.0", "no VERSION in the bundle"
    seeded = call(f"{url}/setup/seed", "POST")
    assert seeded["style"] > 0 and seeded["phrasebook"] > 0, seeded
    pid = call(f"{url}/projects", "POST", {"title": "رواية"})["id"]
    body = {"title": "One", "sections": ["“Hello,” said the old policeman.", "She left."]}
    chapter = call(f"{url}/projects/{pid}/chapters", "POST", body)["id"]
    segment = call(f"{url}/chapters/{chapter}")["segments"][0]["id"]
    text = {"final_text": "«مرحبًا» قال الشُّرطيّ العجوز.", "status": "approved"}
    call(f"{url}/segments/{segment}", "PATCH", text)
    hits = call(f"{url}/projects/{pid}/search?q=policeman")  # FTS5
    assert hits["total"] == 1, hits
    for fmt in ("txt", "docx", "epub"):
        path = tmp / f"book.{fmt}"
        call(f"{url}/projects/{pid}/export", "POST", {"format": fmt, "path": str(path)})
        assert path.stat().st_size > 50, fmt
    assert (tmp / "book.epub").stat().st_size > 200_000, "fonts missing from the EPUB"
    call(f"{url}/backups", "POST")
    print(f"engine {starting['version']}: all checks passed")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", nargs="?", type=Path, default=DEFAULT)
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    times = [run(args.exe.resolve(), i == 0) for i in range(args.runs)]
    print("cold start: " + ", ".join(f"{t:.2f}s" for t in times))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
