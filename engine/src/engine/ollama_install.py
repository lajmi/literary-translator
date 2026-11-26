"""Installing Ollama for the user (Windows only), from the first-run wizard.

This is the engine's only connection to anything but the local Ollama, and it only
happens when the user clicks "Install Ollama". It downloads Ollama's official
installer from Ollama's GitHub releases and never sends anything:

1. The latest release tag is read from the ``releases/latest`` redirect.
2. That release's ``sha256sum.txt`` gives the installer's checksum.
3. ``OllamaSetup.exe`` (about 2 GB) is downloaded to the cache folder. A dropped
   connection or a cancelled download resumes where it stopped (HTTP Range).
4. The file must match the checksum, and Windows must accept its Authenticode
   signature with a certificate issued to "Ollama Inc."; otherwise it is deleted and
   never run.
5. The installer runs with ``/SILENT`` (Ollama installs per user: no administrator
   rights, and it starts Ollama when it finishes). We then wait for Ollama to answer.

On Linux, installing Ollama needs an administrator password: the wizard keeps its
instructions there.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import httpx
from platformdirs import user_cache_dir

from engine.config import APP_NAME

log = logging.getLogger(__name__)

RELEASES = "https://github.com/ollama/ollama/releases"
ASSET = "OllamaSetup.exe"
SIGNER = "Ollama Inc"
APPROX_SIZE = 2_000_000_000  # shown before the real size is known
INSTALLER_ARGS = ("/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-")
WAIT_FOR_OLLAMA = 90.0  # seconds after the installer finished
CHUNK = 1 << 20

_TAG = re.compile(r"/releases/tag/(v[0-9][\w.\-]*)$")

# Get-AuthenticodeSignature: the path comes in an environment variable, so nothing
# from outside is ever parsed as PowerShell code.
_PS_SIGNATURE = (
    "$s = Get-AuthenticodeSignature -LiteralPath $env:LT_VERIFY_PATH; "
    "@{status = [string]$s.Status; subject = [string]$s.SignerCertificate.Subject} "
    "| ConvertTo-Json -Compress"
)


class InstallError(Exception):
    """A step failed; the message is shown to the user (in English, under the
    Arabic summary)."""


def supported() -> bool:
    return sys.platform == "win32"


def cache_dir() -> Path:
    return Path(user_cache_dir(APP_NAME, appauthor=False)) / "ollama-installer"


def checksum_for(text: str, asset: str = ASSET) -> str:
    """The sha256 of ``asset`` in a ``sha256sum.txt`` (``<hex>  ./<name>``)."""
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*").removeprefix("./") == asset:
            digest = parts[0].lower()
            if re.fullmatch(r"[0-9a-f]{64}", digest):
                return digest
    raise InstallError(f"{asset} is not listed in the release's checksums")


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(CHUNK):
            h.update(block)
    return h.hexdigest()


def verify_signature(path: Path) -> None:
    """Windows must say the signature is valid, and the signer must be Ollama."""
    env = os.environ | {"LT_VERIFY_PATH": str(path)}
    try:
        done = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _PS_SIGNATURE],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        result = json.loads(done.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise InstallError(f"cannot check the installer's signature: {exc}") from exc
    status, subject = str(result.get("status")), str(result.get("subject") or "")
    if status != "Valid":
        raise InstallError(f"the installer's signature is not valid ({status})")
    if not re.search(rf"\b(O|CN)=\"?{re.escape(SIGNER)}\.?\"?(,|$)", subject):
        raise InstallError(f"the installer is signed by someone else: {subject}")


def run_installer(path: Path) -> int:
    """Run Ollama's installer and wait for it; its exit code (0 = installed).

    It gets none of our standard streams: Ollama, which it starts, must not hold the
    pipes between the app and the engine open."""
    quiet = subprocess.DEVNULL
    try:
        return subprocess.run(
            [str(path), *INSTALLER_ARGS], stdin=quiet, stdout=quiet, stderr=quiet, check=False
        ).returncode
    except OSError as exc:
        raise InstallError(f"cannot start the installer: {exc}") from exc


@dataclass
class InstallProgress:
    # idle → downloading → verifying → installing → starting → done
    # (or failed / cancelled; a failed or cancelled one can be started again)
    state: str = "idle"
    version: str | None = None
    completed: int = 0
    total: int = 0
    error: str | None = None

    @property
    def active(self) -> bool:
        return self.state in ("downloading", "verifying", "installing", "starting")

    def to_dict(self) -> dict:
        percent = round(100 * self.completed / self.total, 1) if self.total else 0.0
        return {
            "supported": supported(),
            "state": self.state,
            "version": self.version,
            "completed": self.completed,
            "total": self.total or APPROX_SIZE,
            "percent": 100.0 if self.state == "done" else percent,
            "error": self.error,
        }


class OllamaInstaller:
    """One install at a time, run in the background like model downloads."""

    def __init__(
        self,
        ollama_running: Callable[[], Awaitable[bool]],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        folder: Path | None = None,
        verify: Callable[[Path], None] = verify_signature,
        install: Callable[[Path], int] = run_installer,
        wait_seconds: float = WAIT_FOR_OLLAMA,
    ) -> None:
        self._running = ollama_running
        self._transport = transport
        self._folder = folder
        self._verify = verify
        self._install = install
        self._wait = wait_seconds
        self.progress = InstallProgress()
        self._task: asyncio.Task | None = None

    @property
    def folder(self) -> Path:
        return self._folder or cache_dir()

    def start(self) -> InstallProgress:
        if self.progress.active:
            return self.progress
        self.progress = InstallProgress(state="downloading")
        self._task = asyncio.create_task(self._run(self.progress))
        return self.progress

    async def cancel(self) -> bool:
        """Stop a download (the part received is kept for next time) or clear a
        finished one. False while the installer itself runs: it can't be stopped."""
        if self.progress.state in ("verifying", "installing", "starting"):
            return False
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if not self.progress.active:
            self.progress = InstallProgress()
        return True

    async def close(self) -> None:
        if self.progress.state == "downloading":
            await self.cancel()

    async def _run(self, p: InstallProgress) -> None:
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                follow_redirects=True,
                timeout=httpx.Timeout(30.0, read=60.0),
                headers={"User-Agent": "literary-translator"},
            ) as http:
                p.version = await self._latest_tag(http)
                base = f"{RELEASES}/download/{p.version}"
                expected = checksum_for(await self._text(http, f"{base}/sha256sum.txt"))
                path = self.folder / f"OllamaSetup-{p.version}.exe"
                await self._download(http, f"{base}/{ASSET}", path, p)
            p.state = "verifying"
            if await asyncio.to_thread(sha256_of, path) != expected:
                path.unlink(missing_ok=True)  # never resume from a corrupt file
                raise InstallError("the downloaded installer doesn't match its checksum")
            try:
                await asyncio.to_thread(self._verify, path)
            except InstallError:
                path.unlink(missing_ok=True)
                raise
            p.state = "installing"
            code = await asyncio.to_thread(self._install, path)
            if code != 0:
                raise InstallError(f"Ollama's installer stopped (exit code {code})")
            path.unlink(missing_ok=True)
            p.state = "starting"
            await self._wait_for_ollama()
            p.state = "done"
        except asyncio.CancelledError:
            p.state = "cancelled"
            raise
        except InstallError as exc:
            p.state, p.error = "failed", str(exc)
        except httpx.HTTPError as exc:
            p.state, p.error = "failed", f"download failed: {exc}"
        except OSError as exc:
            p.state, p.error = "failed", f"cannot save the installer: {exc}"
        if p.state == "failed":
            log.warning("installing Ollama failed: %s", p.error)

    async def _latest_tag(self, http: httpx.AsyncClient) -> str:
        resp = await http.get(f"{RELEASES}/latest", follow_redirects=False)
        found = _TAG.search(resp.headers.get("location", ""))
        if resp.status_code not in (301, 302, 303, 307, 308) or not found:
            raise InstallError(f"cannot find Ollama's latest version (HTTP {resp.status_code})")
        return found.group(1)

    async def _text(self, http: httpx.AsyncClient, url: str) -> str:
        resp = await http.get(url)
        resp.raise_for_status()
        return resp.text

    async def _download(
        self, http: httpx.AsyncClient, url: str, path: Path, p: InstallProgress
    ) -> None:
        """Download to ``<path>.part`` (resuming it) and rename it when complete."""
        if path.is_file():  # complete from an earlier attempt; the checksum decides
            p.completed = p.total = path.stat().st_size
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        for old in path.parent.glob("OllamaSetup-*"):
            if not old.name.startswith(path.name):
                old.unlink(missing_ok=True)  # an older version's leftovers
        part = path.with_name(path.name + ".part")
        have = part.stat().st_size if part.is_file() else 0
        headers = {"Range": f"bytes={have}-"} if have else {}
        async with http.stream("GET", url, headers=headers) as resp:
            if resp.status_code == 416:  # nothing left to send: the part is complete
                part.replace(path)
                p.completed = p.total = path.stat().st_size
                return
            resp.raise_for_status()
            if resp.status_code != 206:
                have = 0  # the server ignored Range: start again
            length = int(resp.headers.get("content-length") or 0)
            p.total = have + length if length else 0
            p.completed = have
            with part.open("ab" if have else "wb") as f:
                async for block in resp.aiter_bytes(CHUNK):
                    f.write(block)
                    p.completed += len(block)
        if p.total and p.completed != p.total:
            raise InstallError("the download stopped before the end; try again to resume")
        part.replace(path)

    async def _wait_for_ollama(self) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._wait
        while True:
            if await self._running():
                return
            if loop.time() >= deadline:
                raise InstallError(
                    "Ollama was installed but doesn't answer yet; open it from the Start menu"
                )
            await asyncio.sleep(min(2.0, self._wait))
