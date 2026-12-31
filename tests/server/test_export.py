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


# ---------- extension export options (no real encode: the cut is faked) ----------
class _Enc:
    name = "fake"


@pytest.fixture
def option_app(make_app_with, monkeypatch):
    """Build an app whose extension registers the given export options, with a faked cut."""
    from scriptcut.server import files
    from tests.server.ext_fixtures import Entry
    from tests.server.helpers import make_project

    def fake_assemble(source, work, cut_list, enhance_audio=True, progress_callback=None, encoder=None):
        from pathlib import Path
        Path(work).write_bytes(b"cut")
        return {"encoder": "fake"}

    monkeypatch.setattr("scriptcut.engine.video_assembler.assemble_first_cut", fake_assemble)
    monkeypatch.setattr("scriptcut.engine.encoders.pick", lambda *a, **k: _Enc())
    monkeypatch.setattr(files, "probe", lambda p: {"duration": 10.0})

    def make(options, sections=None):
        def register(host):
            for o in options:
                host.add_export_option(o["key"], o.get("label", o["key"]), o.get("default", True), o["run"],
                                       o.get("available"))

        c = make_app_with([Entry("optext", register)])
        studio = c.app.state.studio
        pid = make_project(studio, sections=sections)
        body = c.post(f"/api/projects/{pid}/open").json()
        return c, studio, body

    return make


def run_export(c, body, **payload):
    r = c.post("/api/export", json={"revision": body["revision"], **payload})
    assert r.status_code == 200, r.text
    job = wait(c, r.json()["job_id"])
    assert job["state"] == "done", job
    return job["result"]


def test_export_without_options_unchanged(option_app):
    c, _, body = option_app([])
    res = run_export(c, body)
    assert set(res) == {"export_id", "filename", "duration", "encoder", "has_srt", "outputs", "option_errors", "lossless"}
    assert res["outputs"] == [] and res["option_errors"] == [] and res["lossless"] is False


def test_export_option_output_registered_and_downloadable(option_app):
    def run(cut, snapshot, report):
        report(0.5, "Halfway")
        out = snapshot["folder"] / "extra.txt"
        out.write_text("hello", encoding="utf-8")
        return out

    c, _, body = option_app([{"key": "extra", "run": run}])
    res = run_export(c, body)
    assert len(res["outputs"]) == 1
    item = res["outputs"][0]
    assert item["key"] == "extra" and item["filename"] == "extra.txt"
    r = c.get(f"/api/exports/{item['export_id']}/file")
    assert r.status_code == 200 and r.content == b"hello"
    assert c.get(f"/api/exports/{res['export_id']}/file").status_code == 200


def test_failing_option_keeps_plain_cut(option_app):
    from scriptcut.server.jobs import JobError

    def boom(cut, snapshot, report):
        raise RuntimeError("secret detail")

    def polite(cut, snapshot, report):
        raise JobError("No room left")

    def fine(cut, snapshot, report):
        return None

    c, _, body = option_app([{"key": "boom", "run": boom}, {"key": "polite", "run": polite},
                             {"key": "fine", "run": fine}])
    res = run_export(c, body)
    errors = {e["key"]: e["message"] for e in res["option_errors"]}
    assert set(errors) == {"boom", "polite"}
    assert errors["polite"] == "No room left" and "secret detail" not in errors["boom"]
    assert res["outputs"] == []
    assert c.get(f"/api/exports/{res['export_id']}/file").status_code == 200


def test_option_path_outside_folder_ignored(option_app, tmp_path, caplog):
    outside = tmp_path / "evil.txt"
    outside.write_text("x", encoding="utf-8")

    def run(cut, snapshot, report):
        return outside

    c, _, body = option_app([{"key": "evil", "run": run}])
    with caplog.at_level("WARNING"):
        res = run_export(c, body)
    assert res["outputs"] == [] and res["option_errors"] == []
    assert any("evil" in rec.getMessage() for rec in caplog.records)


def test_option_receives_layout_and_sections(option_app):
    seen = {}

    def run(cut, snapshot, report):
        seen["cut"], seen["snap"] = cut, snapshot
        seen["cut_exists"] = cut.is_file()

    c, studio, body = option_app([{"key": "peek", "run": run}], sections={"someext": {"k": [1, 2]}})
    layout = {"lines": [{"t": "a"}]}
    studio.set_caption_layout(body["caption_revision"], layout)
    run_export(c, body)
    snap = seen["snap"]
    assert seen["cut_exists"] and seen["cut"].name.endswith("_v1.mp4")
    assert set(snap) >= {"project_id", "revision", "caption_revision", "captions", "sections", "keep_segments",
                         "canvas", "name", "stem", "version", "folder"}
    assert snap["project_id"] == body["project_id"] and snap["revision"] == body["revision"]
    assert snap["caption_revision"] == body["caption_revision"]
    assert snap["captions"]["layout"]["lines"] == layout["lines"]
    assert snap["sections"] == {"someext": {"k": [1, 2]}}
    assert snap["canvas"] == body["canvas"] and snap["version"] == 1 and snap["keep_segments"]
    assert snap["folder"] == seen["cut"].parent


def test_unavailable_option_not_listed_and_not_run(option_app):
    ran = []

    def mk(key):
        def run(cut, snapshot, report):
            ran.append(key)
        return run

    def raises(studio):
        raise RuntimeError("nope")

    c, _, body = option_app([
        {"key": "yes", "run": mk("yes"), "label": "Yes", "default": False},
        {"key": "no", "run": mk("no"), "available": lambda studio: False},
        {"key": "bad", "run": mk("bad"), "available": raises},
        {"key": "seen", "run": mk("seen"), "available": lambda studio: studio.active is not None},
    ])
    listed = {o["key"]: o for o in c.get("/api/export/options").json()}
    assert listed["yes"] == {"key": "yes", "label": "Yes", "default": False, "available": True}
    assert [k for k, o in listed.items() if not o["available"]] == ["no", "bad"]
    run_export(c, body, options={"no": True, "bad": True, "yes": True, "unknown": True})
    assert ran == ["yes", "seen"]


def test_option_values_and_defaults(option_app):
    ran = []

    def mk(key):
        return lambda cut, snapshot, report: ran.append(key)

    c, _, body = option_app([{"key": "on", "run": mk("on"), "default": True},
                             {"key": "off", "run": mk("off"), "default": False}])
    run_export(c, body, options={"on": False})
    assert ran == []
    body = c.get("/api/project").json()
    run_export(c, body, options={"off": True})
    assert ran == ["on", "off"]
    r = c.post("/api/export", json={"revision": c.get("/api/project").json()["revision"], "options": {"on": "yes"}})
    assert r.status_code == 422
