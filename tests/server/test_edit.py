import json
from pathlib import Path

import pytest

from tests.server.helpers import make_project


@pytest.fixture
def opened(client, app):
    studio = app.state.studio
    pid = make_project(studio)
    body = client.post(f"/api/projects/{pid}/open").json()
    return client, studio, body


def flags(body):
    return {w["id"]: w["is_deleted"] for w in body["words"]}


def pause_flags(body):
    return [p["is_deleted"] for p in body["pauses"]]


def post(client, path, body, **data):
    r = client.post(path, json={"revision": body["revision"], **data})
    return r


def test_cut_and_restore_words(opened):
    client, studio, body = opened
    r = post(client, "/api/edit/cut", body, word_ids=[2, 3], cut=True)
    assert r.status_code == 200
    after = r.json()
    assert [k for k, v in flags(after).items() if v] == [2, 3]
    assert pause_flags(after) == pause_flags(body)
    after2 = post(client, "/api/edit/cut", after, word_ids=[2], cut=False).json()
    assert [k for k, v in flags(after2).items() if v] == [3]


def test_cut_unknown_word_422(opened):
    client, _, body = opened
    assert post(client, "/api/edit/cut", body, word_ids=[999], cut=True).status_code == 422


def long_pause(body):
    return next(p["index"] for p in body["pauses"] if p["end"] - p["start"] > 1.0)


def test_pause_toggle(opened):
    client, _, body = opened
    idx = long_pause(body)
    r = post(client, "/api/edit/pause", body, pause_index=idx, cut=True)
    assert r.status_code == 200
    after = r.json()
    assert [p["index"] for p in after["pauses"] if p["is_deleted"]] == [idx]
    assert flags(after) == flags(body)
    assert post(client, "/api/edit/pause", after, pause_index=len(after["pauses"]), cut=True).status_code == 422


def test_cut_pauses(opened):
    client, _, body = opened
    after = post(client, "/api/edit/cut_pauses", body, min_sec=0.75).json()
    assert [p["index"] for p in after["pauses"] if p["is_deleted"]] == [long_pause(body)]  # only the 1.4 s pause
    assert flags(after) == flags(body)
    assert post(client, "/api/edit/cut_pauses", after, min_sec=-1).status_code == 422


@pytest.mark.parametrize("level", ["tight", "natural", "relaxed"])
def test_pacing_keeps_every_cut(opened, level):
    client, _, body = opened
    body = post(client, "/api/edit/cut", body, word_ids=[3], cut=True).json()
    body = post(client, "/api/edit/pause", body, pause_index=long_pause(body), cut=True).json()
    after = post(client, "/api/edit/pacing", body, level=level).json()
    assert after["pacing"] == level
    assert flags(after) == flags(body)
    assert pause_flags(after) == pause_flags(body)


def test_pacing_unknown_422(opened):
    client, _, body = opened
    assert post(client, "/api/edit/pacing", body, level="fast").status_code == 422


def test_pacing_changes_timing(opened):
    client, _, body = opened
    body = post(client, "/api/edit/pause", body, pause_index=long_pause(body), cut=True).json()
    tight = post(client, "/api/edit/pacing", body, level="tight").json()
    relaxed = post(client, "/api/edit/pacing", tight, level="relaxed").json()
    assert relaxed["summary"]["edited_duration"] > tight["summary"]["edited_duration"]


def test_word_text(opened):
    client, _, body = opened
    after = post(client, "/api/edit/word_text", body, word_id=2, text="tonight").json()
    assert [w["word"] for w in after["words"] if w["id"] == 2] == ["tonight"]
    assert flags(after) == flags(body)
    assert post(client, "/api/edit/word_text", after, word_id=2, text="x" * 201).status_code == 422
    assert post(client, "/api/edit/word_text", after, word_id=2, text="   ").status_code == 422
    assert post(client, "/api/edit/word_text", after, word_id=99, text="hi").status_code == 422


def times(body, word_id):
    return next((w["start"], w["end"]) for w in body["words"] if w["id"] == word_id)


@pytest.mark.parametrize("edge, frames, expected", [
    ("start", 1, (0.753, 1.0)), ("start", -5, (0.553, 1.0)), ("end", -1, (0.72, 0.967)), ("end", 1, (0.72, 1.033))])
def test_trim_moves_one_edge_by_frames(opened, edge, frames, expected):
    client, _, body = opened
    after = post(client, "/api/edit/trim", body, word_id=2, edge=edge, frames=frames).json()
    assert times(after, 2) == expected
    undone = client.post("/api/undo", json={"revision": after["revision"]}).json()
    assert times(undone, 2) == (0.72, 1.0)


def test_trim_takes_time_from_the_next_word_but_leaves_it_40_ms(opened):
    client, _, body = opened
    after = post(client, "/api/edit/trim", body, word_id=2, edge="end", frames=5).json()
    assert times(after, 2) == (0.72, 1.11) and times(after, 3) == (1.11, 1.15)


def test_trim_uses_the_frame_rate_of_the_project(opened):
    client, studio, body = opened
    studio.active.fps = 25.0
    after = post(client, "/api/edit/trim", body, word_id=2, edge="end", frames=-1).json()
    assert times(after, 2) == (0.72, 0.96)


def test_trim_keeps_every_cut(opened):
    client, _, body = opened
    body = post(client, "/api/edit/cut", body, word_ids=[3], cut=True).json()
    body = post(client, "/api/edit/pause", body, pause_index=long_pause(body), cut=True).json()
    after = post(client, "/api/edit/trim", body, word_id=4, edge="end", frames=5).json()
    assert flags(after) == flags(body)
    cut = [p for p in after["pauses"] if p["is_deleted"]]
    assert [(p["start"], p["end"]) for p in cut] == [(1.767, 3.0)]
    assert after["summary"]["edited_duration"] > body["summary"]["edited_duration"]


def test_trim_bad_input_422(opened):
    client, _, body = opened
    for bad in ({"word_id": 99}, {"edge": "middle"}, {"frames": 61}):
        assert post(client, "/api/edit/trim", body, **{"word_id": 2, "edge": "end", "frames": 1, **bad}).status_code == 422


def test_restore_all(opened):
    client, _, body = opened
    body = post(client, "/api/edit/cut", body, word_ids=[1, 2], cut=True).json()
    body = post(client, "/api/edit/pause", body, pause_index=long_pause(body), cut=True).json()
    after = post(client, "/api/edit/restore_all", body).json()
    assert not any(flags(after).values()) and not any(pause_flags(after))


def test_accept_suggestion_cuts_only_its_words(opened):
    client, _, body = opened
    sid = body["suggestions"][0]["id"]
    r = client.post(f"/api/suggestions/{sid}/accept", json={"revision": body["revision"]})
    assert r.status_code == 200
    after = r.json()
    assert [k for k, v in flags(after).items() if v] == [1, 2, 3, 4]
    assert after["suggestions"] == []
    undone = client.post("/api/undo", json={"revision": after["revision"]}).json()
    assert not any(flags(undone).values()) and len(undone["suggestions"]) == 1


def test_dismiss_suggestion_undoable(opened):
    client, _, body = opened
    sid = body["suggestions"][0]["id"]
    after = client.post(f"/api/suggestions/{sid}/dismiss", json={"revision": body["revision"]}).json()
    assert after["suggestions"] == []
    assert flags(after) == flags(body)
    undone = client.post("/api/undo", json={"revision": after["revision"]}).json()
    assert [s["id"] for s in undone["suggestions"]] == [sid]


def test_unknown_suggestion_404(opened):
    client, _, body = opened
    assert client.post("/api/suggestions/s99/accept", json={"revision": body["revision"]}).status_code == 404
    assert client.post("/api/suggestions/..%2Fx/dismiss", json={"revision": body["revision"]}).status_code in (404, 422)


def test_captions(opened):
    client, _, body = opened
    assert body["captions"]["enabled"] is False
    after = post(client, "/api/captions", body, enabled=True, preset="neon").json()
    assert after["captions"] == {**after["captions"], "enabled": True, "preset": "neon"}
    assert after["captions"]["cues"]
    assert flags(after) == flags(body)
    assert post(client, "/api/captions", after, enabled=True, preset="no_such_style").status_code == 422


def test_stale_revision_on_edit_409(opened):
    client, _, body = opened
    post(client, "/api/edit/cut", body, word_ids=[1], cut=True)
    assert post(client, "/api/edit/cut", body, word_ids=[2], cut=True).status_code == 409


def test_srt_download(opened):
    client, _, body = opened
    pid = body["project_id"]
    r = client.get(f"/api/projects/{pid}/srt")
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    assert r.headers["content-disposition"].endswith('.srt"')
    assert "-->" in r.text
    assert client.get(f"/api/projects/{'1' * 32}/srt").status_code == 404


def test_srt_never_1000_ms(tmp_path):
    from scriptcut.engine.drift_schema import DriftProjectModel
    (tmp_path / "v.mp4").write_bytes(b"")
    m = DriftProjectModel(str(tmp_path / "v.mp4"), project_name="t", aspect_ratio="16:9",
                          metadata={"duration": 4000.0, "fps": 30.0, "width": 1920, "height": 1080})
    m.set_transcript([{"id": 1, "word": "long", "start": 0.0, "end": 3800.0, "is_deleted": False}], [])
    m.audio_envelope, m._envelope_tried = None, True
    m.caption_cues = [{"start": 3723.9995, "end": 3725.5, "text": "hi", "word_ids": [1]}]
    srt = m.export_srt_content()
    assert ",1000" not in srt
    assert "01:02:04,000 -->" in srt


def test_clean_cuts_silences_and_retakes_in_one_step(client, app, monkeypatch):
    from tests.server import helpers
    words = [{**w, "word": "edit"} if w["id"] == 4 else w for w in helpers.WORDS]
    monkeypatch.setattr(helpers, "WORDS", words)
    body = client.post(f"/api/projects/{make_project(app.state.studio)}/open").json()
    after = post(client, "/api/edit/clean", body).json()
    assert [k for k, v in flags(after).items() if v] == [1, 2, 3, 4]      # the earlier take goes, the last one stays
    assert after["cleaned"]["words"] == 4 and after["cleaned"]["silences"] >= 1
    assert after["suggestions"] == []                                     # nothing left to suggest for cut words
    undone = post(client, "/api/undo", after).json()
    assert flags(undone) == flags(body) and pause_flags(undone) == pause_flags(body)
    assert undone["suggestions"] == body["suggestions"]
    assert client.post("/api/undo", json={"revision": undone["revision"]}).status_code == 409   # it was one step
    again = post(client, "/api/edit/clean", post(client, "/api/edit/clean", undone).json()).json()
    assert again["cleaned"] == {"words": 0, "silences": 0}
