"""FastAPI app factory."""
from __future__ import annotations

import re
import secrets
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from scriptcut import __version__
from scriptcut.config import Paths
from scriptcut.extensions import GateMiddleware, load_extensions
from scriptcut.server.security import SecurityMiddleware, cookie_name, token_matches

WEB = Path(__file__).resolve().parent.parent / "web"
VERSIONED = re.compile(r"/v/[0-9a-f]+(/(?:js/|ext/|app[.]css$).*)")


class VersionedFiles:
    """Serves /v/<tag>/js/... as /js/... The page uses a new tag on every start, so a browser can never run
    scripts it kept from an older ScriptCut. Relative imports inside the scripts keep the tag."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and "/.." not in scope["path"] and (match := VERSIONED.fullmatch(scope["path"])):
            scope = {**scope, "path": match[1], "raw_path": match[1].encode()}
        return await self.app(scope, receive, send)


def create_app(paths: Paths, token: str, port: int, extension_entries: Optional[list] = None) -> FastAPI:
    paths.ensure()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, title="ScriptCut")
    app.state.paths = paths
    app.state.token = token
    app.state.port = port

    api = APIRouter(prefix="/api")

    @api.get("/health")
    @api.post("/health")
    def health():
        return {"ok": True, "version": __version__}

    @api.get("/session")
    def session(request: Request):
        """Tells the page whether it runs on another device, where Explorer and setup are not offered."""
        return {"remote": bool(request.scope.get("scriptcut_remote"))}

    run_id = secrets.token_hex(8)

    @api.get("/restart")
    def run():
        """A new id after every start, so a waiting page knows when to reload."""
        return {"id": run_id}

    @api.post("/restart")
    def restart():
        if app.state.jobs.active():
            raise HTTPException(409, "ScriptCut is still working. Restart it when that has finished.")
        if not hasattr(app.state, "restart"):
            raise HTTPException(409, "Close ScriptCut and start it again.")
        app.state.restart()
        return {"id": run_id}

    app.include_router(api)
    for router in _feature_routers(app):
        app.include_router(router)
    load_extensions(app, extension_entries)

    tag = secrets.token_hex(4)
    page = (WEB / "index.html").read_text(encoding="utf-8")
    for name in ("js/app.js", "app.css"):
        page = page.replace(f'"/{name}"', f'"/v/{tag}/{name}"')

    @app.get("/", include_in_schema=False)
    def index(request: Request, t: str | None = None):
        if t is not None:
            if not token_matches(t, token):
                return JSONResponse({"detail": "This link has expired. Start ScriptCut again."}, status_code=401)
            resp = RedirectResponse("/", status_code=303)
            resp.set_cookie(cookie_name(port), token, httponly=True, samesite="strict", path="/")
            return resp
        return HTMLResponse(page, headers={"cache-control": "no-store"})

    app.mount("/", StaticFiles(directory=WEB, html=False), name="web")
    if app.state.extensions["gate"]:
        app.add_middleware(GateMiddleware, gate=app.state.extensions["gate"])
    app.add_middleware(SecurityMiddleware, token=token, port=port, remote=app.state.extensions["remote_access"])
    # Added last, so it runs first and every check sees the real path.
    app.add_middleware(VersionedFiles)
    return app


def _feature_routers(app: FastAPI):
    """Routers added by later tasks. Each module exposes build(app) -> APIRouter."""
    import importlib
    routers = []
    for name in ("routes_projects", "routes_setup", "routes_media", "routes_edit", "routes_export"):
        try:
            module = importlib.import_module(f"scriptcut.server.{name}")
        except ModuleNotFoundError as exc:
            if exc.name == f"scriptcut.server.{name}":
                continue
            raise
        routers.append(module.build(app))
    return routers
