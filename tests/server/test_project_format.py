"""The .scriptcut project format: one file, migration from .drift + .json, shared caption state, sections."""
import json

import pytest

from scriptcut import project_format
from scriptcut.server.state import Conflict
from tests.server.ext_fixtures import Entry
from tests.server.helpers import (make_project, section_bytes, strip_volatile, write_broken_pairs,
                                  write_legacy_pair)


@pytest.fixture
def studio(app):
    return app.state.studio


def _doc(studio, pid):
    return json.loads((studio.paths.projects / f"{pid}.scriptcut").read_text("utf-8"))


# ---------------------------------------------------------------- file and round trip
def test_new_project_writes_scriptcut_file_only(studio):
    pid = make_project(studio)
    assert (studio.paths.projects / f"{pid}.scriptcut").is_file()
    assert not (studio.paths.projects / f"{pid}.drift").exists()
    assert not (studio.paths.projects / f"{pid}.json").exists()
    doc = _doc(studio, pid)
    assert doc["format"] == "scriptcut-project" and doc["version"] == 1
    assert list(doc) == ["format", "version", "revision", "meta", "media", "edit", "captions", "extensions"]
    assert set(doc["media"]) == {"media_id", "proxy_id", "kind", "aspect", "width", "height", "fps",
                                 "raw_duration", "assets"}
    assert set(doc["captions"]) == {"revision", "default_style", "cues", "emphasis_groups", "word_entries",
                                    "caption_words", "seam_word_ids", "layout"}
    assert doc["meta"]["name"] == "Test clip" and "media_id" not in doc["meta"]
    assert str(studio.paths.media) not in json.dumps(doc)  # no path to the main media


def test_round_trip_matches_drift_json(studio):          # model -> file -> model
    pid = make_project(studio); studio.open(pid)
    before = strip_volatile(studio.active.to_drift_json())
    studio.close(); studio.open(pid)
    assert strip_volatile(studio.active.to_drift_json()) == before


def test_round_trip_after_save_keeps_model_and_caption_fields(studio):
    pid = make_project(studio); studio.open(pid)
    rev = studio.commit(studio.revision, lambda m: m.cut_words([3], True))["revision"]

    def captions(m):
        m.caption_style_fields = {"font": "Inter", "colour": "#ffffff"}
        m.caption_word_entries = {"2": "pop"}
        m.caption_custom_styles = {"x": 1}
        m.caption_position_y = 0.7
    studio.commit(rev, captions)
    before = strip_volatile(studio.active.to_drift_json())
    fields = {f: getattr(studio.active, f) for f in ("caption_style_fields", "caption_word_entries",
                                                     "caption_transcript_words", "caption_seam_word_ids",
                                                     "caption_cues", "caption_emphasis_groups")}
    studio.close(); studio.open(pid)
    assert strip_volatile(studio.active.to_drift_json()) == before
    assert {f: getattr(studio.active, f) for f in fields} == fields


def test_document_round_trip_is_stable(studio):
    pid = make_project(studio); studio.open(pid)
    model, meta = studio.active, dict(studio.meta)
    media = studio.media_file(meta["media_id"])
    doc = project_format.to_document(model, meta, {"a": {"z": 1, "b": 2}}, {"lines": [1]}, "r" * 32)
    m2, meta2, sections, layout = project_format.from_document(json.loads(json.dumps(doc)), media)
    assert meta2 == meta and sections == {"a": {"z": 1, "b": 2}} and layout == {"lines": [1]}
    doc2 = project_format.to_document(m2, meta2, sections, layout, "r" * 32)
    assert doc2 == doc


# ---------------------------------------------------------------- migration
def test_drift_v11_pair_migrates_on_list_and_keeps_old_files(studio):
    pid = write_legacy_pair(studio)                     # uses DriftProjectModel.save_to_drift_file + meta json
    old = (studio.paths.projects / f"{pid}.drift").read_bytes()
    old_meta = (studio.paths.projects / f"{pid}.json").read_bytes()
    assert [p["id"] for p in studio.list_projects()] == [pid]
    assert (studio.paths.projects / f"{pid}.scriptcut").is_file()
    assert (studio.paths.projects / f"{pid}.drift").read_bytes() == old
    assert (studio.paths.projects / f"{pid}.json").read_bytes() == old_meta
    doc = _doc(studio, pid)
    assert doc["meta"]["name"] == "Old clip" and doc["meta"]["captions_enabled"] is True
    assert [w["word"] for w in doc["edit"]["words"]][:2] == ["So", "today"]
    body = studio.open(pid)
    assert body["captions"]["enabled"] is True and body["name"] == "Old clip"


def test_migrated_model_matches_drift_load(studio):
    from scriptcut.engine.drift_schema import DriftProjectModel
    pid = write_legacy_pair(studio)
    legacy = DriftProjectModel.load_from_drift_file(str(studio.paths.projects / f"{pid}.drift"))
    studio.open(pid)                                     # migrates on open too
    assert (studio.paths.projects / f"{pid}.scriptcut").is_file()
    for f in ("words", "silences", "caption_cues", "caption_style", "cut_edges", "timeline_order",
              "tail_padding_sec", "lead_in_sec", "active_pacing_profile", "width", "height", "fps"):
        assert getattr(studio.active, f) == getattr(legacy, f), f


def test_migration_skips_broken_pairs(studio):           # Review Focus 2
    drift_only, json_only, garbage = write_broken_pairs(studio)
    assert studio.list_projects() == []                  # no crash, nothing half-shown
    assert (studio.paths.projects / f"{garbage}.drift").read_bytes() == b"not json"
    assert not list(studio.paths.projects.glob("*.scriptcut"))
    assert (studio.paths.projects / f"{drift_only}.drift").is_file()
    assert (studio.paths.projects / f"{json_only}.json").is_file()


def test_migration_skips_pair_whose_media_is_gone(studio):
    import shutil
    pid = write_legacy_pair(studio)
    meta = json.loads((studio.paths.projects / f"{pid}.json").read_text("utf-8"))
    shutil.rmtree(studio.paths.media / meta["media_id"])
    assert studio.list_projects() == []
    assert not (studio.paths.projects / f"{pid}.scriptcut").exists()


def test_migrate_drift_pair_raises_migration_error(tmp_path):
    (tmp_path / "a.drift").write_bytes(b"not json")
    (tmp_path / "a.json").write_text("{}", encoding="utf-8")
    with pytest.raises(project_format.MigrationError):
        project_format.migrate_drift_pair(tmp_path / "a.drift", tmp_path / "a.json", tmp_path / "a.scriptcut")
    assert not (tmp_path / "a.scriptcut").exists()


def test_unreadable_scriptcut_is_left_out_and_unchanged(studio):
    good = make_project(studio)
    bad = studio.new_id()
    (studio.paths.projects / f"{bad}.scriptcut").write_bytes(b"{broken")
    newer = studio.new_id()
    (studio.paths.projects / f"{newer}.scriptcut").write_text(
        json.dumps({"format": "scriptcut-project", "version": 99}), encoding="utf-8")
    assert [p["id"] for p in studio.list_projects()] == [good]
    assert (studio.paths.projects / f"{bad}.scriptcut").read_bytes() == b"{broken"


# ---------------------------------------------------------------- atomic writes
def test_write_atomic_keeps_previous_as_bak(tmp_path):
    path = tmp_path / "p.scriptcut"
    project_format.write_atomic(path, {"n": 1})
    assert not (tmp_path / "p.scriptcut.bak").exists()
    project_format.write_atomic(path, {"n": "ü"})
    assert json.loads((tmp_path / "p.scriptcut.bak").read_text("utf-8")) == {"n": 1}
    assert json.loads(path.read_text("utf-8")) == {"n": "ü"}
    assert not list(tmp_path.glob("*.tmp"))


# ---------------------------------------------------------------- extension sections
def test_unknown_section_survives_edit_undo_reload(client, studio):   # Review Focus 1
    pid = make_project(studio, sections={"someext": {"blob": [1, {"x": "ü"}], "order": ["b", "a"]}})
    raw = section_bytes(studio, pid, "someext")
    p = client.post(f"/api/projects/{pid}/open").json()
    p = client.post("/api/edit/cut", json={"revision": p["revision"], "word_ids": [1], "cut": True}).json()
    assert section_bytes(studio, pid, "someext") == raw
    p = client.post("/api/undo", json={"revision": p["revision"]}).json()
    client.post(f"/api/projects/{pid}/open")
    assert section_bytes(studio, pid, "someext") == raw


def test_set_project_meta_keeps_sections(studio):
    pid = make_project(studio, sections={"someext": {"k": "ü"}})
    raw = section_bytes(studio, pid, "someext")
    studio.set_project_meta(pid, proxy_id="f" * 32)
    assert section_bytes(studio, pid, "someext") == raw
    assert _doc(studio, pid)["media"]["proxy_id"] == "f" * 32
    assert studio._read_meta(pid)["proxy_id"] == "f" * 32


def test_set_section_bumps_revision_without_undo(studio):
    pid = make_project(studio); studio.open(pid)
    rev = studio.revision
    body = studio.set_section(rev, "notes", {"text": "hi"})
    assert body["revision"] != rev and studio.revision == body["revision"]
    assert body["can_undo"] is False
    assert body["section_revisions"]["notes"] and len(body["section_revisions"]["notes"]) == 16
    assert studio.section("notes") == {"text": "hi"}
    copy_ = studio.section("notes"); copy_["text"] = "changed"
    assert studio.section("notes") == {"text": "hi"}      # deep copy
    assert _doc(studio, pid)["extensions"]["notes"] == {"text": "hi"}
    assert _doc(studio, pid)["revision"] == studio.revision
    with pytest.raises(Conflict):
        studio.set_section(rev, "notes", {"text": "stale"})
    assert studio.section("missing") == {}


def test_failed_save_keeps_revision_and_state(studio, monkeypatch):
    pid = make_project(studio); studio.open(pid)
    rev = studio.revision

    def broken(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(project_format, "write_atomic", broken)
    with pytest.raises(OSError):
        studio.commit(rev, lambda m: m.cut_words([1], True))
    with pytest.raises(OSError):
        studio.set_section(rev, "notes", {"a": 1})
    assert studio.revision == rev and studio.section("notes") == {}
    assert not [w for w in studio.active.words if w["id"] == 1][0]["is_deleted"]


# ---------------------------------------------------------------- caption revision and layout
def test_caption_revision_is_content_hash(studio):
    pid = make_project(studio); studio.open(pid)
    r0 = studio.caption_revision
    assert len(r0) == 16 and int(r0, 16) >= 0
    p = studio.commit(studio.revision, lambda m: m.update_word_text(2, "TODAY"))
    assert p["caption_revision"] != r0
    studio.undo(studio.revision)
    assert studio.caption_revision == r0


def test_response_carries_caption_doc(studio):
    pid = make_project(studio)
    body = studio.open(pid)
    assert body["caption_revision"] == studio.caption_revision
    assert body["section_revisions"] == {}
    doc = body["captions"]["doc"]
    assert "layout" not in doc and doc["revision"] == studio.caption_revision
    assert doc["cues"] == studio.active.caption_cues
    assert doc["default_style"]["preset"] == "bold_pop"


def test_caption_layout_rejected_for_old_revision(studio):
    pid = make_project(studio); studio.open(pid)
    r0, rev = studio.caption_revision, studio.revision
    studio.set_caption_layout(r0, {"cues": [{"lines": ["So today"]}]})
    assert studio.revision == rev                         # no revision bump
    assert studio.caption_layout()["cues"] == [{"lines": ["So today"]}]
    assert _doc(studio, pid)["captions"]["layout"]["caption_revision"] == r0
    studio.commit(studio.revision, lambda m: m.update_word_text(2, "TODAY"))
    with pytest.raises(Conflict):
        studio.set_caption_layout(r0, {"cues": []})
    assert studio.caption_layout() is None                # stale layout is never handed out
    studio.undo(studio.revision)
    assert studio.caption_layout()["cues"] == [{"lines": ["So today"]}]


# ---------------------------------------------------------------- section handlers
def test_section_handler_on_load_and_on_save_called(studio):
    calls = []

    def on_load(d):
        calls.append(("load", dict(d)))
        return {**d, "loaded": True}

    def on_save(d):
        calls.append(("save", dict(d)))
        return {k: v for k, v in d.items() if k != "loaded"}

    studio.register_section_handler("notes", on_load, on_save)
    pid = make_project(studio, sections={"notes": {"v": 1}, "other": {"x": 2}})
    studio.open(pid)
    assert calls == [("load", {"v": 1})]
    assert studio.section("notes") == {"v": 1, "loaded": True}
    studio.set_section(studio.revision, "notes", {"v": 2, "loaded": True})
    assert calls[-1] == ("save", {"v": 2, "loaded": True})
    assert _doc(studio, pid)["extensions"] == {"notes": {"v": 2}, "other": {"x": 2}}


def test_broken_section_handler_never_loses_data(studio):
    def boom(d):
        raise RuntimeError("bad extension")
    studio.register_section_handler("notes", boom, boom)
    pid = make_project(studio, sections={"notes": {"v": 1}})
    studio.open(pid)
    assert studio.section("notes") == {"v": 1}
    studio.commit(studio.revision, lambda m: m.cut_words([1], True))
    assert _doc(studio, pid)["extensions"]["notes"] == {"v": 1}


def test_extension_section_handler_reaches_core_state(make_app_with):
    def register(host):
        host.add_section_handler("notes", lambda d: {**d, "seen": True}, lambda d: d)
    c = make_app_with([Entry("withnotes", register)])
    studio = c.app.state.studio
    pid = make_project(studio, sections={"notes": {"v": 1}})
    c.post(f"/api/projects/{pid}/open")
    assert studio.section("notes") == {"v": 1, "seen": True}


# ---------------------------------------------------------------- delete, cleanup, srt
def test_delete_moves_scriptcut_file_to_trash(client, studio):
    pid = make_project(studio)
    client.post(f"/api/projects/{pid}/open")
    studio.commit(studio.revision, lambda m: m.cut_words([1], True))   # leaves a .bak too
    assert client.delete(f"/api/projects/{pid}").status_code == 200
    assert not list(studio.paths.projects.glob(f"{pid}.*"))
    trash = studio.paths.temp / "trash" / pid
    assert (trash / f"{pid}.scriptcut").is_file() and (trash / f"{pid}.scriptcut.bak").is_file()
    assert studio.active is None and client.get("/api/projects").json() == []


def test_delete_migrated_project_moves_old_pair_too(client, studio):
    pid = write_legacy_pair(studio)
    studio.list_projects()
    assert client.delete(f"/api/projects/{pid}").status_code == 200
    assert not list(studio.paths.projects.glob(f"{pid}.*"))
    assert client.get("/api/projects").json() == []


def test_start_cleanup_keeps_media_of_scriptcut_projects(paths):
    from scriptcut.server.app import create_app
    from tests.server.conftest import PORT, TOKEN
    first = create_app(paths, TOKEN, port=PORT)
    pid = make_project(first.state.studio)
    media_id = _doc(first.state.studio, pid)["media"]["media_id"]
    second = create_app(paths, TOKEN, port=PORT)          # runs the start-up cleanup again
    assert (paths.media / media_id).is_dir()
    assert [p["id"] for p in second.state.studio.list_projects()] == [pid]


def test_srt_of_closed_project(client, studio):
    pid = make_project(studio)
    r = client.get(f"/api/projects/{pid}/srt")
    assert r.status_code == 200 and "-->" in r.text


# ---------------------------------------------------------------- review fixes (round 1)
def test_pause_only_cut_changes_caption_revision_and_undo_restores(client, studio):
    pid = make_project(studio)
    body = client.post(f"/api/projects/{pid}/open").json()
    r0 = body["caption_revision"]
    cues = [dict(c) for c in studio.active.caption_cues]
    after = client.post("/api/edit/pause", json={"revision": body["revision"], "pause_index": 0, "cut": True}).json()
    assert studio.active.caption_cues == cues                 # same cue words and text
    assert after["caption_revision"] != r0                    # but they sit elsewhere in output time
    undone = client.post("/api/undo", json={"revision": after["revision"]}).json()
    assert undone["caption_revision"] == r0 == studio.caption_revision


def test_future_keys_and_assets_survive_open_edit_reopen(studio):
    pid = make_project(studio)
    path = studio.paths.projects / f"{pid}.scriptcut"
    asset_id = studio.new_id()
    doc = _doc(studio, pid)
    doc["future"] = {"k": ["ü", 1]}
    doc["media"]["assets"] = [{"media_id": asset_id, "kind": "image"}]
    doc["media"]["future_media"] = 7
    project_format.write_atomic(path, doc)
    studio.open(pid)
    studio.commit(studio.revision, lambda m: m.cut_words([1], True))
    studio.close(); studio.open(pid)
    studio.commit(studio.revision, lambda m: m.cut_words([2], True))
    after = _doc(studio, pid)
    assert after["future"] == {"k": ["ü", 1]}
    assert after["media"]["assets"] == [{"media_id": asset_id, "kind": "image"}]
    assert after["media"]["future_media"] == 7
    assert list(after)[:8] == ["format", "version", "revision", "meta", "media", "edit", "captions", "extensions"]


def test_start_cleanup_keeps_asset_media(paths):
    from scriptcut.server.app import create_app
    from tests.server.conftest import PORT, TOKEN
    studio = create_app(paths, TOKEN, port=PORT).state.studio
    pid = make_project(studio)
    asset_id = studio.new_id()
    (paths.media / asset_id).mkdir()
    (paths.media / asset_id / "logo.png").write_bytes(b"")
    path = paths.projects / f"{pid}.scriptcut"
    doc = json.loads(path.read_text("utf-8"))
    doc["media"]["assets"] = [{"media_id": asset_id}]
    project_format.write_atomic(path, doc)
    create_app(paths, TOKEN, port=PORT)                       # start-up cleanup
    assert (paths.media / asset_id / "logo.png").is_file()


def test_failed_migration_not_retried_until_a_file_changes(studio, monkeypatch):
    import os
    _, _, garbage = write_broken_pairs(studio)
    calls = []
    real = project_format.migrate_drift_pair

    def counting(drift, *a, **k):
        calls.append(drift.stem)
        return real(drift, *a, **k)
    monkeypatch.setattr(project_format, "migrate_drift_pair", counting)
    studio.list_projects(); studio.list_projects()
    assert calls.count(garbage) == 1
    drift = studio.paths.projects / f"{garbage}.drift"
    st = drift.stat()
    os.utime(drift, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    studio.list_projects()
    assert calls.count(garbage) == 2
    assert drift.read_bytes() == b"not json"


@pytest.mark.parametrize("bad", ["", "Notes", "1abc", "a", "a-b", "x" * 33, "../x", 5])
def test_set_section_rejects_bad_extension_ids(studio, bad):
    pid = make_project(studio); studio.open(pid)
    rev = studio.revision
    with pytest.raises(ValueError):
        studio.set_section(rev, bad, {"a": 1})
    assert studio.revision == rev and "extensions" in _doc(studio, pid)
    assert _doc(studio, pid)["extensions"] == {}


def test_repack_preserves_only_matching_caption_edits(studio):
    studio.open(make_project(studio))

    def customize(model):
        first = model.caption_cues[0]
        first.update(text="Edited text", text_override=True, line_breaks=[1], style_fields={"size": 42})
        first["words"][0]["style_fields"] = {"weight": 700}

    studio.commit(studio.revision, customize)
    studio.commit(studio.revision, lambda model: model.cut_words([8]))
    first = studio.active.caption_cues[0]
    assert first["text"] == "Edited text" and first["line_breaks"] == [1]
    assert first["style_fields"] == {"size": 42}
    studio.commit(studio.revision, lambda model: model.update_word_text(2, "tomorrow"))
    first = studio.active.caption_cues[0]
    assert "tomorrow" in first["text"].lower() and not first.get("text_override")
    assert "line_breaks" not in first
    assert first["words"][0]["style_fields"] == {"weight": 700}
