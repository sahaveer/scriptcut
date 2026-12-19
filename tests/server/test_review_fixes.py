"""Fixes from the review of Tasks 3-6 (each test failed before its fix)."""
import subprocess
import threading
from pathlib import Path

import pytest

from scriptcut.server.jobs import Jobs
from tests.server.helpers import make_project


@pytest.fixture
def studio(app):
    return app.state.studio


# 1. Two exports at once ------------------------------------------------------------------------
def test_start_exclusive_allows_only_one():
    jobs, release = Jobs(workers=4), threading.Event()
    barrier, ids = threading.Barrier(8), []

    def call():
        barrier.wait()
        ids.append(jobs.start_exclusive("export", lambda r: release.wait(10)))

    threads = [threading.Thread(target=call) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    release.set()
    assert len([i for i in ids if i]) == 1 and ids.count(None) == 7


# 2. A failed preview build never removes the project's media ---------------------------------
def test_make_proxy_failure_returns_none(studio, monkeypatch, tmp_path):
    from scriptcut.engine import encoders
    from scriptcut.server import routes_media

    def broken(*a, **k):
        raise RuntimeError("no encoder")
    monkeypatch.setattr(encoders, "pick", broken)
    src = tmp_path / "clip.mov"
    src.write_bytes(b"")
    assert routes_media.make_proxy(studio, src, {"width": 1080, "height": 1920}) is None


# 3. Encoder: same arguments in the test as in the export; fall back on failure ---------------
def test_test_encode_uses_export_arguments(monkeypatch):
    from scriptcut.engine import encoders
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: seen.append(cmd) or subprocess.CompletedProcess(cmd, 0))
    enc = encoders.Encoder("hevc_nvenc", tuple(encoders._ARGS["hevc_nvenc"]))
    assert encoders.test_encode("ffmpeg", "hevc_nvenc")
    cmd = seen[0]
    args = encoders.video_args(enc, bitrate=8_000_000, gop=30)
    assert cmd[cmd.index("-c:v"):cmd.index("-c:v") + len(args)] == args
    assert "uhq" not in " ".join(encoders.video_args(enc, bitrate=0, ten_bit=True))


def test_export_falls_back_when_encoder_fails(tmp_path):
    from tests.server.media_helpers import fixtures
    from scriptcut.engine.encoders import Encoder
    from scriptcut.engine.video_assembler import assemble_first_cut
    src = fixtures() / "talk.mp4"
    out = tmp_path / "out.mp4"
    res = assemble_first_cut(str(src), str(out), [{"start": 0.5, "end": 1.5}], enhance_audio=False,
                             encoder=Encoder("hevc_broken", ()))
    assert out.is_file() and res["encoder"] != "hevc_broken"


# 4. Only one ScriptCut per work folder -------------------------------------------------------
def test_single_instance_lock(tmp_path):
    from scriptcut.__main__ import acquire_instance, release_instance
    first = acquire_instance(tmp_path, "http://127.0.0.1:1/?t=x")
    assert first is not None
    assert acquire_instance(tmp_path, "http://127.0.0.1:2/?t=y") is None
    from scriptcut.__main__ import running_instance_url
    assert running_instance_url(tmp_path) == "http://127.0.0.1:1/?t=x"
    release_instance(first)
    again = acquire_instance(tmp_path, "http://127.0.0.1:3/?t=z")
    assert again is not None
    release_instance(again)


# 5. Delete while the media is in use ---------------------------------------------------------
def test_delete_refused_while_job_runs(client, studio, app):
    pid = make_project(studio)
    client.post(f"/api/projects/{pid}/open")
    release = threading.Event()
    app.state.jobs.start("export", lambda r: release.wait(10))
    try:
        r = client.delete(f"/api/projects/{pid}")
        assert r.status_code == 409 and "finish" in r.json()["detail"]
    finally:
        release.set()
    assert (studio.paths.projects / f"{pid}.scriptcut").is_file()


def test_delete_with_open_media_file_changes_nothing(client, studio):
    pid = make_project(studio)
    media = next(p for p in studio.paths.media.rglob("*") if p.is_file())
    with open(media, "rb"):
        r = client.delete(f"/api/projects/{pid}")
    if r.status_code == 200:
        pytest.skip("this filesystem allows renaming folders with open files")
    assert r.status_code == 409
    assert (studio.paths.projects / f"{pid}.scriptcut").is_file() and media.is_file()
    assert [p["id"] for p in client.get("/api/projects").json()] == [pid]


# 6. Keeps never run past the end of the attached video ---------------------------------------
def test_clamp_keeps_to_video_length():
    from scriptcut.server.routes_export import clamp_keeps
    keeps = [{"start": 0.0, "end": 4.0}, {"start": 5.0, "end": 9.9}, {"start": 9.95, "end": 10.0}]
    assert clamp_keeps(keeps, 9.6) == [{"start": 0.0, "end": 4.0}, {"start": 5.0, "end": 9.6}]
