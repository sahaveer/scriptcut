"""Phone editing over the user's own Tailscale network. Off at every start.

ScriptCut gives no tunnel and no account: the user installs Tailscale on the PC and the phone. When phone editing is
turned on, a second listener opens on this PC's Tailscale address only (never on the home network or the internet).
The phone types an 8-digit code once and gets its own cookie. Ten wrong codes turn phone editing off.
"""
from __future__ import annotations

import hmac
import html
import ipaddress
import os
import secrets
import shutil
import socket
import subprocess
import threading
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs

from fastapi import APIRouter, FastAPI, HTTPException, Request

TAILNET = ipaddress.ip_network("100.64.0.0/10")
FIRST_PORT = 8526
MAX_WRONG = 10
COOKIE = "sc_phone"
PAIR_PATH = "/phone-pair"
OPEN_FILES = ("/app.css", "/scriptcut-mark.png")   # what the code page needs before the phone is let in
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

NOT_INSTALLED = ("Tailscale was not found on this PC. Install it from tailscale.com on this PC and on your phone, "
                 "sign in to the same account on both, then turn this on again.")
NOT_CONNECTED = "Tailscale is not connected on this PC. Open Tailscale, connect, then turn this on again."


class PhoneError(Exception):
    """Shown to the user as written."""


def tailscale_address() -> str:
    exe = shutil.which("tailscale")
    if not exe:
        usual = Path(os.environ.get("ProgramFiles", "")) / "Tailscale" / "tailscale.exe"
        if not usual.is_file():
            raise PhoneError(NOT_INSTALLED)
        exe = str(usual)
    try:
        out = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, timeout=10, creationflags=_NO_WINDOW)
        address = ipaddress.ip_address(out.stdout.split()[0])
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        raise PhoneError(NOT_CONNECTED)
    if out.returncode != 0 or address not in TAILNET:
        raise PhoneError(NOT_CONNECTED)
    return str(address)


def _listen(ip: str) -> socket.socket:
    for port in range(FIRST_PORT, FIRST_PORT + 20):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind((ip, port))
            return sock
        except OSError:
            sock.close()
    raise PhoneError("ScriptCut could not open a connection for your phone. Restart Tailscale, then try again.")


class PhoneAccess:
    def __init__(self, app: FastAPI):
        self._app, self._lock = app, threading.Lock()
        self._server = None
        self.ip = self.host = self.code = self.token = ""
        self.wrong = 0

    @property
    def on(self) -> bool:
        return bool(self.host)

    def status(self) -> dict:
        return {"on": self.on, "address": f"http://{self.host}" if self.on else None, "code": self.code or None}

    def start(self) -> dict:
        import uvicorn
        with self._lock:
            if self.on:
                return self.status()
            ip = tailscale_address()
            sock = _listen(ip)
            self._server = uvicorn.Server(uvicorn.Config(self._app, log_level="warning", lifespan="off"))
            threading.Thread(target=self._server.run, kwargs={"sockets": [sock]}, name="scriptcut-phone",
                             daemon=True).start()
            self.wrong, self.ip = 0, ip
            self.code, self.token = f"{secrets.randbelow(10 ** 8):08d}", secrets.token_urlsafe(32)
            self.host = f"{ip}:{sock.getsockname()[1]}"
            return self.status()

    def stop(self) -> dict:
        self.host = self.ip = self.code = self.token = ""
        server, self._server = self._server, None
        if server is not None:
            server.should_exit = True
        return self.status()

    # ---------- requests from the phone (called by SecurityMiddleware) ----------
    def owns(self, scope, host: str) -> bool:
        """True for a request that came in on the phone listener with its exact address."""
        return self.on and host == self.host and (scope.get("server") or ("",))[0] == self.ip

    def knows(self, cookie: Optional[str]) -> bool:
        return self.on and bool(cookie) and hmac.compare_digest(cookie.encode(), self.token.encode())

    @staticmethod
    def pc_only(method: str, path: str) -> bool:
        """Things that act on the PC itself stay on the PC."""
        return (path.startswith(("/api/phone/", "/api/export/folder")) or path.endswith("/reveal")
                or (path.startswith("/api/setup/") and method != "GET"))

    def check_code(self, typed: str) -> bool:
        typed = "".join(typed.split())
        with self._lock:
            if self.on and hmac.compare_digest(typed.encode(), self.code.encode()):
                self.wrong = 0
                return True
            self.wrong += 1
            too_many = self.wrong >= MAX_WRONG
        if too_many:
            self.stop()
        return False

    async def pair(self, receive, send) -> None:
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if len(body) > 256 or not message.get("more_body"):
                break
        typed = parse_qs(body[:256].decode("latin-1")).get("code", [""])[0]
        if not self.check_code(typed):
            text = "That code is not right. Check it on your PC." if self.on else \
                "Too many wrong codes. Turn phone editing on again on your PC."
            return await self.page(send, 401, text)
        cookie = f"{COOKIE}={self.token}; Path=/; HttpOnly; SameSite=Strict"
        await send({"type": "http.response.start", "status": 303,
                    "headers": [(b"location", b"/"), (b"set-cookie", cookie.encode()), (b"content-length", b"0")]})
        await send({"type": "http.response.body", "body": b""})

    async def page(self, send, status: int = 200, error: str = "") -> None:
        note = f'<p class="error-text" role="alert">{html.escape(error)}</p>' if error else ""
        body = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>ScriptCut</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="/app.css"></head>
<body><main><form class="setup card" method="post" action="{PAIR_PATH}"><h1>ScriptCut on your phone</h1>
<label for="code" class="lead">Type the code shown on your PC</label>
<input id="code" name="code" class="code-input" inputmode="numeric" autocomplete="one-time-code" maxlength="9" required autofocus>
{note}<button class="btn btn-primary btn-wide">Continue</button></form></main></body></html>""".encode()
        # same-origin, not no-referrer: a form sent under no-referrer carries "Origin: null".
        headers = [(b"content-type", b"text/html; charset=utf-8"), (b"content-length", str(len(body)).encode()),
                   (b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"),
                   (b"referrer-policy", b"same-origin"), (b"x-frame-options", b"DENY"),
                   (b"content-security-policy", b"default-src 'none'; style-src 'self'; font-src 'self'; img-src 'self'; "
                                                b"form-action 'self'; base-uri 'none'; frame-ancestors 'none'")]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})


def build(app: FastAPI) -> APIRouter:
    phone: PhoneAccess = app.state.phone
    r = APIRouter(prefix="/api")

    @r.get("/session")
    def session(request: Request):
        """Tells the page whether it runs on the phone, where Explorer and setup are not offered."""
        return {"phone": bool(request.scope.get("scriptcut_phone"))}

    @r.get("/phone/status")
    def status():
        return phone.status()

    @r.post("/phone/start")
    def start():
        try:
            return phone.start()
        except PhoneError as exc:
            raise HTTPException(409, str(exc)) from exc

    @r.post("/phone/stop")
    def stop():
        return phone.stop()

    return r
