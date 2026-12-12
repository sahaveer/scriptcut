import os
import shutil
import tempfile
from pathlib import Path
import pytest

from scriptcut.engine.drift_schema import DriftProjectModel
from scriptcut.engine.media_relink import find_candidates_for_media, _extract_digits


def test_extract_digits():
    assert _extract_digits("IMG_4821.MOV") == {"4821"}
    assert _extract_digits("video_20261116_4821.mp4") == {"20261116", "4821"}
    assert _extract_digits("clip_a.mp4") == set()


def test_attach_renamed_video_from_browser(tmp_path, monkeypatch):
    import uuid
    from fastapi.testclient import TestClient
    import scriptcut.engine.audio_sync as audio_sync
    import scriptcut.engine.companion_sync as companion_sync
    import scriptcut.engine.drift_schema as schema
    from tests.engine.legacy_server import server

    audio = tmp_path / "travel-notes.mp3"
    audio.write_bytes(b"source audio")
    model = DriftProjectModel(
        video_path=str(audio),
        project_name="Travel",
        metadata={"duration": 10, "width": 1920, "height": 1080, "fps": 30},
    )
    model.input_project_dir = str(tmp_path / "input")
    model.words = [{"id": 1, "word": "Hello", "start": 0.2, "end": 0.5, "is_deleted": True}]
    model.caption_cues = []
    project_file = tmp_path / "travel.drift"
    model.save_to_drift_file(str(project_file), allow_overwrite=True)
    dirs = {name: tmp_path / name for name in ("root", "temp", "uploads", "projects")}
    for directory in dirs.values():
        directory.mkdir()
    monkeypatch.setattr(server, "CURRENT_PROJECT", model)
    monkeypatch.setattr(server, "CURRENT_DRIFT_FILE", str(project_file))
    monkeypatch.setattr(server, "CURRENT_REVISION", "travel-revision")
    monkeypatch.setattr(server, "UNDO_STACK", [])
    monkeypatch.setattr(server, "REDO_STACK", [])
    monkeypatch.setattr(server, "ATTACH_VIDEO_CHUNK_BYTES", 4)
    monkeypatch.setattr(server.storage, "ensure_directories", lambda: dirs)
    monkeypatch.setattr(server.storage, "directories", lambda: dirs)
    monkeypatch.setattr(server.proxy_manager, "ensure_proxy_background", lambda path: None)
    monkeypatch.setattr(server, "project_audio_events", lambda project: [])
    specs = {"codec_name": "h264", "has_audio": True, "duration": 10, "width": 1080, "height": 1920, "fps": 30}
    monkeypatch.setattr(companion_sync, "probe_media_specs", lambda path: specs)
    monkeypatch.setattr(schema, "probe_video", lambda path: specs)
    confidence = 0.1
    monkeypatch.setattr(audio_sync, "align_two_audio_tracks", lambda *args, **kwargs: {"confidence": confidence, "offset_sec": 0.01})
    client = TestClient(server.app)

    def send(upload_id, i, payload, token="travel-revision"):
        return client.post("/api/relink/upload_chunk", data={
            "upload_id": upload_id, "edit_token": token, "chunk_index": i,
            "total_chunks": 2, "filename": "IMG_9021.MOV",
        }, files={"chunk": ("chunk", payload, "application/octet-stream")})

    upload_id = uuid.uuid4().hex
    assert send(upload_id, 0, b"1234", token="older-revision").status_code == 409
    assert send(upload_id, 1, b"56").status_code == 409
    assert send(upload_id, 0, b"1234").json()["done"] is False
    assert send(upload_id, 1, b"56").status_code == 422
    assert server.CURRENT_PROJECT is model
    assert not list(dirs["temp"].iterdir())

    confidence = 0.98
    upload_id = uuid.uuid4().hex
    assert send(upload_id, 0, b"1234").json()["done"] is False
    response = send(upload_id, 1, b"56")
    assert response.status_code == 200, response.text
    state = response.json()
    assert state["done"] is True and state["can_attach_video"] is True
    assert state["audio_first"] is False
    assert state["words"][0]["is_deleted"] is True
    assert audio.read_bytes() == b"source audio"
    assert Path(state["media_path"]).name == "IMG_9021.MOV"
    assert client.get("/api/download_video").content == b"123456"
    linked = Path(state["media_path"])
    reloaded = DriftProjectModel.load_from_drift_file(str(project_file))
    monkeypatch.setattr(server, "CURRENT_PROJECT", reloaded)
    assert client.get("/api/session").json()["can_attach_video"] is True
    upload_id = uuid.uuid4().hex
    token = state["edit_token"]
    assert send(upload_id, 0, b"7890", token=token).json()["done"] is False
    response = send(upload_id, 1, b"ab", token=token)
    assert response.status_code == 200, response.text
    replacement = response.json()
    assert replacement["can_attach_video"] is True
    assert replacement["words"][0]["is_deleted"] is True
    assert linked.read_bytes() == b"123456"
    assert Path(replacement["media_path"]).read_bytes() == b"7890ab"


def test_find_candidates_scoring(tmp_path):
    # Create fake video files with mock probe in tmp_path
    f1 = tmp_path / "IMG_4821.MOV"
    f1.write_bytes(b"0" * 1024)
    f2 = tmp_path / "unrelated_long.mp4"
    f2.write_bytes(b"0" * 1024)

    # Test candidate matching logic with mock probe_media_specs
    import scriptcut.engine.media_relink as mr

    orig_probe = mr.probe_media_specs

    def mock_probe(path, use_cache=True):
        name = Path(path).name
        if "4821" in name:
            return {"duration": 120.05, "width": 2160, "height": 3840, "fps": 30.0, "size_mb": 500.0, "has_audio": True}
        return {"duration": 600.0, "width": 1920, "height": 1080, "fps": 30.0, "size_mb": 200.0, "has_audio": True}

    mr.probe_media_specs = mock_probe
    try:
        # Target: telegram video from iphone with 4821, duration 120.0s
        cands = find_candidates_for_media(
            target_filename="video_telegram_4821.mp4",
            target_duration=120.0,
            scan_dirs=[tmp_path],
            check_audio=False,
        )
        assert len(cands) == 1  # Only f1 should be within max_duration_diff
        best = cands[0]
        assert best["filename"] == "IMG_4821.MOV"
        assert best["is_recommended"] is True
        assert best["score"] >= 80.0
    finally:
        mr.probe_media_specs = orig_probe


def test_relink_media_preserves_edits(tmp_path):
    # Create a mock target media file
    raw_video = tmp_path / "IMG_4821.MOV"
    raw_video.write_bytes(b"0" * 1024)

    # Mock probe_video in drift_schema
    import scriptcut.engine.drift_schema as ds
    orig_probe = ds.probe_video

    def mock_probe_video(path):
        return {"duration": 125.5, "width": 2160, "height": 3840, "fps": 30.0}

    ds.probe_video = mock_probe_video
    try:
        # Initial project on proxy
        proxy_path = str(tmp_path / "proxy_360p.mp4")
        model = DriftProjectModel(
            video_path=proxy_path,
            project_name="RelinkTest",
            metadata={"duration": 125.0, "width": 640, "height": 360, "fps": 30.0},
        )
        model.set_transcript([
            {"id": 1, "start": 0.5, "end": 1.2, "word": "Hello", "is_deleted": False},
            {"id": 2, "start": 1.5, "end": 2.2, "word": "world", "is_deleted": True},
            {"id": 3, "start": 2.5, "end": 3.0, "word": "again", "is_deleted": False},
        ])
        model.move_words_span([3], 1, position="before")
        assert model.is_reordered() is True
        assert [w["id"] for w in model.ordered_words()] == [3, 1, 2]

        # Relink to raw_video
        res = model.relink_media(str(raw_video))
        assert res["success"] is True
        assert model.video_path == str(raw_video.resolve())
        assert model.width == 2160
        assert model.height == 3840
        assert model.raw_duration == 125.5

        # Verify edits, cuts, and reordering are 100% preserved
        assert len(model.words) == 3
        assert model.words[1]["is_deleted"] is True
        assert model.is_reordered() is True
        assert [w["id"] for w in model.ordered_words()] == [3, 1, 2]
    finally:
        ds.probe_video = orig_probe


def test_api_relink_flow(tmp_path):
    from fastapi.testclient import TestClient
    from tests.engine.legacy_server import server

    raw_file = tmp_path / "IMG_9999.MOV"
    raw_file.write_bytes(b"dummy")

    import scriptcut.engine.drift_schema as ds
    import scriptcut.engine.media_relink as mr

    orig_probe = ds.probe_video
    orig_probe_mr = mr.probe_media_specs

    ds.probe_video = lambda p: {"duration": 10.0, "width": 2160, "height": 3840, "fps": 30.0}
    mr.probe_media_specs = lambda p, use_cache=True: {"duration": 10.05, "width": 2160, "height": 3840, "fps": 30.0, "size_mb": 50.0, "has_audio": True}

    try:
        model = DriftProjectModel(
            video_path=str(tmp_path / "old_phone.mp4"),
            project_name="ApiRelinkTest",
            metadata={"duration": 10.0, "width": 640, "height": 360, "fps": 30.0},
        )
        server.CURRENT_PROJECT = model
        server.CURRENT_DRIFT_FILE = str(tmp_path / "test.drift")
        model.save_to_drift_file(server.CURRENT_DRIFT_FILE, allow_overwrite=True)

        client = TestClient(server.app)

        # Test candidates endpoint
        resp = client.get("/api/relink/candidates", params={"scan_dir": str(tmp_path)})
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["target"]["duration"] == 10.0
        assert len(data["candidates"]) >= 1
        assert data["candidates"][0]["filename"] == "IMG_9999.MOV"

        # Test apply relink endpoint
        resp_apply = client.post("/api/relink/apply", json={"new_path": str(raw_file)})
        assert resp_apply.status_code == 200
        apply_data = resp_apply.json()
        assert apply_data["success"] is True
        assert server.CURRENT_PROJECT.video_path == str(raw_file.resolve())
        assert server.CURRENT_PROJECT.width == 2160
    finally:
        ds.probe_video = orig_probe
        mr.probe_media_specs = orig_probe_mr
        server.CURRENT_PROJECT = None
        server.CURRENT_DRIFT_FILE = None


def test_upload_with_project_name_creates_input_folder_and_relinks(tmp_path):
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from tests.engine.legacy_server import server
    import scriptcut.engine.drift_schema as ds
    import scriptcut.engine.media_relink as mr

    fake_input_root = tmp_path / "input"
    fake_ws_root = tmp_path / "workspace"
    ws_dirs = {
        "root": fake_ws_root,
        "projects": fake_ws_root / "projects",
        "uploads": fake_ws_root / "uploads",
        "temp": fake_ws_root / "temp",
    }
    for d in ws_dirs.values():
        d.mkdir(parents=True, exist_ok=True)

    fake_transcript = {
        "words": [
            {"id": 1, "start": 0.5, "end": 1.0, "word": "Hello", "is_deleted": False, "confidence": 0.99},
            {"id": 2, "start": 1.1, "end": 1.6, "word": "world", "is_deleted": False, "confidence": 0.99},
        ],
        "silences": [],
    }

    orig_input_root = server.INPUT_ROOT
    orig_probe_ds = ds.probe_video
    orig_probe_mr = mr.probe_media_specs

    try:
        server.INPUT_ROOT = fake_input_root
        ds.probe_video = lambda p: {"duration": 15.0, "width": 2160, "height": 3840, "fps": 30.0}
        mr.probe_media_specs = lambda p, use_cache=True: {
            "duration": 15.02, "width": 2160, "height": 3840, "fps": 30.0, "size_mb": 420.0, "has_audio": True,
        }

        client = TestClient(server.app)

        with patch.object(server.storage, "ensure_directories", return_value=ws_dirs), \
             patch.object(server.storage, "directories", return_value=ws_dirs), \
             patch.object(server.storage, "remember_project"), \
             patch.object(server.proxy_manager, "ensure_proxy_background"), \
             patch.object(server.TRANSCRIBER, "transcribe", return_value=fake_transcript):

            # 1. Upload audio via /api/upload_chunk with a project name
            resp = client.post(
                "/api/upload_chunk",
                data={
                    "chunk_index": 0,
                    "total_chunks": 1,
                    "upload_id": "u123",
                    "filename": "voice_memo.mp3",
                    "project_name": "My Phone Vlog",
                    "aspect_ratio": "9:16",
                    "file_index": 0,
                    "total_files": 1,
                },
                files={"chunk": ("voice_memo.mp3", b"fake-mp3-bytes", "audio/mpeg")},
            )
            assert resp.status_code == 200, resp.text
            data = resp.json()
            assert data["success"] is True
            assert data["is_proxy"] is True  # Audio-only upload automatically flagged as proxy

            # Verify folder was created inside input/ and uploaded file lives inside it
            expected_input_dir = fake_input_root / "My_Phone_Vlog"
            assert expected_input_dir.is_dir()
            assert (expected_input_dir / "voice_memo.mp3").is_file()
            assert Path(data["media_path"]).resolve() == (expected_input_dir / "voice_memo.mp3").resolve()
            assert Path(data["input_project_dir"]).resolve() == expected_input_dir.resolve()

            # 2. Simulate PC step: drop 4K iPhone video into that project input folder
            raw_4k = expected_input_dir / "IMG_8842.MOV"
            raw_4k.write_bytes(b"fake-4k-video")

            # 3. Call /api/relink/candidates WITHOUT custom scan_dir -> should find IMG_8842.MOV automatically!
            cand_resp = client.get("/api/relink/candidates")
            assert cand_resp.status_code == 200, cand_resp.text
            cand_data = cand_resp.json()
            assert len(cand_data["candidates"]) >= 1
            best = cand_data["candidates"][0]
            assert best["filename"] == "IMG_8842.MOV"
            assert best["is_recommended"] is True
            assert best["score"] >= 85.0

            # 4. Also verify /api/upload with project_name creates input folder
            resp2 = client.post(
                "/api/upload",
                data={"project_name": "Direct Upload Test", "aspect_ratio": "16:9"},
                files={"file": ("clip1.mp4", b"fake-mp4", "video/mp4")},
            )
            assert resp2.status_code == 200, resp2.text
            expected_dir2 = fake_input_root / "Direct_Upload_Test"
            assert expected_dir2.is_dir()
            assert (expected_dir2 / "clip1.mp4").is_file()

            # 5. Verify GET /api/input_folders lists default + created subfolders
            folders_resp = client.get("/api/input_folders")
            assert folders_resp.status_code == 200
            f_data = folders_resp.json()
            assert f_data["default_folder"] == str(fake_input_root)
            folder_paths = [f["path"] for f in f_data["folders"]]
            assert str(expected_input_dir.resolve()) in folder_paths

            # 6. Verify custom base_folder on mobile upload_chunk + persistence + relink
            custom_base = tmp_path / "CustomShoots"
            resp3 = client.post(
                "/api/upload_chunk",
                data={
                    "chunk_index": 0,
                    "total_chunks": 1,
                    "upload_id": "u456",
                    "filename": "phone_audio.m4a",
                    "project_name": "Travel Episode",
                    "aspect_ratio": "9:16",
                    "file_index": 0,
                    "total_files": 1,
                    "base_folder": str(custom_base),
                },
                files={"chunk": ("phone_audio.m4a", b"fake-m4a", "audio/mp4")},
            )
            assert resp3.status_code == 200, resp3.text
            data3 = resp3.json()
            expected_custom_dir = custom_base / "Travel_Episode"
            assert expected_custom_dir.is_dir()
            assert (expected_custom_dir / "phone_audio.m4a").is_file()
            assert Path(data3["input_project_dir"]).resolve() == expected_custom_dir.resolve()
            assert server._is_video_path_authorized((expected_custom_dir / "phone_audio.m4a").resolve()) is True

            # Drop 4K video into custom folder and verify relink finds it automatically
            custom_4k = expected_custom_dir / "IMG_7777.MOV"
            custom_4k.write_bytes(b"fake-4k-custom")
            reloaded = ds.DriftProjectModel.load_from_drift_file(data3["drift_file"])
            assert Path(reloaded.input_project_dir).resolve() == expected_custom_dir.resolve()
            cand_resp3 = client.get("/api/relink/candidates")
            assert cand_resp3.status_code == 200
            assert cand_resp3.json()["candidates"][0]["filename"] == "IMG_7777.MOV"
    finally:
        server.INPUT_ROOT = orig_input_root
        ds.probe_video = orig_probe_ds
        mr.probe_media_specs = orig_probe_mr
        server.CURRENT_PROJECT = None
        server.CURRENT_DRIFT_FILE = None


