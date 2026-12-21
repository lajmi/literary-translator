"""``engine serve``: run the API, standalone or as the desktop app's sidecar.

Sidecar mode (``--sidecar``) is a small contract with the Tauri app:

- **Port.** With ``--port 0`` the engine binds a free localhost port itself and
  keeps the socket, so nothing can take the port in between.
- **Handshake.** JSON lines on stdout, nothing else:
  ``{"event": "starting", "version", "log_dir", "pid"}`` as soon as possible, then
  ``{"event": "listening", "port"}`` once the socket is bound. The app then waits
  until ``GET /health?engine_only=true`` answers.
- **No orphan.** The app keeps the engine's stdin open. When it closes it, or dies
  for any reason, the engine reads end-of-file and exits: gracefully, or by force
  after ``FORCE_EXIT_AFTER`` seconds if a request is still streaming.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import sys
import threading
import time
from collections.abc import Callable
from contextlib import closing
from typing import Any

import uvicorn

from engine import __version__, db
from engine.config import Settings
from engine.logs import setup_logging

log = logging.getLogger("engine.serve")
HOST = "127.0.0.1"  # never anything else: a private backend for the desktop app
GRACEFUL_SECONDS = 2
FORCE_EXIT_AFTER = 4.0


def bind(port: int) -> socket.socket:
    """Listening socket on 127.0.0.1:``port`` (0: any free port)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if sys.platform != "win32":  # on Windows SO_REUSEADDR would allow port stealing
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((HOST, port))
    except OSError:
        sock.close()
        raise
    sock.listen(128)
    return sock


def announce(event: str, **data: Any) -> None:
    print(json.dumps({"event": event, **data}), flush=True)


def watch_parent(stop: Callable[[], None], stream_fd: int = 0) -> threading.Thread:
    """Call ``stop`` when ``stream_fd`` (stdin) reaches end-of-file, then make sure
    the process ends even if a request keeps the server busy."""

    def run() -> None:
        try:
            while os.read(stream_fd, 1024):
                pass
        except OSError:
            pass  # a closed pipe is also the end
        log.info("parent closed stdin: stopping")
        stop()
        time.sleep(FORCE_EXIT_AFTER)
        log.warning("still busy after %.0fs: forcing exit", FORCE_EXIT_AFTER)
        logging.shutdown()
        os._exit(0)

    thread = threading.Thread(target=run, name="watch-parent", daemon=True)
    thread.start()
    return thread


def serve(settings: Settings, port: int, sidecar: bool = False) -> int:
    if sidecar:
        folder = setup_logging()
        announce("starting", version=__version__, log_dir=str(folder), pid=os.getpid())
        log.info("engine %s starting (pid %d)", __version__, os.getpid())
    try:
        sock = bind(port)
    except OSError as exc:
        log.error("cannot listen on %s:%d: %s", HOST, port, exc)
        print(f"error: cannot listen on {HOST}:{port}: {exc}", file=sys.stderr)
        return 1
    try:
        from engine.api import create_app  # slow import: after the first handshake line

        config = uvicorn.Config(
            create_app(settings, unload_on_exit=sidecar),
            log_config=None if sidecar else uvicorn.config.LOGGING_CONFIG,
            access_log=not sidecar,
            timeout_graceful_shutdown=GRACEFUL_SECONDS,
        )
        with closing(db.connect(settings.resolved_db_path)):
            pass  # migrate now: a failure is reported on stderr with its reason
        server = uvicorn.Server(config)
        if sidecar:

            def stop() -> None:
                server.should_exit = True

            watch_parent(stop)
            announce("listening", port=sock.getsockname()[1])
        else:
            print(f"Engine on http://{HOST}:{sock.getsockname()[1]}", file=sys.stderr)
        server.run(sockets=[sock])
        log.info("engine stopped")
        return 0 if server.started else 1
    except Exception as exc:
        log.exception("engine failed")
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        sock.close()
