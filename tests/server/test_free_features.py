"""Frame shape, several clips, lossless master, Clean voice, free space and the running export. Real FFmpeg
renders of small synthetic videos; the speech model is replaced by fixed words."""
import json
import shutil
import subprocess

import pytest

from scriptcut import config
from scriptcut.server import export_space, routes_media
from tests.server.media_helpers import upload, wait

WORDS = ["First", "we", "talk", "about", "editing."]


def ff(*args):
    subprocess.run(["ffmpeg", "-y", "-v", "error", *map(str, args)], check=True)


def make_clip(path, size, tone, fps="30", length=4, colour="0x808080"):
    """Left third red, right third blue; a tone from 0.4 s to 3.6 s."""
    w, h = map(int, size.split("x"))
    ff("-f", "lavfi", "-i", f"color={colour}:s={size}:r={fps}:d={length}",
       "-f", "lavfi", "-i", f"sine=f={tone}:r=48000:d={length}",
       "-vf", f"drawbox=0:0:{w // 3}:{h}:red:fill,drawbox={w - w // 3}:0:{w // 3}:{h}:blue:fill",
       "-af", "volume='between(t,0.4,3.6)':eval=frame", "-c:v", "h264_mf" if not has("libx264") else "libx264",
       "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", path)
    return path


def has(encoder):
    return encoder in subprocess.run(["ffmpeg", "-v", "error", "-encoders"], capture_output=True, text=True).stdout


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not available (set SCRIPTCUT_TEST_FFMPEG_DIR)")
    d = tmp_path_factory.mktemp("clips")
    make_clip(d / "wide.mp4", "640x360", 440)
    make_clip(d / "wide2.mp4", "640x360", 880)
    make_clip(d / "tall.mp4", "360x640", 880, fps="30000/1001")
    return d


@pytest.fixture(autouse=True)
def words(monkeypatch):
    class Heard:
        def transcribe(self, path, progress=None):
            return {"words": [{"id": i + 1, "word": w, "start": 0.5 + i * 0.6, "end": 1.0 + i * 0.6,
                               "confidence": 1.0, "is_deleted": False} for i, w in enumerate(WORDS)], "silences": []}
    monkeypatch.setattr(routes_media, "transcriber", lambda models=None: Heard())


def start(client, path):
    r = client.post(f"/api/uploads/{upload(client, path)}/finish", json={})
    job = wait(client, r.json()["job_id"])
    assert job["state"] == "done", job
    return client.post(f"/api/projects/{job['result']['project_id']}/open").json()


def add(client, body, path):
    r = client.post(f"/api/projects/{body['project_id']}/clips/{upload(client, path)}")
    assert r.status_code == 200, r.text
    job = wait(client, r.json()["job_id"])
    assert job["state"] == "done", job
    return client.get("/api/project").json()


def export(client, app, **options):
    body = client.get("/api/project").json()
    r = client.post("/api/export", json={"revision": body["revision"], "enhance_voice": False, "srt": False, **options})
    assert r.status_code == 200, r.text
    job = wait(client, r.json()["job_id"])
    assert job["state"] == "done", job
    return job["result"], next(app.state.paths.exports.rglob(job["result"]["filename"]))


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_streams", "-show_format", "-of", "json",
                          str(path)], capture_output=True, text=True, check=True).stdout
    data = json.loads(out)
    video = next(s for s in data["streams"] if s["codec_type"] == "video")
    audio = next(s for s in data["streams"] if s["codec_type"] == "audio")
    return video, audio, float(data["format"]["duration"])


def pixel(path, x, y, at=1.0):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(at), "-i", str(path), "-frames:v", "1", "-vf",
                          f"crop=2:2:{x}:{y},format=rgb24", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    return raw[0], raw[1], raw[2]


def level(path, tone, at, length=0.5):
    """Loudness of one tone in a stretch of the file, in dB."""
    out = subprocess.run(["ffmpeg", "-v", "info", "-ss", str(at), "-t", str(length), "-i", str(path), "-vn", "-af",
                          f"bandpass=f={tone}:w=40,bandpass=f={tone}:w=40,volumedetect", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    return float(out.split("mean_volume:")[1].split("dB")[0])


# ---------- frame shape ----------
def test_shape_crops_the_export_where_the_preview_shows_it(client, app, media):
    body = start(client, media / "wide.mp4")
    assert body["frame"] == {"shape": "original", "position": 0.5, "movable": False,
                             "clips": [{"start": 0.0, "crop": [0, 0, 1, 1]}]}
    canvas = body["canvas"]
    body = client.post("/api/edit/shape", json={"revision": body["revision"], "shape": "9:16", "position": 0}).json()
    assert body["canvas"]["width"] == 202 and body["canvas"]["height"] == 360 and body["frame"]["movable"]
    assert body["frame"]["clips"][0]["crop"][0] == 0
    _, out = export(client, app)
    video, _, length = probe(out)
    assert (video["width"], video["height"]) == (202, 360)
    red = pixel(out, 100, 100)
    assert red[0] > 180 and red[2] < 80, red                      # position 0 shows the left third
    assert length == pytest.approx(body["summary"]["edited_duration"], abs=0.06)
    body = client.post("/api/undo", json={"revision": client.get("/api/project").json()["revision"]}).json()
    assert body["canvas"] == canvas and body["frame"]["shape"] == "original"
    assert client.post("/api/edit/shape", json={"revision": body["revision"], "shape": "4:3"}).status_code == 422


def test_original_shape_after_a_change_exports_the_whole_picture(client, app, media):
    body = start(client, media / "wide.mp4")
    for shape in ("1:1", "original"):
        body = client.post("/api/edit/shape", json={"revision": body["revision"], "shape": shape}).json()
    _, out = export(client, app)
    assert (probe(out)[0]["width"], probe(out)[0]["height"]) == (640, 360)


def test_turned_phone_video_is_upright(client, media, tmp_path):
    turned = tmp_path / "turned.mp4"
    ff("-display_rotation", "90", "-i", media / "wide.mp4", "-c", "copy", turned)
    body = start(client, turned)
    assert body["canvas"]["height"] > body["canvas"]["width"]


# ---------- several clips ----------
@pytest.mark.parametrize("second, enhance", [("wide2.mp4", False), ("tall.mp4", True)])
def test_added_clip_plays_and_exports_in_step(client, app, media, second, enhance):
    body = start(client, media / "wide.mp4")
    first_url, first_words = body["media"]["url"], len(body["words"])
    client.post("/api/edit/cut", json={"revision": body["revision"], "word_ids": [2], "cut": True})
    body = add(client, client.get("/api/project").json(), media / second)
    offset = body["clips"][1]["start"]
    assert len(body["clips"]) == 2 and len(body["words"]) == first_words * 2
    assert body["words"][1]["is_deleted"]                           # the earlier cut is kept
    assert body["words"][first_words]["start"] == pytest.approx(offset + 0.5, abs=0.02)
    assert client.get(body["media"]["url"]).status_code == 200 and body["media"]["url"] != first_url
    preview = app.state.studio.media_file(body["media"]["url"].rsplit("/", 1)[1])
    video, _, length = probe(preview)
    assert length == pytest.approx(body["summary"]["raw_duration"], abs=0.05)
    assert int(video["nb_read_frames"]) == round(body["summary"]["raw_duration"] * 30)
    assert level(preview, 440, 1) > level(preview, 880, 1) + 15
    assert level(preview, 880, offset + 1) > level(preview, 440, offset + 1) + 15

    _, out = export(client, app, enhance_voice=enhance)
    video, _, length = probe(out)
    edited = body["summary"]["edited_duration"]
    assert (video["width"], video["height"]) == (640, 360)
    assert length == pytest.approx(edited, abs=0.1)
    assert float(video["duration"]) == pytest.approx(edited, abs=0.1)       # 29.97 clips are not stretched
    assert level(out, 440, 0.6) > level(out, 880, 0.6) + 15
    assert level(out, 880, edited - 1.2) > level(out, 440, edited - 1.2) + 15


def test_added_clip_undo_redo_reopen_and_delete(client, app, media):
    body = start(client, media / "wide.mp4")
    pid, before = body["project_id"], body
    body = add(client, body, media / "wide2.mp4")
    undone = client.post("/api/undo", json={"revision": body["revision"]}).json()
    assert undone["words"] == before["words"] and undone["media"]["url"] == before["media"]["url"]
    assert undone["summary"]["raw_duration"] == before["summary"]["raw_duration"] and len(undone["clips"]) == 1
    redone = client.post("/api/redo", json={"revision": undone["revision"]}).json()
    assert redone["words"] == body["words"] and redone["media"]["url"] == body["media"]["url"]
    routes_media.cleanup_on_start(app.state.studio)                 # keeps every clip of a saved project
    app.state.studio.close()
    again = client.post(f"/api/projects/{pid}/open").json()
    assert [w["start"] for w in again["words"]] == [w["start"] for w in body["words"]]
    assert client.get(again["media"]["url"]).status_code == 200
    text = app.state.studio.project_path(pid).read_text(encoding="utf-8")
    assert '"source_path"' not in text
    third = add(client, again, media / "wide2.mp4")                 # joins onto the finished preview
    assert len(third["clips"]) == 3 and third["clips"][2]["start"] == pytest.approx(8, abs=0.1)
    assert client.delete(f"/api/projects/{pid}").status_code == 200
    assert list(app.state.paths.media.iterdir()) == []


def test_clip_is_refused_when_the_project_changed(client, app, media):
    body = start(client, media / "wide.mp4")
    r = client.post(f"/api/projects/{'a' * 32}/clips/{upload(client, media / 'wide2.mp4')}")
    assert r.status_code == 404
    silent = media / "silent.mp4"
    ff("-i", media / "wide2.mp4", "-an", "-c", "copy", silent)
    r = client.post(f"/api/projects/{body['project_id']}/clips/{upload(client, silent)}")
    assert wait(client, r.json()["job_id"])["error"] == "This video has no sound track"
    assert len(list(app.state.paths.media.iterdir())) == 1          # nothing left behind
    assert client.get("/api/project").json()["revision"] == body["revision"]


# ---------- lossless ----------
def test_lossless_master_holds_the_recorded_frames(client, app, media):
    body = start(client, media / "wide.mp4")
    body = client.post("/api/edit/cut", json={"revision": body["revision"], "word_ids": [3], "cut": True}).json()
    res, out = export(client, app, lossless=True)
    assert res["lossless"] and out.name.endswith("_v1_lossless.mkv")
    video, audio, length = probe(out)
    assert video["codec_name"] == "ffv1" and audio["codec_name"].startswith("pcm_")
    assert length == pytest.approx(body["summary"]["edited_duration"], abs=0.1)

    def frames(path):
        text = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0", "-fps_mode", "passthrough",
                               "-f", "framemd5", "-"], capture_output=True, text=True, check=True).stdout
        return [row.rsplit(",", 1)[1].strip() for row in text.splitlines() if row and row[0] != "#"]
    assert set(frames(out)) <= set(frames(media / "wide.mp4"))
    assert export(client, app)[1].name.endswith("_v2.mp4")          # one version count for both kinds


def test_lossless_master_of_clips(client, app, media):
    body = start(client, media / "wide.mp4")
    body = add(client, body, media / "wide2.mp4")
    _, out = export(client, app, lossless=True)
    edited = body["summary"]["edited_duration"]
    assert probe(out)[2] == pytest.approx(edited, abs=0.15)
    assert level(out, 880, edited - 1.2) > level(out, 440, edited - 1.2) + 15
    add(client, client.get("/api/project").json(), media / "tall.mp4")
    body = client.get("/api/project").json()
    job = wait(client, client.post("/api/export", json={"revision": body["revision"], "lossless": True}).json()["job_id"])
    assert "Clip 3 has a different picture size" in job["error"]
    assert not [p for p in app.state.paths.exports.rglob("*") if p.name.startswith((".", "tmp_"))]


# ---------- Clean voice ----------
def test_clean_voice_needs_its_tool(client, media):
    body = start(client, media / "wide.mp4")
    r = client.post("/api/export", json={"revision": body["revision"], "clean_voice": True})
    assert r.status_code == 409 and r.json()["detail"] == "Install Clean voice first."


def test_clean_voice_runs_the_tool_before_the_filters(client, app, media, monkeypatch):
    """A stand-in for the tool: this checks the wiring, not the sound."""
    from scriptcut.engine import audio_mastering
    body = start(client, media / "wide.mp4")
    tool = app.state.paths.tools / "deepfilter" / "deep-filter.exe"
    tool.parent.mkdir(parents=True)
    tool.write_bytes(b"x")
    monkeypatch.setattr(config, "voice_cleaner", lambda tools=None: tool)
    calls, real = [], subprocess.run

    def run(cmd, *a, **k):
        if cmd[0] == str(tool):
            calls.append(cmd)
            shutil.copy(cmd[-1], cmd[3])
            return subprocess.CompletedProcess(cmd, 0)
        return real(cmd, *a, **k)
    monkeypatch.setattr(audio_mastering.subprocess, "run", run)
    _, out = export(client, app, clean_voice=True)
    assert len(calls) == 1 and calls[0][1:3] == ["-D", "-o"]
    assert probe(out)[2] == pytest.approx(body["summary"]["edited_duration"], abs=0.06)


# ---------- free space and the running export ----------
def test_full_drive_stops_the_export(client, app, media, monkeypatch):
    body = start(client, media / "wide.mp4")
    for lossless in (False, True):
        assert client.get(f"/api/export/space?lossless={lossless}").json()["fits"]
    monkeypatch.setattr(export_space, "free_bytes", lambda folder: 1000)
    space = client.get("/api/export/space").json()
    assert not space["fits"] and "Not enough space" in space["message"]
    r = client.post("/api/export", json={"revision": body["revision"]})
    assert r.status_code == 409 and "Not enough space" in r.json()["detail"]
    monkeypatch.setattr(export_space, "_rate", lambda source, lossless: None)
    assert client.get("/api/export/space").json()["fits"]           # an unknown size never blocks


def test_export_is_followed_from_another_project(client, app, media, monkeypatch):
    from scriptcut.server import routes_export
    opened = []
    monkeypatch.setattr(routes_export, "reveal_in_explorer", opened.append)
    assert client.get("/api/export/current").json() is None
    first = start(client, media / "wide.mp4")
    r = client.post("/api/export", json={"revision": first["revision"], "enhance_voice": False})
    start(client, media / "wide2.mp4")                              # work goes on meanwhile
    now = client.get("/api/export/current").json()
    assert now["job_id"] == r.json()["job_id"] and now["project_id"] == first["project_id"] and now["name"] == "wide"
    result = wait(client, now["job_id"])["result"]
    assert client.post(f"/api/exports/{result['export_id']}/reveal").status_code == 200 and opened
    assert client.post("/api/export/current/dismiss").status_code == 200
    assert client.get("/api/export/current").json() is None
