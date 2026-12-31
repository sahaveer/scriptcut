import pytest

from scriptcut.server.app import create_app
from tests.server.conftest import PORT, TOKEN
from tests.server.ext_fixtures import Entry, _router, load_failing_extension, ok_extension, static_folder


def gated(name, is_open, url=None):
    def register(host):
        host.add_router(_router(name, "/gate/ping"))
        host.add_router(_router(name, "/other"))
        host.add_static(name, static_folder(name))
        host.set_gate(url or f"/ext/{name}/step.js", is_open)

    return Entry(name, register)


def test_closed_gate_blocks_the_editor_until_it_opens(make_app_with):
    state = {"open": False}
    c = make_app_with([gated("demo", lambda: state["open"])])
    assert c.get("/api/extensions").json()["gate"] == {
        "extension": "demo", "module_url": "/ext/demo/step.js", "open": False}
    assert c.get("/api/health").status_code == 200
    assert c.get("/api/ext/demo/gate/ping").json() == {"pong": True}
    for method, path in (("GET", "/api/setup/status"), ("GET", "/api/projects"), ("POST", "/api/uploads"),
                         ("GET", "/api/ext/demo/other"), ("GET", "/api/ext/demo/gate/../other"),
                         ("GET", "/api/ext/other/gate/ping")):
        reply = c.request(method, path)
        assert reply.status_code == 403, path
        assert reply.json() == {"detail": "Sign in to use ScriptCut."}
    assert c.get("/").status_code == 200 and c.get("/ext/demo/step.js").status_code == 200
    state["open"] = True
    assert c.get("/api/setup/status").status_code == 200
    assert c.get("/api/extensions").json()["gate"]["open"] is True


def test_gate_that_fails_counts_as_closed(make_app_with):
    def broken():
        raise OSError

    c = make_app_with([gated("demo", broken)])
    assert c.get("/api/extensions").json()["gate"]["open"] is False
    assert c.get("/api/setup/status").status_code == 403


def test_one_gate_with_own_module(make_app_with):
    c = make_app_with([gated("first", lambda: True), gated("second", lambda: False),
                       gated("third", lambda: False, "/ext/first/step.js")])
    reply = c.get("/api/extensions").json()
    assert reply["gate"]["extension"] == "first"
    assert [n["extension"] for n in reply["notices"]] == ["second", "third"]
    assert c.get("/api/setup/status").status_code == 200


def test_required_extension_must_load(paths, monkeypatch):
    monkeypatch.setenv("SCRIPTCUT_REQUIRED_EXTENSION", "demo")
    for entries in ([], [load_failing_extension("demo")]):
        with pytest.raises(SystemExit, match="could not load"):
            create_app(paths, TOKEN, port=PORT, extension_entries=entries)
    create_app(paths, TOKEN, port=PORT, extension_entries=[ok_extension("demo")])


def test_failed_start_releases_the_work_folder(paths, monkeypatch):
    """The packaged launcher starts again with its own sign-in when an installed extension cannot load."""
    from scriptcut import __main__, config
    from scriptcut.extensions import RequiredExtensionMissing

    monkeypatch.setattr(config, "paths", lambda: paths)
    monkeypatch.setenv("SCRIPTCUT_REQUIRED_EXTENSION", "not-installed")
    for _ in range(2):
        with pytest.raises(RequiredExtensionMissing):
            __main__.main(["--no-browser", "--port", "8746"])
        assert not (paths.runtime / "instance.url").exists()
