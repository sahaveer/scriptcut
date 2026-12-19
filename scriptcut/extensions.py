"""Extension hook, API version 1.

An extension is a separately installed Python package that declares an entry point in the group
`scriptcut.extensions`. The entry point name is the extension id; it resolves to `register(host)`.
At start ScriptCut prepends the extensions folder to `sys.path`, finds the entry points, and calls each
`register` with its own `Host`. A failing extension is logged, reported as a notice and skipped.

Everything an extension adds is collected in a staging object first and added to the app only when
`register` returns cleanly, so a failure leaves nothing half-registered.
"""
from __future__ import annotations

import importlib
import importlib.metadata
import logging
import re
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, FastAPI
from fastapi.staticfiles import StaticFiles

from scriptcut.server.state import Studio

API_VERSION = 1
GROUP = "scriptcut.extensions"
ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,31}$")

log = logging.getLogger("scriptcut.extensions")


class _Staging:
    """What one extension asked for; nothing here touches the app until commit."""

    def __init__(self) -> None:
        self.routers: List[APIRouter] = []
        self.statics: List[tuple] = []
        self.steps: List[Dict[str, Any]] = []
        self.export_options: List[Dict[str, Any]] = []
        self.caption_renderer: Optional[str] = None
        self.section_handlers: Dict[str, tuple] = {}


class Host:
    """The whole public API an extension sees."""

    def __init__(self, app: FastAPI, extension_id: str, staging: _Staging) -> None:
        self._staging = staging
        self.extension_id = extension_id
        self.studio: Studio = app.state.studio
        self.paths = app.state.paths
        self.jobs = getattr(app.state, "jobs", None)

    def _own_url(self, url: str) -> str:
        if not isinstance(url, str) or not url.startswith(f"/ext/{self.extension_id}/"):
            raise ValueError(f"module_url must start with /ext/{self.extension_id}/")
        return url

    def add_router(self, router: APIRouter) -> None:
        prefix = f"/api/ext/{self.extension_id}/"
        for route in router.routes:
            if not getattr(route, "path", "").startswith(prefix):
                raise ValueError(f"every route must start with {prefix}")
        self._staging.routers.append(router)

    def add_static(self, extension_id: str, folder: Path) -> None:
        if extension_id != self.extension_id:
            raise ValueError("static files can only be added for the extension's own id")
        self._staging.statics.append((extension_id, StaticFiles(directory=Path(folder), html=False)))

    def add_step(self, key: str, label: str, after: str, module_url: str) -> None:
        for value in (key, label, after):
            if not isinstance(value, str) or not value:
                raise ValueError("step key, label and after must be non-empty text")
        self._staging.steps.append({"key": key, "label": label, "after": after,
                                    "module_url": self._own_url(module_url), "extension": self.extension_id})

    def add_export_option(self, key: str, label: str, default: bool, run: Callable[..., Optional[Path]],
                          available: Optional[Callable[[Studio], bool]] = None) -> None:
        if not isinstance(key, str) or not key or not isinstance(label, str) or not label:
            raise ValueError("export option key and label must be non-empty text")
        if not callable(run) or (available is not None and not callable(available)):
            raise ValueError("export option run and available must be callable")
        self._staging.export_options.append({"key": key, "label": label, "default": bool(default),
                                             "extension": self.extension_id, "run": run, "available": available})

    def set_caption_renderer(self, module_url: str) -> None:
        self._staging.caption_renderer = self._own_url(module_url)

    def add_section_handler(self, name: str, on_load: Callable[[dict], dict],
                            on_save: Callable[[dict], dict]) -> None:
        if not isinstance(name, str) or not name or not callable(on_load) or not callable(on_save):
            raise ValueError("a section handler needs a name and two callables")
        self._staging.section_handlers[name] = (on_load, on_save)


def _prepend_once(folder: Path) -> None:
    text = str(folder)
    if text not in sys.path:
        sys.path.insert(0, text)


def _discover() -> list:
    importlib.invalidate_caches()
    return list(importlib.metadata.entry_points(group=GROUP))


def _notice(registry: dict, name: str, level: str, message: str) -> None:
    registry["notices"].append({"extension": name, "level": level, "message": message})


def _required_api(register: Callable) -> Optional[int]:
    module = sys.modules.get(getattr(register, "__module__", None) or "")
    value = getattr(module, "requires_api", getattr(register, "requires_api", None))
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("requires_api must be an integer")
    return value


def _check_conflicts(registry: dict, ext_id: str, staging: _Staging) -> None:
    if ext_id in registry["ids"]:
        raise ValueError("duplicate extension id")
    taken = {s["key"] for s in registry["steps"]}
    for step in staging.steps:
        if step["key"] in taken:
            raise ValueError(f"step key already used: {step['key']}")
        taken.add(step["key"])
    taken = {o["key"] for o in registry["export_options"]}
    for option in staging.export_options:
        if option["key"] in taken:
            raise ValueError(f"export option key already used: {option['key']}")
        taken.add(option["key"])
    for name in staging.section_handlers:
        if name in registry["section_handlers"]:
            raise ValueError(f"section name already used: {name}")
    if staging.caption_renderer and registry["caption_renderer"]:
        raise ValueError("a caption renderer is already set")


def _commit(app: FastAPI, registry: dict, ext_id: str, staging: _Staging) -> None:
    for router in staging.routers:
        app.include_router(router)
    for extension_id, files in staging.statics:
        app.mount(f"/ext/{extension_id}", files, name=f"ext_{extension_id}")
    registry["ids"].add(ext_id)
    registry["steps"].extend(staging.steps)
    registry["export_options"].extend(staging.export_options)
    if staging.caption_renderer:
        registry["caption_renderer"] = staging.caption_renderer
    forward = getattr(app.state.studio, "register_section_handler", None)
    for name, (on_load, on_save) in staging.section_handlers.items():
        registry["section_handlers"][name] = {"extension": ext_id, "on_load": on_load, "on_save": on_save}
        if forward is not None:
            forward(name, on_load, on_save)


def _load_one(app: FastAPI, registry: dict, entry: Any) -> None:
    name = entry.name
    if not isinstance(name, str) or not ID_PATTERN.match(name):
        raise ValueError(f"invalid extension id: {name!r}")
    register = entry.load()
    required = _required_api(register)
    if required is not None and required != API_VERSION:
        if required > API_VERSION:
            message = f"{name} needs a ScriptCut update"
        else:
            message = f"{name} needs an update"
        log.warning("extension %s skipped: requires API %s, this is %s", name, required, API_VERSION)
        _notice(registry, name, "warning", message)
        return
    staging = _Staging()
    register(Host(app, name, staging))
    _check_conflicts(registry, name, staging)
    _commit(app, registry, name, staging)


def load_extensions(app: FastAPI, entries: Optional[list] = None) -> List[dict]:
    """Load extensions into `app`; returns the notices. Real discovery when `entries` is None."""
    registry: Dict[str, Any] = {"steps": [], "export_options": [], "caption_renderer": None,
                                "notices": [], "section_handlers": {}, "ids": set()}
    app.state.extensions = registry
    if entries is None:
        _prepend_once(app.state.paths.extensions)
        entries = _discover()
    for entry in entries:
        name = getattr(entry, "name", "?")
        try:
            _load_one(app, registry, entry)
        except Exception:
            log.exception("extension %s could not start", name)
            _notice(registry, str(name), "error", f"{name} could not start")

    @app.get("/api/extensions", include_in_schema=False)
    def list_extensions():
        return {
            "api_version": API_VERSION,
            "steps": [dict(s) for s in registry["steps"]],
            "export_options": [{k: o[k] for k in ("key", "label", "default", "extension")}
                               for o in registry["export_options"]],
            "caption_renderer": registry["caption_renderer"],
            "notices": [dict(n) for n in registry["notices"]],
        }

    return registry["notices"]
