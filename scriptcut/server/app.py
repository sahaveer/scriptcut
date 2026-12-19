"""FastAPI app factory."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from scriptcut import __version__
from scriptcut.config import Paths
from scriptcut.extensions import load_extensions
from scriptcut.server.security import SecurityMiddleware, cookie_name, token_matches

WEB = Path(__file__).resolve().parent.parent / "web"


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

    app.include_router(api)
    for router in _feature_routers(app):
        app.include_router(router)
    load_extensions(app, extension_entries)

    @app.get("/", include_in_schema=False)
    def index(request: Request, t: str | None = None):
        if t is not None:
            if not token_matches(t, token):
                return JSONResponse({"detail": "This link has expired. Start ScriptCut again."}, status_code=401)
            resp = RedirectResponse("/", status_code=303)
            resp.set_cookie(cookie_name(port), token, httponly=True, samesite="strict", path="/")
            return resp
        return FileResponse(WEB / "index.html", headers={"cache-control": "no-store"})

    app.mount("/", StaticFiles(directory=WEB, html=False), name="web")
    app.add_middleware(SecurityMiddleware, token=token, port=port)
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
