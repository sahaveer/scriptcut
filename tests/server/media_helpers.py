import os
import shutil
import time
from pathlib import Path

import pytest

from tests.fixtures.make_fixtures import build

CHUNK = 8 * 1024 * 1024


def fixtures() -> Path:
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not available (set SCRIPTCUT_TEST_FFMPEG_DIR)")
    return build()


def need_model():
    if not os.environ.get("SCRIPTCUT_MODEL"):
        pytest.skip("Whisper model not available (set SCRIPTCUT_MODEL)")


def upload(client, path: Path, filename: str | None = None, parts: int | None = None) -> str:
    data = path.read_bytes()
    r = client.post("/api/uploads", json={"filename": filename or path.name, "size": len(data)})
    assert r.status_code == 200, r.text
    uid = r.json()["upload_id"]
    size = -(-len(data) // parts) if parts else CHUNK
    for i, start in enumerate(range(0, len(data), size)):
        r = client.put(f"/api/uploads/{uid}/{i}", content=data[start:start + size])
        assert r.status_code == 200, r.text
    return uid


def wait(client, job_id: str, timeout: float = 600) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["state"] in ("done", "error"):
            return job
        time.sleep(0.2)
    raise AssertionError("job timed out")


def new_project(client, path: Path, filename=None, aspect=None, parts=None) -> dict:
    uid = upload(client, path, filename, parts)
    body = {"aspect": aspect} if aspect else {}
    r = client.post(f"/api/uploads/{uid}/finish", json=body)
    assert r.status_code == 200, r.text
    job = wait(client, r.json()["job_id"])
    assert job["state"] == "done", job
    return job
