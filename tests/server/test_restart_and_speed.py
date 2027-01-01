import threading
import time

import pytest

from scriptcut.server import clips, encode, export_folder, routes_media
from tests.server.media_helpers import fixtures, upload, wait

WORDS = {"words": [{"id": i, "word": w, "start": i * .5, "end": i * .5 + .4} for i, w in enumerate("one two three four".split())],
         "silences": []}


def test_restart_waits_for_work(app, client):
    run = client.get("/api/restart").json()["id"]
    asked = []
    app.state.restart = lambda: asked.append(1)
    hold = threading.Event()
    job = app.state.jobs.start("export", lambda report: hold.wait(5))
    assert client.post("/api/restart").status_code == 409
    hold.set()
    wait(client, job)
    app.state.jobs.uploading()
    assert client.post("/api/restart").status_code == 409 and not asked
    app.state.jobs._upload_at = float("-inf")
    assert client.post("/api/restart").json() == {"id": run} and asked == [1]


def test_restart_keeps_the_port_and_the_page(monkeypatch):
    from scriptcut import __main__ as start
    sock = start.bind_free_port(8700)
    port = sock.getsockname()[1]
    threading.Timer(.5, sock.close).start()
    again = start._reopen(port)
    assert again.getsockname()[1] == port
    again.close()


@pytest.fixture
def studio(app):
    return app.state.studio


class Speech:
    def __init__(self, words=WORDS, seconds=.3):
        self.words, self.seconds, self.at = words, seconds, []

    def transcribe(self, path, progress):
        self.at.append(time.monotonic())
        time.sleep(self.seconds)
        progress(1.0)
        self.at.append(time.monotonic())
        return {"words": [dict(w) for w in self.words["words"]], "silences": []}


def test_speech_progress_moves_inside_a_window(studio, monkeypatch, tmp_path):
    monkeypatch.setattr(routes_media, "transcriber", lambda models: Speech(seconds=1.8))
    seen = []
    routes_media.listen(studio, tmp_path / "a.mp4", 30, seen.append)
    assert len(seen) >= 3 and seen == sorted(seen) and 0 < seen[0] < seen[1] < 1 and seen[-1] == 1


@pytest.fixture
def video():
    return next(p for p in sorted(fixtures().glob("*.mp4")))


def finish(client, path, **body):
    r = client.post(f"/api/uploads/{upload(client, path)}/finish", json=body)
    return wait(client, r.json()["job_id"])


def test_second_recording_joins_the_first_preview(client, studio, monkeypatch, video):
    speech = Speech()
    monkeypatch.setattr(routes_media, "transcriber", lambda models: speech)
    made = []
    real = encode.run
    monkeypatch.setattr(encode, "run", lambda cmd, *a: made.append(cmd[-1]) or real(cmd, *a))
    job = finish(client, video, more=True)
    assert job["state"] == "done", job
    pid = job["result"]["project_id"]
    client.post(f"/api/projects/{pid}/open")
    first = studio.meta["proxy_id"]
    r = client.post(f"/api/projects/{pid}/clips/{upload(client, video)}")
    job = wait(client, r.json()["job_id"])
    assert job["state"] == "done", job
    assert [name.replace("\\", "/").split("/")[-1] for name in made] == ["piece_0.mp4", "piece_1.mp4"]  # no clip twice
    assert len(studio.meta["clips"]["items"]) == 2 and studio.meta["clips"]["preview"] != first


def test_no_speech_leaves_no_preview_behind(client, studio, monkeypatch, video):
    monkeypatch.setattr(routes_media, "transcriber", lambda models: Speech({"words": []}))
    job = finish(client, video, more=True)
    assert job["state"] == "error" and "No speech" in job["error"]
    assert not list(studio.paths.media.iterdir())


def test_ffmpeg_progress_and_failure(video, tmp_path):
    seen = []
    encode.run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-c", "copy", str(tmp_path / "a.mp4")], 1, seen.append)
    assert seen and seen[-1] > 0
    import subprocess
    with pytest.raises(subprocess.CalledProcessError) as error:
        encode.run(["ffmpeg", "-v", "error", "-i", str(tmp_path / "none.mp4"), str(tmp_path / "b.mp4")], 1, seen.append)
    assert b"none.mp4" in error.value.stderr


def test_export_switches_are_remembered(client, paths):
    assert client.get("/api/export/settings").json() == {}
    export_folder.remember(paths, {"enhance": False, "clean": True, "srt": False, "other": 1})
    assert client.get("/api/export/settings").json() == {"enhance": False, "clean": True, "srt": False}
