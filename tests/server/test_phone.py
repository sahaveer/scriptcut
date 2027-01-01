"""Phone editing: off by default, own address, own code, own cookie, nothing that acts on the PC."""
import subprocess
import urllib.error
import urllib.request

import pytest
from fastapi.testclient import TestClient

from scriptcut.server import phone as phone_module
from tests.server.conftest import BASE, TOKEN

IP = "100.90.1.2"


@pytest.fixture
def phone(app, client, monkeypatch):
    """Phone editing turned on, without a real listener."""
    class Sock:
        def getsockname(self):
            return IP, 8526
    monkeypatch.setattr(phone_module, "tailscale_address", lambda: IP)
    monkeypatch.setattr(phone_module, "_listen", lambda ip: Sock())
    monkeypatch.setattr("uvicorn.Server.run", lambda self, sockets=None: None)
    status = client.post("/api/phone/start").json()
    assert status["on"] and status["address"] == f"http://{IP}:8526" and len(status["code"]) == 8
    with TestClient(app, base_url=status["address"], headers={"Origin": status["address"]}) as c:
        c.code = status["code"]
        yield c


def pair(phone, code=None):
    return phone.post("/phone-pair", data={"code": code or phone.code}, follow_redirects=False)


def test_off_by_default(app, client):
    assert client.get("/api/phone/status").json() == {"on": False, "address": None, "code": None}
    with TestClient(app, base_url=f"http://{IP}:8526") as c:
        assert c.get("/").status_code == 400


def test_code_then_edit(phone):
    assert "Type the code" in phone.get("/").text
    assert phone.get("/api/projects").status_code == 401
    assert phone.get("/js/app.js").status_code == 401
    assert pair(phone, "wrong").status_code == 401
    done = pair(phone)
    assert done.status_code == 303 and "HttpOnly" in done.headers["set-cookie"]
    assert phone.get("/api/projects").status_code == 200
    assert phone.get("/api/session").json() == {"phone": True}
    assert "app.js" in phone.get("/").text


def test_pc_only_and_origin(phone, client):
    pair(phone)
    assert phone.get("/api/phone/status").status_code == 403
    assert phone.post("/api/phone/stop").status_code == 403
    assert phone.get("/api/export/folder").status_code == 403
    assert phone.post("/api/export/folder/choose").status_code == 403
    assert phone.post("/api/setup/install", json={"components": ["voice"]}).status_code == 403
    assert phone.post(f"/api/exports/{'9' * 32}/reveal").status_code == 403
    assert phone.post("/api/undo", json={"revision": "x"}, headers={"Origin": BASE}).status_code == 403
    assert client.get("/api/session").json() == {"phone": False}


def test_launcher_token_and_other_host_do_not_work(phone, app):
    assert phone.get(f"/?t={TOKEN}", follow_redirects=False).status_code == 200  # still the code page
    assert phone.get("/api/projects", cookies={"sc_session_8600": TOKEN}).status_code == 401
    # the phone's address, but arriving on the normal listener
    with TestClient(app, base_url=BASE, headers={"Host": f"{IP}:8526"}) as c:
        assert c.get("/").status_code == 400


def test_ten_wrong_codes_turn_it_off(phone, client):
    for _ in range(phone_module.MAX_WRONG):
        assert pair(phone, "00").status_code == 401
    assert client.get("/api/phone/status").json()["on"] is False
    assert phone.get("/").status_code == 400


def test_stop_ends_the_phone_session(phone, client):
    pair(phone)
    client.post("/api/phone/stop")
    assert phone.get("/api/projects").status_code == 400
    client.post("/api/phone/start")
    assert phone.get("/api/projects").status_code == 401  # the old cookie is gone


@pytest.mark.parametrize("answer", ["", "192.168.1.5\n", "nonsense"])
def test_only_a_tailscale_address_is_used(answer, client, monkeypatch):
    monkeypatch.setattr(phone_module.shutil, "which", lambda name: "tailscale")
    monkeypatch.setattr(phone_module.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, answer, ""))
    r = client.post("/api/phone/start")
    assert r.status_code == 409 and "not connected" in r.json()["detail"]
    assert client.get("/api/phone/status").json()["on"] is False


def test_real_listener_opens_and_closes(app, monkeypatch):
    """On a loopback address, so no firewall question appears."""
    import time
    monkeypatch.setattr(phone_module, "tailscale_address", lambda: "127.0.0.2")
    address = app.state.phone.start()["address"]
    for _ in range(50):
        try:
            text = urllib.request.urlopen(address, timeout=2).read().decode()
            break
        except urllib.error.URLError:
            time.sleep(0.1)
    assert "Type the code" in text
    app.state.phone.stop()
    for _ in range(50):
        try:
            urllib.request.urlopen(address, timeout=2)
        except urllib.error.HTTPError:
            pass
        except (urllib.error.URLError, OSError):
            return
        time.sleep(0.1)
    raise AssertionError("the phone listener is still open")
