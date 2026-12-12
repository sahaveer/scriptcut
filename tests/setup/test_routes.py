"""Setup routes: status and an install job, against the local fake download server."""
import time

import pytest
from fastapi.testclient import TestClient

from scriptcut.server.app import create_app
from scriptcut.setup import tools
from tests.setup.test_tools import manifest, no_real_checks, paths, server  # noqa: F401 (fixtures)

TOKEN, PORT = "s" * 43, 8601
BASE = f"http://127.0.0.1:{PORT}"


@pytest.fixture
def client(paths, server, monkeypatch):  # noqa: F811
    m = manifest(server)
    monkeypatch.setattr(tools, "load_manifest", lambda: m)
    with TestClient(create_app(paths, TOKEN, port=PORT), base_url=BASE, headers={"Origin": BASE}) as c:
        c.get(f"/?t={TOKEN}", follow_redirects=False)
        yield c


def wait(client, job_id, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["state"] in ("done", "error"):
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_status_then_install_both(client, paths):  # noqa: F811
    st = client.get("/api/setup/status").json()
    assert st["ready"] is False and st["ffmpeg"]["ok"] is False and st["model"]["ok"] is False
    r = client.post("/api/setup/install", json={"components": ["model", "ffmpeg"]})
    assert r.status_code == 200
    job = wait(client, r.json()["job_id"])
    assert job["state"] == "done", job
    assert "Downloading FFmpeg" in job["steps_seen"] and "Downloading the speech model" in job["steps_seen"]
    assert job["result"]["ready"] is True
    assert client.get("/api/setup/status").json()["ready"] is True


def test_install_rejects_bad_components(client):
    for body in ({"components": []}, {"components": ["ffmpeg", "ffmpeg"]}, {"components": ["../x"]}, {}):
        assert client.post("/api/setup/install", json=body).status_code == 422


def test_install_error_is_plain(client, server, monkeypatch):  # noqa: F811
    bad = manifest(server, bad_hash=True)
    monkeypatch.setattr(tools, "load_manifest", lambda: bad)
    job = wait(client, client.post("/api/setup/install", json={"components": ["ffmpeg"]}).json()["job_id"])
    assert job["state"] == "error" and job["error"] == "Download was damaged, please retry."


def test_setup_needs_login(paths):  # noqa: F811
    with TestClient(create_app(paths, TOKEN, port=PORT), base_url=BASE) as anon:
        assert anon.get("/api/setup/status").status_code in (401, 403)
        assert anon.post("/api/setup/install", json={"components": ["ffmpeg"]},
                         headers={"Origin": BASE}).status_code in (401, 403)
