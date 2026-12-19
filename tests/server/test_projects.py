import json

import pytest

from scriptcut.server.state import Conflict, Studio
from tests.server.helpers import make_project


@pytest.fixture
def studio(app):
    return app.state.studio


def test_list_and_open(client, studio):
    pid = make_project(studio, name="My first video")
    r = client.get("/api/projects")
    assert r.status_code == 200
    items = r.json()
    assert [p["id"] for p in items] == [pid]
    assert items[0]["name"] == "My first video"
    assert items[0]["has_video"] is True
    assert items[0]["duration"] == pytest.approx(10.0)
    r = client.post(f"/api/projects/{pid}/open")
    assert r.status_code == 200
    body = r.json()
    for key in ("project_id", "name", "revision", "summary", "words", "pauses", "keep_segments", "suggestions",
                "captions", "canvas", "media", "can_undo", "can_redo", "pacing"):
        assert key in body, key
    assert body["project_id"] == pid
    assert body["media"]["kind"] == "video"
    assert body["can_undo"] is False


def test_unknown_id_404(client):
    assert client.post("/api/projects/" + "0" * 32 + "/open").status_code == 404
    assert client.delete("/api/projects/" + "0" * 32).status_code == 404


@pytest.mark.parametrize("bad", ["..%2F..", "a" * 31, "A" * 32, "g" * 32, "a" * 33])
def test_bad_ids_422(client, bad):
    assert client.post(f"/api/projects/{bad}/open").status_code == 422
    assert client.delete(f"/api/projects/{bad}").status_code == 422


def test_stale_revision_409_and_unchanged(client, studio):
    pid = make_project(studio)
    first = client.post(f"/api/projects/{pid}/open").json()
    before = (studio.paths.projects / f"{pid}.scriptcut").read_bytes()
    studio.commit(first["revision"], lambda m: m.cut_words([1], True))
    with pytest.raises(Conflict):
        studio.commit(first["revision"], lambda m: m.cut_words([2], True))
    assert not [w for w in studio.active.words if w["id"] == 2][0]["is_deleted"]
    r = client.post("/api/undo", json={"revision": first["revision"]})
    assert r.status_code == 409
    assert (studio.paths.projects / f"{pid}.scriptcut").read_bytes() != before  # first commit saved


def test_undo_then_redo_round_trip(client, studio):
    pid = make_project(studio)
    rev = client.post(f"/api/projects/{pid}/open").json()["revision"]
    original = json.dumps(studio.active.words, sort_keys=True)
    after = studio.commit(rev, lambda m: m.cut_words([2, 3], True))
    cut = json.dumps(studio.active.words, sort_keys=True)
    assert cut != original
    r = client.post("/api/undo", json={"revision": after["revision"]})
    assert r.status_code == 200 and r.json()["can_redo"] is True
    assert json.dumps(studio.active.words, sort_keys=True) == original
    r = client.post("/api/redo", json={"revision": r.json()["revision"]})
    assert r.status_code == 200
    assert json.dumps(studio.active.words, sort_keys=True) == cut


def test_nothing_to_undo(client, studio):
    pid = make_project(studio)
    rev = client.post(f"/api/projects/{pid}/open").json()["revision"]
    r = client.post("/api/undo", json={"revision": rev})
    assert r.status_code == 409 or r.status_code == 400
    assert client.post("/api/redo", json={"revision": rev}).status_code in (400, 409)


def test_atomic_save_keeps_backup(client, studio):
    pid = make_project(studio)
    rev = client.post(f"/api/projects/{pid}/open").json()["revision"]
    rev = studio.commit(rev, lambda m: m.cut_words([1], True))["revision"]
    studio.commit(rev, lambda m: m.cut_words([2], True))
    assert (studio.paths.projects / f"{pid}.scriptcut.bak").is_file()
    assert not list(studio.paths.projects.glob("*.tmp"))


def test_delete_moves_to_trash(client, studio):
    pid = make_project(studio)
    media_dir = next(p for p in studio.paths.media.iterdir() if p.is_dir())
    r = client.delete(f"/api/projects/{pid}")
    assert r.status_code == 200
    assert not (studio.paths.projects / f"{pid}.scriptcut").exists()
    assert not media_dir.exists()
    trash = studio.paths.temp / "trash"
    assert (trash / pid / f"{pid}.scriptcut").is_file()
    assert client.get("/api/projects").json() == []


def test_undo_never_changes_media(client, studio):
    pid = make_project(studio, kind="audio")
    rev = client.post(f"/api/projects/{pid}/open").json()["revision"]
    rev = studio.commit(rev, lambda m: m.cut_words([1], True))["revision"]
    # simulate attaching a video (media change is not an edit)
    new_media = studio.paths.media / studio.new_id()
    new_media.mkdir()
    (new_media / "video.mp4").write_bytes(b"")
    rev = studio.replace_media(rev, new_media.name, new_media / "video.mp4", "video",
                               metadata={"duration": 10.0, "fps": 30.0, "width": 1080, "height": 1920})["revision"]
    r = client.post("/api/undo", json={"revision": rev})
    assert r.status_code == 200
    body = r.json()
    assert body["media"]["kind"] == "video"
    assert [w for w in studio.active.words if w["id"] == 1][0]["is_deleted"] is False


def test_open_response_has_no_paths(client, studio):
    pid = make_project(studio)
    text = client.post(f"/api/projects/{pid}/open").text
    assert str(studio.paths.media) not in text and str(studio.paths.media).replace("\\", "\\\\") not in text
    assert str(studio.paths.projects).replace("\\", "\\\\") not in text


def test_half_written_project_not_listed(client, studio):
    pid = make_project(studio)
    (studio.paths.projects / f"{pid}.scriptcut").unlink()
    assert client.get("/api/projects").json() == []


def test_active_project_endpoint(client, studio):
    assert client.get("/api/project").status_code == 404
    pid = make_project(studio)
    client.post(f"/api/projects/{pid}/open")
    assert client.get("/api/project").json()["project_id"] == pid


def test_project_if_open_returns_null_when_nothing_open(client):
    assert client.get("/api/project").status_code == 404
    r = client.get("/api/project?if_open=1")
    assert r.status_code == 200 and r.json() is None
