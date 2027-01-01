"""One pure-ASGI middleware: Host check, exact Origin check for requests with a body, session cookie for /api.

- Host must be 127.0.0.1:<port> or localhost:<port> (blocks DNS-rebinding).
- POST / PUT / PATCH / DELETE must carry an Origin equal to http://127.0.0.1:<port> or http://localhost:<port>.
- Every /api/* request needs the sc_session cookie (a random token set by the launcher URL).
- An extension can add a listener for another device (Host.set_remote_access). It decides which requests are its own
  (`owns`), who is let in (`knows`) and may answer a request itself (`answer` returns True). The Host and Origin checks
  stay here, and what acts on this PC is refused for the other device (`pc_only`).
"""
from __future__ import annotations

import hmac
import json

from starlette.requests import cookie_parser

COOKIE_PREFIX = "sc_session_"


def cookie_name(port: int) -> str:
    """Browsers share 127.0.0.1 cookies across ports, so the name carries the port."""
    return f"{COOKIE_PREFIX}{port}"
BODY_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def pc_only(method: str, path: str) -> bool:
    """Things that act on the PC itself stay on the PC."""
    return (path.startswith("/api/export/folder") or path == "/api/restart" or path.endswith("/reveal")
            or (path.startswith("/api/setup/") and method != "GET"))


CSP = ("default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
       "connect-src 'self'; font-src 'self'; style-src 'self'; script-src 'self'; "
       "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


def _headers(scope) -> dict:
    out = {}
    for k, v in scope.get("headers") or []:
        out[k.decode("latin-1").lower()] = v.decode("latin-1")
    return out


def _cookie(header: str, name: str) -> str | None:
    """Tolerant parser: other local apps' odd cookies must not hide ours."""
    if not header:
        return None
    return cookie_parser(header).get(name)


def token_matches(candidate: str | None, token: str) -> bool:
    return bool(candidate) and hmac.compare_digest(candidate.encode(), token.encode())


class SecurityMiddleware:
    def __init__(self, app, *, token: str, port: int, remote=None):
        self.app = app
        self.remote = remote
        self.token = token
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
        self.cookie = cookie_name(port)

    async def _reject(self, send, status: int, message: str):
        body = json.dumps({"detail": message}).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode()),
                                (b"x-content-type-options", b"nosniff")]})
        await send({"type": "http.response.body", "body": body})

    async def _reject_ws(self, send):
        await send({"type": "websocket.close", "code": 1008})

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = _headers(scope)
        host = headers.get("host", "")
        away = self.remote is not None and self.remote.owns(scope, host)
        origins = {f"http://{host}"} if away else self.origins
        cookies = headers.get("cookie", "")
        known = (self.remote.knows(cookies) if away
                 else token_matches(_cookie(cookies, self.cookie), self.token))
        if scope["type"] == "websocket":
            if not (away or host in self.hosts) or headers.get("origin") not in origins or not known:
                return await self._reject_ws(send)
            return await self.app(scope, receive, send)
        if not away and host not in self.hosts:
            return await self._reject(send, 400, "Bad host")
        method = scope.get("method", "GET").upper()
        if method in BODY_METHODS and headers.get("origin") not in origins:
            return await self._reject(send, 403, "Bad origin")
        path = scope.get("path", "")
        if away:
            if await self.remote.answer(scope, known, receive, send):
                return
            if not known and (path == "/api" or path.startswith("/api/")):
                return await self._reject(send, 401, "This device is not connected.")
            if pc_only(method, path):
                return await self._reject(send, 403, "Do this on your PC.")
            scope = {**scope, "scriptcut_remote": True}
        elif path == "/api" or path.startswith("/api/"):
            if not known:
                return await self._reject(send, 401, "Open ScriptCut from its launcher")

        is_api = path.startswith("/api/")

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                extra = [(b"x-content-type-options", b"nosniff"),
                         (b"referrer-policy", b"no-referrer"),
                         (b"content-security-policy", CSP.encode()),
                         (b"x-frame-options", b"DENY")]
                if is_api:
                    extra.append((b"cache-control", b"no-store"))
                elif not any(k.lower() == b"cache-control" for k, _ in message.get("headers") or []):
                    extra.append((b"cache-control", b"no-cache"))
                message = {**message, "headers": list(message.get("headers") or []) + extra}
            await send(message)

        return await self.app(scope, receive, send_with_headers)
