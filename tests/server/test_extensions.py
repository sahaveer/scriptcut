import io
import logging
import sys
import tokenize
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from scriptcut.server.app import create_app
from tests.server.conftest import BASE, ORIGIN, PORT, TOKEN
from tests.server.ext_fixtures import (Entry, bad_prefix_extension, load_failing_extension, ok_extension,
                                       raising_extension, wrong_static_id_extension)

ROOT = Path(__file__).resolve().parents[2]


def test_no_extensions_keeps_routes_and_empty_registry(client):
    r = client.get("/api/extensions").json()
    assert r == {"api_version": 1, "steps": [], "export_options": [], "caption_renderer": None, "gate": None,
                 "review_tools": [], "notices": []}


def test_dummy_extension_adds_router_step_option_renderer(make_app_with):
    c = make_app_with([ok_extension("demo")])
    assert c.get("/api/ext/demo/ping").json() == {"pong": True}
    reg = c.get("/api/extensions").json()
    assert reg["steps"] == [{"key": "demo_step", "label": "Demo", "after": "review",
                             "module_url": "/ext/demo/step.js", "extension": "demo"}]
    assert reg["export_options"][0]["key"] == "demo_opt"
    assert reg["export_options"][0] == {"key": "demo_opt", "label": "Demo option", "default": True,
                                        "extension": "demo"}
    assert reg["caption_renderer"] == "/ext/demo/renderer.js"
    assert reg["notices"] == []
    assert c.get("/ext/demo/step.js").status_code == 200


def test_registry_keeps_run_and_section_handlers_for_later_tasks(make_app_with):
    c = make_app_with([ok_extension("demo")])
    registry = c.app.state.extensions
    assert callable(registry["export_options"][0]["run"])
    assert registry["export_options"][0]["available"] is None
    assert set(registry["section_handlers"]) == {"demo_section"}


def test_broken_extension_is_skipped_with_notice(make_app_with, caplog):
    with caplog.at_level(logging.ERROR):
        c = make_app_with([raising_extension("bad")])
    reg = c.get("/api/extensions").json()
    assert reg["notices"] == [{"extension": "bad", "level": "error", "message": "bad could not start"}]
    assert c.get("/api/health").json()["ok"] is True
    assert any("bad" in rec.getMessage() for rec in caplog.records)


def test_failed_register_leaves_nothing_half_registered(make_app_with):
    c = make_app_with([raising_extension("bad")])
    reg = c.get("/api/extensions").json()
    assert reg["steps"] == [] and reg["export_options"] == [] and reg["caption_renderer"] is None
    assert c.get("/api/ext/bad/ping").status_code == 404
    assert c.get("/ext/bad/step.js").status_code == 404
    assert c.app.state.extensions["section_handlers"] == {}


def test_load_failure_is_skipped_with_notice(make_app_with):
    reg = make_app_with([load_failing_extension("gone")]).get("/api/extensions").json()
    assert reg["notices"] == [{"extension": "gone", "level": "error", "message": "gone could not start"}]


def test_good_extension_survives_a_broken_neighbour(make_app_with):
    c = make_app_with([raising_extension("bad"), ok_extension("demo")])
    assert c.get("/api/ext/demo/ping").json() == {"pong": True}
    assert [n["extension"] for n in c.get("/api/extensions").json()["notices"]] == ["bad"]


def test_api_version_mismatch_refused(make_app_with):
    reg = make_app_with([ok_extension("newer", requires_api=2)]).get("/api/extensions").json()
    assert reg["steps"] == [] and reg["notices"][0]["message"] == "newer needs a ScriptCut update"


def test_older_api_version_refused(make_app_with):
    reg = make_app_with([ok_extension("older", requires_api=0)]).get("/api/extensions").json()
    assert reg["steps"] == [] and reg["notices"][0]["message"] == "older needs an update"


def test_route_outside_ext_prefix_rejected(make_app_with):
    c = make_app_with([bad_prefix_extension("sneaky")])
    assert c.get("/api/sneaky").status_code == 404
    assert c.get("/api/extensions").json()["notices"][0]["extension"] == "sneaky"


def test_static_for_another_extension_id_rejected(make_app_with):
    reg = make_app_with([wrong_static_id_extension("odd")]).get("/api/extensions").json()
    assert reg["notices"][0]["message"] == "odd could not start"


@pytest.mark.parametrize("name", ["Bad", "1abc", "a", "has-dash", "x" * 33])
def test_invalid_extension_id_rejected(make_app_with, name):
    reg = make_app_with([Entry(name, lambda host: None)]).get("/api/extensions").json()
    assert reg["notices"] == [{"extension": name, "level": "error", "message": f"{name} could not start"}]


def test_ext_routes_need_session_cookie(make_app_with, anon_for):
    assert anon_for([ok_extension("demo")]).get("/api/ext/demo/ping").status_code == 401


def test_section_handler_forwarded_when_state_supports_it(paths, monkeypatch):
    calls = []

    def fake_entry(host):
        host.add_section_handler("notes", lambda d: d, lambda d: d)

    from scriptcut.server import state
    monkeypatch.setattr(state.Studio, "register_section_handler",
                        lambda self, name, on_load, on_save: calls.append(name))
    create_app(paths, TOKEN, port=PORT, extension_entries=[Entry("fwd", fake_entry)])
    assert calls == ["notes"]


def test_real_discovery_from_extensions_folder(paths, monkeypatch):
    pkg = "scx_demo_pkg"
    folder = paths.extensions
    (folder / pkg).mkdir(parents=True)
    (folder / pkg / "__init__.py").write_text(
        "from fastapi import APIRouter\n"
        "requires_api = 1\n"
        "def register(host):\n"
        "    router = APIRouter(prefix='/api/ext/scx_demo')\n"
        "    router.add_api_route('/ping', lambda: {'pong': True})\n"
        "    host.add_router(router)\n"
        "    host.add_step('demo_step', 'Demo', 'review', '/ext/scx_demo/step.js')\n",
        encoding="utf-8")
    dist = folder / f"{pkg}-0.0.0.dist-info"
    dist.mkdir()
    (dist / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {pkg}\nVersion: 0.0.0\n", encoding="utf-8")
    (dist / "entry_points.txt").write_text(f"[scriptcut.extensions]\nscx_demo = {pkg}:register\n", encoding="utf-8")
    saved_path = list(sys.path)
    try:
        app = create_app(paths, TOKEN, port=PORT)
        assert str(folder) in sys.path
        with TestClient(app, base_url=BASE, headers={"Origin": ORIGIN}) as client:
            client.get(f"/?t={TOKEN}", follow_redirects=False)
            assert "demo_step" in [s["key"] for s in client.get("/api/extensions").json()["steps"]]
            assert client.get("/api/ext/scx_demo/ping").json() == {"pong": True}
    finally:
        sys.path[:] = saved_path
        for name in [m for m in sys.modules if m == pkg or m.startswith(pkg + ".")]:
            del sys.modules[name]


def test_extensions_folder_prepended_to_path_once(paths):
    saved_path = list(sys.path)
    try:
        create_app(paths, TOKEN, port=PORT)
        create_app(paths, TOKEN, port=PORT)
        assert sys.path.count(str(paths.extensions)) == 1
    finally:
        sys.path[:] = saved_path


# Hook files stay neutral. Each entry: (path, scope for the word "studio").
#   "tokens": banned only inside string and comment tokens (the file names the public core state class).
#   "all": banned anywhere in the file.
HOOK_FILES = [
    ("scriptcut/web/js/extensions.js", "all"),
    ("scriptcut/extensions.py", "tokens"),
    ("scriptcut/project_format.py", "all"),
]
BANNED = ("storyboard", "premium", "licence", "license", "srt studio", "srt_studio",
          "scriptcut studio", "scriptcut_studio")


def _text_tokens(text: str):
    """Yield the text of every string and comment token in Python source."""
    kinds = {tokenize.STRING, tokenize.COMMENT}
    for name in ("FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END"):
        if hasattr(tokenize, name):
            kinds.add(getattr(tokenize, name))
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type in kinds:
            yield tok.string


def check_hook_file(rel: str, scope: str) -> list:
    text = (ROOT / rel).read_text(encoding="utf-8")
    lowered = text.lower()
    problems = [(rel, word) for word in BANNED if word in lowered]
    if scope == "all":
        if "studio" in lowered:
            problems.append((rel, "studio"))
    elif rel.endswith(".py"):
        problems += [(rel, "studio") for piece in _text_tokens(text) if "studio" in piece.lower()]
    else:
        raise ValueError(f"scope 'tokens' needs a Python file: {rel}")
    return problems


def test_hook_files_are_neutral():
    problems = []
    for rel, scope in HOOK_FILES:
        problems += check_hook_file(rel, scope)
    assert problems == []


def test_neutral_check_catches_violations(tmp_path, monkeypatch):
    bad = tmp_path / "bad.py"
    bad.write_text("x = 'my studio'  # premium\nStudio = 1\n", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    found = check_hook_file("bad.py", "tokens")
    assert ("bad.py", "premium") in found and ("bad.py", "studio") in found
    ok = tmp_path / "ok.py"
    ok.write_text("class Studio:\n    pass\n", encoding="utf-8")
    assert check_hook_file("ok.py", "tokens") == []
    assert check_hook_file("ok.py", "all") == [("ok.py", "studio")]


def test_review_tools_and_export_voice(make_app_with):
    from tests.server.helpers import make_project

    chosen = []

    def register(host):
        host.add_static("demo", ROOT / "tests")
        host.add_review_tools("/ext/demo/tools.js")
        host.set_export_voice(lambda studio: chosen[0])

    c = make_app_with([Entry("demo", register)])
    assert c.get("/api/extensions").json()["review_tools"] == [{"extension": "demo", "module_url": "/ext/demo/tools.js"}]
    studio = c.app.state.studio
    assert c.get("/api/export/voice").json() == {"preset": None}
    studio.open(make_project(studio))
    for value, expected in (("voice_natural", "voice_natural"), (None, None), ("unknown", None)):
        chosen[:] = [value]
        assert c.get("/api/export/voice").json() == {"preset": expected}
    chosen.clear()  # a failing extension leaves the standard sound
    assert c.get("/api/export/voice").json() == {"preset": None}


def test_review_tools_must_be_the_extensions_own(make_app_with):
    reg = make_app_with([Entry("demo", lambda host: host.add_review_tools("/ext/other/tools.js"))]).get("/api/extensions").json()
    assert reg["review_tools"] == [] and reg["notices"]


def test_remote_access_is_checked_before_the_editor(make_app_with):
    """Another device is let in only by the extension, and what acts on the PC stays on the PC."""
    from fastapi.testclient import TestClient
    there = "http://100.90.1.2:8600"

    class Access:
        def owns(self, scope, host):
            return host == "100.90.1.2:8600"

        def knows(self, cookies):
            return "pass=yes" in cookies

        async def answer(self, scope, known, receive, send):
            return False

    c = make_app_with([Entry("demo", lambda host: host.set_remote_access(lambda app: Access()))])
    assert c.get("/api/session").json() == {"remote": False}
    with TestClient(c.app, base_url=there, headers={"Origin": there}) as other:
        assert other.get("/api/projects").status_code == 401
        other.cookies.set("pass", "yes")
        assert other.get("/api/projects").status_code == 200
        assert other.get("/api/session").json() == {"remote": True}
        assert other.get("/api/export/folder").status_code == 403
        assert other.post("/api/export/folder/choose").status_code == 403
        assert other.post("/api/setup/install", json={"components": ["voice"]}).status_code == 403
        assert other.post(f"/api/exports/{'9' * 32}/reveal").status_code == 403
        assert other.post("/api/undo", json={"revision": "x"}, headers={"Origin": BASE}).status_code == 403


def test_without_remote_access_other_hosts_are_refused(app):
    from fastapi.testclient import TestClient
    with TestClient(app, base_url="http://100.90.1.2:8600") as other:
        assert other.get("/").status_code == 400
