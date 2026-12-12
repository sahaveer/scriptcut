import json
import time

import pytest

from tests.server.media_helpers import fixtures, need_model, new_project, upload, wait


@pytest.fixture(scope="module")
def media():
    return fixtures()


def _open(client, job):
    pid = job["result"]["project_id"]
    return client.post(f"/api/projects/{pid}/open").json()


def test_upload_three_chunks_creates_project(client, media):
    need_model()
    job = new_project(client, media / "talk.mp4", parts=3)
    steps = job.get("steps_seen") or []
    assert "Listening to your audio" in steps and "Done" in steps
    body = _open(client, job)
    assert len(body["words"]) >= 20
    assert body["pauses"], "pauses expected"
    assert body["media"]["kind"] == "video"
    assert body["canvas"]["height"] > body["canvas"]["width"]  # auto-detected 9:16
    # first cut: long pauses cut at 0.75 s, retakes only suggested
    assert any(p["is_deleted"] for p in body["pauses"] if p["end"] - p["start"] >= 0.75)
    assert not any(w["is_deleted"] for w in body["words"])
    assert body["suggestions"], "repeated take should be suggested"
    sugg = body["suggestions"][0]
    assert set(sugg) >= {"id", "word_ids", "text", "start", "end"}


@pytest.mark.parametrize("name", ["../../x.bat", "..\\..\\x.mp4", "a/b.mp4", "x.bat", "noext", ""])
def test_bad_filenames_422(client, name):
    r = client.post("/api/uploads", json={"filename": name, "size": 10})
    assert r.status_code == 422


def test_size_limits(client):
    assert client.post("/api/uploads", json={"filename": "a.mp4", "size": 0}).status_code == 422
    assert client.post("/api/uploads", json={"filename": "a.mp4", "size": 21 * 1024 ** 3}).status_code == 422


def test_chunk_too_big_and_wrong_index(client):
    uid = client.post("/api/uploads", json={"filename": "a.mp3", "size": 20}).json()["upload_id"]
    assert client.put(f"/api/uploads/{uid}/1", content=b"x" * 10).status_code == 409
    assert client.put(f"/api/uploads/{uid}/0", content=b"x" * 30).status_code == 413
    assert client.put(f"/api/uploads/{'0' * 32}/0", content=b"x").status_code == 404
    assert client.put(f"/api/uploads/zz/0", content=b"x").status_code == 422


def test_finish_incomplete_upload_409(client):
    uid = client.post("/api/uploads", json={"filename": "a.mp3", "size": 20}).json()["upload_id"]
    client.put(f"/api/uploads/{uid}/0", content=b"x" * 10)
    assert client.post(f"/api/uploads/{uid}/finish", json={}).status_code == 409


def test_unicode_name_sanitised(client, media, app):
    need_model()
    job = new_project(client, media / "talk.mp3", filename="Café vlog été 2026 final.mp3", aspect="16:9")
    body = _open(client, job)
    assert body["name"] == "Café vlog été 2026 final"
    assert body["canvas"]["width"] > body["canvas"]["height"]
    files = [p.name for p in app.state.paths.media.rglob("*") if p.is_file()]
    assert any(f.endswith(".mp3") for f in files)
    for f in files:
        assert f.isascii() and " " not in f


def test_video_without_audio_errors(client, media):
    uid = upload(client, media / "silent.mp4")
    job = wait(client, client.post(f"/api/uploads/{uid}/finish", json={}).json()["job_id"])
    assert job["state"] == "error"
    assert job["error"] == "This video has no sound track"
    assert client.get("/api/projects").json() == []


def test_audio_first_then_attach_keeps_edits(client, media):
    need_model()
    job = new_project(client, media / "talk.mp3", aspect="9:16")
    body = _open(client, job)
    assert body["media"]["kind"] == "audio" and body["media"]["can_attach"] is True
    pid = body["project_id"]
    target = [w["id"] for w in body["words"] if w["word"].lower().strip(",.") in ("first", "cut")][:2]
    assert len(target) == 2
    body = client.post("/api/edit/cut", json={"revision": body["revision"], "word_ids": target, "cut": True}).json()
    before_words = [(w["id"], w["word"], w["is_deleted"]) for w in body["words"]]
    before_dur = body["summary"]["edited_duration"]
    uid = upload(client, media / "talk.mp4", filename="Camera clip 01.mp4")
    r = client.post(f"/api/projects/{pid}/attach/{uid}")
    assert r.status_code == 200
    job = wait(client, r.json()["job_id"])
    assert job["state"] == "done", job
    after = client.get("/api/project").json()
    assert after["media"]["kind"] == "video" and after["media"]["can_attach"] is False
    assert [(w["id"], w["word"], w["is_deleted"]) for w in after["words"]] == before_words
    assert after["summary"]["edited_duration"] == pytest.approx(before_dur, abs=0.05)


def test_attach_unrelated_video_errors(client, media):
    need_model()
    job = new_project(client, media / "talk.mp3")
    pid = job["result"]["project_id"]
    client.post(f"/api/projects/{pid}/open")
    uid = upload(client, media / "other.mp4")
    job = wait(client, client.post(f"/api/projects/{pid}/attach/{uid}").json()["job_id"])
    assert job["state"] == "error"
    assert job["error"] == "The audio doesn't match this project"
    assert client.get("/api/project").json()["media"]["kind"] == "audio"


def test_attach_requires_active_project(client, media):
    uid = upload(client, media / "silent.mp4")
    assert client.post(f"/api/projects/{'0' * 32}/attach/{uid}").status_code == 404
    assert client.post(f"/api/projects/xx/attach/{uid}").status_code == 422


def test_interrupted_job_cleaned_on_start(paths):
    from fastapi.testclient import TestClient
    from scriptcut.server.app import create_app
    from tests.server.conftest import BASE, PORT, TOKEN
    # leftovers of a killed run: chunks, an orphan media folder, a .drift without its .json
    chunk_dir = paths.temp / "uploads" / ("a" * 32)
    chunk_dir.mkdir(parents=True)
    (chunk_dir / "data.part").write_bytes(b"x" * 100)
    orphan = paths.media / ("b" * 32)
    orphan.mkdir()
    (orphan / "clip.mp4").write_bytes(b"")
    (paths.projects / ("c" * 32 + ".drift")).write_text("{}")
    app = create_app(paths, TOKEN, port=PORT)
    with TestClient(app, base_url=BASE) as c:
        c.get(f"/?t={TOKEN}", follow_redirects=False)
        assert c.get("/api/projects").json() == []
    assert not chunk_dir.exists()
    assert not orphan.exists()


def test_media_unknown_id_404(client):
    assert client.get(f"/api/media/{'d' * 32}").status_code == 404
    assert client.get("/api/media/..%2F..").status_code == 422


def test_media_streams_with_range(client, media):
    need_model()
    job = new_project(client, media / "talk.mp3")
    body = _open(client, job)
    url = body["media"]["url"]
    r = client.get(url, headers={"Range": "bytes=0-99"})
    assert r.status_code == 206
    assert len(r.content) == 100
    # media of a project that is not open is refused
    client.post(f"/api/projects/{body['project_id']}/open")
    other = new_project(client, media / "talk.mp3")
    _open(client, other)
    assert client.get(url).status_code == 404


def test_jobs_unknown(client):
    assert client.get(f"/api/jobs/{'e' * 32}").status_code == 404
    assert client.get("/api/jobs/x").status_code == 422
