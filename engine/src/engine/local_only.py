"""ASGI middleware: only the desktop app may talk to the engine.

CORS merely hides replies from other web pages; a page could still send a request to
the port (or use DNS rebinding). Requests whose ``Host`` isn't this machine, or whose
``Origin`` is another site, are refused. Plain ASGI rather than Starlette's
``BaseHTTPMiddleware``, which gets in the way of streaming and disconnects.
"""

from __future__ import annotations

import json
from collections.abc import Collection

LOCAL_NAMES = {"127.0.0.1", "localhost", "testserver"}  # testserver: FastAPI's TestClient


class LocalOnly:
    def __init__(self, app, origins: Collection[str]) -> None:
        self.app = app
        self.origins = set(origins)

    def allowed(self, host: str, origin: str) -> bool:
        if host.rsplit(":", 1)[0] not in LOCAL_NAMES:
            return False
        return not origin or origin in self.origins or origin == f"http://{host}"

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http":
            headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
            if not self.allowed(headers.get("host", ""), headers.get("origin", "")):
                body = json.dumps({"detail": "requests from other sites are refused"}).encode()
                content_type = [(b"content-type", b"application/json")]
                await send({"type": "http.response.start", "status": 403, "headers": content_type})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)
