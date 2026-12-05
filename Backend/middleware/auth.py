"""Shared-secret auth between the backend and the TARS overlay.

Why this exists: the backend listens on 127.0.0.1, and so can every web page
open in the user's browser. CORS does not stop a page from *sending* requests,
so with no auth any site could start an agent turn ("run this command"), read
the confirmation id off the stream, and approve its own confirmation. That is
remote code execution from a drive-by page.

So every request must carry a token that only local processes can read:

  * On startup the backend writes a fresh random token to ~/.tars/token.
  * The Electron main process reads that file and attaches the token to every
    request bound for the backend, at the network layer. Renderer code never
    sees or handles it.
  * A web page cannot read the user's files, so it cannot get the token.

/health stays public: it reveals only the provider and model name, and the
launcher and Electron poll it before the token exists.
"""
import hmac
import os
import secrets
from pathlib import Path
from typing import Optional

from starlette.responses import JSONResponse

TOKEN_HEADER = b"x-tars-token"
TOKEN_PATH = Path.home() / ".tars" / "token"
# The Spotify callback is a redirect from the user's browser, which can't send
# the token; it is guarded by its one-time PKCE state instead.
PUBLIC_PATHS = frozenset({"/health", "/api/v1/spotify/callback"})

_token: Optional[str] = None


def init_token() -> str:
    """Generate this run's token and write it where the overlay can read it."""
    global _token
    _token = secrets.token_urlsafe(32)
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    # 0o600 so other users on the machine can't read it. (On Windows the mode
    # is mostly ignored, but the profile directory is already user-only.)
    fd = os.open(TOKEN_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(_token)
    return _token


def _supplied_token(scope) -> Optional[str]:
    for name, value in scope.get("headers", []):
        if name.lower() == TOKEN_HEADER:
            return value.decode("latin-1")
    return None


def _is_authorized(scope) -> bool:
    supplied = _supplied_token(scope)
    # Fail closed: no token generated yet means nobody is authorized.
    if not _token or not supplied:
        return False
    return hmac.compare_digest(supplied, _token)


class TokenAuthMiddleware:
    """Pure ASGI middleware, so it covers WebSockets as well as HTTP.

    (`@app.middleware("http")` never sees WebSocket handshakes, which would
    leave /api/v1/stream/ wide open.)
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            return await self.app(scope, receive, send)

        if kind == "http":
            # CORS preflights carry no custom headers by design, and answering
            # one grants nothing on its own: the real request still needs the
            # token.
            if scope["method"] == "OPTIONS" or scope["path"] in PUBLIC_PATHS:
                return await self.app(scope, receive, send)
            if not _is_authorized(scope):
                response = JSONResponse(
                    status_code=401,
                    content={"error": "Unauthorized", "detail": "Missing or invalid TARS token."},
                )
                return await response(scope, receive, send)
            return await self.app(scope, receive, send)

        # WebSocket: closing before accept makes the server reject the
        # handshake with a 403.
        if not _is_authorized(scope):
            await receive()  # the websocket.connect message
            await send({"type": "websocket.close", "code": 1008})
            return
        return await self.app(scope, receive, send)
