"""Setup routes: status and an install job, against the local fake download server."""
import threading
import time

import pytest
from fastapi.testclient import TestClient

from scriptcut import config
from scriptcut.server import routes_media
from scriptcut.server.app import create_app
from scriptcut.setup import tools
from tests.setup.test_tools import manifest, no_real_checks, paths, server  # noqa: F401 (fixtures)

TOKEN, PORT = "s" * 43, 8601
BASE = f"http://127.0.0.1:{PORT}"


@pytest.fixture
def client(paths, server, monkeypatch):  # noqa: F811
    m = manifest(server)
    monkeypatch.setattr(tools, "load_manifest", lambda: m)
    monkeypatch.setattr(config, "load_setup_manifest", lambda: m)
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
    assert "Downloading FFmpeg" in job["steps_seen"] and "Downloading Large v3 Turbo" in job["steps_seen"]
    assert job["result"]["ready"] is True
    assert client.get("/api/setup/status").json()["ready"] is True


def test_install_rejects_bad_components(client):
    for body in ({"components": []}, {"components": ["ffmpeg", "ffmpeg"]}, {"components": ["../x"]}, {},
                 {"components": ["model"], "models": ["../x"]},
                 {"components": ["model"], "models": ["small"] * 5}):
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


def install_models(client, *models):
    resp = client.post("/api/setup/install", json={"components": ["model"], "models": models})
    assert resp.status_code == 200, resp.text
    job = wait(client, resp.json()["job_id"])
    assert job["state"] == "done", job
    return job["result"]


@pytest.mark.parametrize("gpu, fits", [
    ({"available": False, "name": None, "vram_gb": None}, [None, None, None, None]),
    ({"available": True, "name": "Example GPU", "vram_gb": 2.5}, [True, True, True, False]),
    ({"available": True, "name": None, "vram_gb": None}, [None, None, None, None]),
])
def test_status_catalog(client, monkeypatch, gpu, fits):
    monkeypatch.setattr(tools, "gpu_info", lambda: gpu)
    status = install_models(client, "medium", "small")
    assert status == client.get("/api/setup/status").json()
    assert set(status) == {"ffmpeg", "voice", "model", "models", "active_model", "wanted_model", "device", "gpu", "disk_free_gb", "ready"}
    assert status["gpu"] == gpu and status["active_model"] == "medium" and status["device"] == "cpu"
    assert status["model"] == {"ok": True, "size": status["models"][2]["size"]}
    assert [m["fits_gpu"] for m in status["models"]] == fits
    assert [m["id"] for m in status["models"] if m["installed"]] == ["small", "medium"]
    assert [m["id"] for m in status["models"] if m["active"]] == ["medium"]


def test_active_and_remove(client, paths, monkeypatch):  # noqa: F811
    monkeypatch.delenv("SCRIPTCUT_DEVICE", raising=False)
    install_models(client, "large-v3-turbo")
    for model in ("small", "../settings.json"):
        assert client.post("/api/setup/active", json={"model": model, "device": "cpu"}).status_code == 422
        assert client.post("/api/setup/remove", json={"model": model}).status_code == 422
    assert client.post("/api/setup/remove", json={"model": "large-v3-turbo"}).status_code == 422
    install_models(client, "small")
    assert client.post("/api/setup/remove", json={"model": "large-v3-turbo"}).status_code == 422
    assert client.post("/api/setup/active", json={"model": "small", "device": "cuda"}).status_code == 422
    assert client.post("/api/setup/active", json={"model": "small", "device": "gpu"}).status_code == 422

    before = routes_media.transcriber(paths.models)
    assert before.device == "cpu" and before.model_source() == str(paths.models / config.MODEL_NAME)
    monkeypatch.setattr(tools, "gpu_info", lambda: {"available": True, "name": "Test", "vram_gb": 4.0})
    resp = client.post("/api/setup/active", json={"model": "small", "device": "gpu"})
    assert resp.status_code == 200 and resp.json()["active_model"] == "small" and resp.json()["device"] == "gpu"
    after = routes_media.transcriber(paths.models)
    assert after is not before and after.device == "cuda"
    assert after.model_source() == str(paths.models / "faster-whisper-small")
    resp = client.post("/api/setup/remove", json={"model": "large-v3-turbo"})
    assert resp.status_code == 200 and resp.json()["active_model"] == "small"
    assert not (paths.models / config.MODEL_NAME).exists()


@pytest.mark.parametrize("kind", ["setup", "transcribe"])
def test_model_changes_refused_during_job(client, kind):
    release = threading.Event()
    job = client.app.state.jobs.start(kind, lambda report: release.wait(10))
    try:
        for endpoint, body in (
            ("install", {"components": ["model"]}),
            ("active", {"model": "small", "device": "cpu"}),
            ("remove", {"model": "small"}),
        ):
            assert client.post(f"/api/setup/{endpoint}", json=body).status_code == 409
    finally:
        release.set()
        wait(client, job)
