import json
import subprocess

import pytest

from tests.server.media_helpers import fixtures, need_model, new_project, upload, wait


@pytest.fixture(scope="module")
def media():
    return fixtures()


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "stream=codec_type,codec_name,codec_tag_string,sample_rate,channels:format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def open_video_project(client, media, name="talk.mp4"):
    need_model()
    job = new_project(client, media / name)
    return client.post(f"/api/projects/{job['result']['project_id']}/open").json()


def export(client, body, **opts):
    r = client.post("/api/export", json={"revision": body["revision"], **opts})
    assert r.status_code == 200, r.text
    job = wait(client, r.json()["job_id"])
    assert job["state"] == "done", job
    return job["result"]


def test_export_file_specs_and_versions(client, app, media):
    body = open_video_project(client, media)
    words = [w["id"] for w in body["words"]][6:9]
    body = client.post("/api/edit/cut", json={"revision": body["revision"], "word_ids": words, "cut": True}).json()
    res = export(client, body)
    assert set(res) >= {"export_id", "filename", "duration", "encoder"}
    assert res["filename"].endswith("_v1.mp4")
    out = next(app.state.paths.exports.rglob(res["filename"]))
    info = probe(out)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    a = next(s for s in info["streams"] if s["codec_type"] == "audio")
    fps = body["canvas"]["fps"]
    assert float(info["format"]["duration"]) == pytest.approx(body["summary"]["edited_duration"], abs=1.5 / fps)
    assert a["codec_name"] == "aac" and a["sample_rate"] == "48000" and a["channels"] == 2
    if v["codec_name"] == "hevc":
        assert v["codec_tag_string"] == "hvc1"
    assert out.with_suffix(".srt").is_file()  # srt on by default
    # file download and second version
    r = client.get(f"/api/exports/{res['export_id']}/file")
    assert r.status_code == 200 and len(r.content) == out.stat().st_size
    res2 = export(client, client.get("/api/project").json(), srt=False)
    assert res2["filename"].endswith("_v2.mp4")
    assert not next(app.state.paths.exports.rglob(res2["filename"])).with_suffix(".srt").exists()


def test_export_audio_only_409(client, media):
    need_model()
    job = new_project(client, media / "talk.mp3")
    body = client.post(f"/api/projects/{job['result']['project_id']}/open").json()
    r = client.post("/api/export", json={"revision": body["revision"]})
    assert r.status_code == 409
    assert r.json()["detail"] == "Attach the video first"


def test_export_vfr_length(client, app, media):
    body = open_video_project(client, media, "talk_vfr.mp4")
    res = export(client, body, enhance_voice=False, srt=False)
    out = next(app.state.paths.exports.rglob(res["filename"]))
    info = probe(out)
    assert float(info["format"]["duration"]) == pytest.approx(body["summary"]["edited_duration"],
                                                               abs=1.5 / body["canvas"]["fps"])


def test_unknown_export_404(client):
    assert client.get(f"/api/exports/{'9' * 32}/file").status_code == 404
    assert client.post(f"/api/exports/{'9' * 32}/reveal").status_code == 404
    assert client.get("/api/exports/..%2F/file").status_code == 422


def test_stale_export_409(client, media):
    body = open_video_project(client, media)
    client.post("/api/edit/cut", json={"revision": body["revision"], "word_ids": [1], "cut": True})
    assert client.post("/api/export", json={"revision": body["revision"]}).status_code == 409


def test_reveal_uses_id_only(client, app, media, monkeypatch):
    from scriptcut.server import routes_export
    opened = []
    monkeypatch.setattr(routes_export, "reveal_in_explorer", lambda p: opened.append(p))
    body = open_video_project(client, media)
    res = export(client, body, enhance_voice=False, srt=False)
    assert client.post(f"/api/exports/{res['export_id']}/reveal").status_code == 200
    assert opened and opened[0].name == res["filename"]
