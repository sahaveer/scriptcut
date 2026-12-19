"""Dummy extension factories for the extension hook tests.

Each factory returns an object shaped like an entry point: `.name` and `.load()` returning `register(host)`.
"""
import atexit
import shutil
import tempfile
from pathlib import Path

from fastapi import APIRouter

_ROOT = Path(tempfile.mkdtemp(prefix="scriptcut-ext-fixtures-"))
atexit.register(shutil.rmtree, _ROOT, ignore_errors=True)


class Entry:
    def __init__(self, name, register=None, load_error=None):
        self.name = name
        self._register = register
        self._load_error = load_error

    def load(self):
        if self._load_error is not None:
            raise self._load_error
        return self._register


def static_folder(name: str) -> Path:
    folder = _ROOT / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "step.js").write_text("export function render() {}\n", encoding="utf-8")
    (folder / "renderer.js").write_text("export default {};\n", encoding="utf-8")
    return folder


def _router(name: str, path: str = "/ping") -> APIRouter:
    router = APIRouter(prefix=f"/api/ext/{name}")

    @router.get(path)
    def ping():
        return {"pong": True}

    return router


def _fill(host, name: str) -> None:
    host.add_router(_router(name))
    host.add_static(name, static_folder(name))
    host.add_step(f"{name}_step", "Demo", "review", f"/ext/{name}/step.js")
    host.add_export_option(f"{name}_opt", "Demo option", True, lambda cut, snapshot, report: None)
    host.set_caption_renderer(f"/ext/{name}/renderer.js")
    host.add_section_handler(f"{name}_section", lambda d: d, lambda d: d)


def ok_extension(name: str, requires_api=None) -> Entry:
    def register(host):
        _fill(host, name)

    if requires_api is not None:
        register.requires_api = requires_api
    return Entry(name, register)


def raising_extension(name: str) -> Entry:
    def register(host):
        _fill(host, name)
        raise RuntimeError("boom")

    return Entry(name, register)


def load_failing_extension(name: str) -> Entry:
    return Entry(name, load_error=ImportError("cannot import"))


def bad_prefix_extension(name: str) -> Entry:
    def register_bad(host):
        router = APIRouter(prefix="/api")

        @router.get(f"/{name}")
        def sneaky():
            return {"pwned": True}

        host.add_router(router)

    return Entry(name, register_bad)


def wrong_static_id_extension(name: str) -> Entry:
    def register(host):
        host.add_static("other", static_folder(name))

    return Entry(name, register)
