import copy
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from tests.engine.legacy_server import server
from scriptcut.engine.audio_mastering import FFMPEG_BIN
from scriptcut.engine.companion_sync import (
    assemble_companion_video,
    build_timeline_cut_manifest,
    compute_synced_piece_plan,
    probe_media_specs,
)
from scriptcut.engine.drift_schema import DriftProjectModel
from scriptcut.engine.video_assembler import assemble_first_cut
from tests.media import vcodec

FFPROBE = str(Path(FFMPEG_BIN).with_name("ffprobe.exe"))
MEDIA_TEMP = Path(__import__("scriptcut.config", fromlist=["paths"]).paths().temp)


def _probe_stream(path: Path, select: str) -> dict:
    out = subprocess.run(
        [
            FFPROBE, "-v", "error",
            "-select_streams", select,
            "-show_entries", "stream=codec_name,width,height,r_frame_rate,nb_frames,duration",
            "-of", "json", str(path),
        ],
        capture_output=True, text=True, check=True,
    ).stdout
    streams = json.loads(out).get("streams") or []
    return streams[0] if streams else {}


def _build_project(folder: Path, duration: float = 12.0, fps: float = 30000 / 1001) -> DriftProjectModel:
    cam = folder / "cam.mp4"
    model = DriftProjectModel(
        str(cam),
        project_name="companion_test_proj",
        aspect_ratio="16:9",
        metadata={"duration": duration, "fps": fps, "width": 1920, "height": 1080},
    )
    model.set_transcript(
        [
            {"id": 1, "word": "Intro.", "start": 0.65, "end": 1.65, "confidence": 1.0, "is_deleted": False},
            {"id": 2, "word": "Retake", "start": 2.10, "end": 2.60, "confidence": 1.0, "is_deleted": True},
            {"id": 3, "word": "Middle", "start": 3.35, "end": 4.00, "confidence": 1.0, "is_deleted": False},
            {"id": 4, "word": "part.", "start": 4.05, "end": 4.85, "confidence": 1.0, "is_deleted": False},
            {"id": 5, "word": "Closing", "start": 6.55, "end": 7.10, "confidence": 1.0, "is_deleted": False},
            {"id": 6, "word": "thought.", "start": 7.15, "end": 7.60, "confidence": 1.0, "is_deleted": False},
            {"id": 7, "word": "Final", "start": 9.35, "end": 10.00, "confidence": 1.0, "is_deleted": False},
            {"id": 8, "word": "scene.", "start": 10.05, "end": 10.95, "confidence": 1.0, "is_deleted": False},
        ],
        [
            {"start": 1.85, "end": 3.25, "duration": 1.4, "is_deleted": True},
            {"start": 5.05, "end": 6.45, "duration": 1.4, "is_deleted": True},
            {"start": 7.80, "end": 9.25, "duration": 1.45, "is_deleted": True},
        ],
    )
    return model


class CompanionSchemaAndMathTests(unittest.TestCase):
    def test_drift_roundtrip_preserves_companion_without_readonly(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            model = _build_project(folder)
            screen_file = folder / "desktop_screen.mp4"
            screen_file.write_bytes(b"placeholder")

            model.companion_video_path = str(screen_file)
            model.companion_sync_offset_sec = 2.345
            model.companion_mute_audio = False
            model.companion_fps_mode = "preserve_screen"

            model.repack_caption_cues()
            drift_path = folder / "companion_roundtrip.drift"
            model.save_to_drift_file(str(drift_path))
            raw_doc = json.loads(drift_path.read_text(encoding="utf-8"))

            self.assertEqual(raw_doc["version"], 11)
            self.assertEqual(raw_doc["aiStudio"]["companionVideo"]["syncOffsetSec"], 2.345)
            self.assertEqual(raw_doc["aiStudio"]["companionVideo"]["muteAudio"], False)
            self.assertEqual(raw_doc["aiStudio"]["companionVideo"]["fpsMode"], "preserve_screen")
            self.assertEqual([t["type"] for t in raw_doc["tracks"]], ["Video", "Subtitle"])

            reloaded = DriftProjectModel.load_from_drift_file(str(drift_path))
            self.assertFalse(reloaded.read_only)
            self.assertEqual(reloaded.other_tracks, [])
            self.assertEqual(reloaded.companion_video_path, str(screen_file))
            self.assertAlmostEqual(reloaded.companion_sync_offset_sec, 2.345, places=5)
            self.assertFalse(reloaded.companion_mute_audio)
            self.assertEqual(reloaded.companion_fps_mode, "preserve_screen")

    def test_cumulative_deadline_plan_prevents_multi_cut_drift(self):
        # 25 cuts where camera is 29.97fps and screen is 60fps
        keeps = [{"start": i * 1.13 + 0.07, "end": i * 1.13 + 0.71} for i in range(25)]
        cam_true = 30000.0 / 1001.0
        cam_grid = round(cam_true, 3)

        # Match-camera mode: exact 1:1 integer frame equivalence
        plan_same = compute_synced_piece_plan(keeps, cam_grid, cam_true, cam_true, sync_offset_sec=0.0)
        self.assertEqual(len(plan_same), 25)
        for p in plan_same:
            self.assertEqual(p["out_frames"], p["camera_frames"])

        # Preserve-screen 60fps mode: cumulative drift across 25 cuts must be <= 0.5 frame (8.33 ms)
        plan_60 = compute_synced_piece_plan(keeps, cam_grid, cam_true, 60.0, sync_offset_sec=1.25)
        self.assertEqual(len(plan_60), 25)
        total_cam_dur = sum(p["camera_frames"] for p in plan_same) / cam_true
        total_scr_dur = sum(p["out_frames"] for p in plan_60) / 60.0
        self.assertLessEqual(abs(total_scr_dur - total_cam_dur), 0.5 / 60.0 + 1e-6)
        self.assertAlmostEqual(plan_60[0]["screen_start"], plan_60[0]["camera_start"] + 1.25, places=4)

    def test_cut_manifest_tracks_kept_removed_and_reordered_spans(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            model = _build_project(folder)
            model.companion_sync_offset_sec = -0.5

            # Sequential manifest
            m1 = build_timeline_cut_manifest(model)
            self.assertEqual(m1["schema"], "scriptcut_companion_timeline_v1")
            self.assertGreaterEqual(m1["summary"]["kept_segments_count"], 4)
            self.assertGreaterEqual(m1["summary"]["removed_intervals_count"], 2)
            for k in m1["kept_segments"]:
                self.assertAlmostEqual(k["screen_start_sec"], round(k["camera_start_sec"] - 0.5, 3), delta=0.002)
            for r in m1["removed_intervals"]:
                self.assertAlmostEqual(r["screen_start_sec"], round(r["camera_start_sec"] - 0.5, 3), delta=0.002)

            # Reordered sentence manifest
            model.move_words_span([7, 8], target_word_id=3, position="before")
            m2 = build_timeline_cut_manifest(model)
            self.assertTrue(m2["summary"]["is_reordered"])
            self.assertGreater(m2["kept_segments"][1]["camera_start_sec"], m2["kept_segments"][2]["camera_end_sec"])


@unittest.skipUnless(MEDIA_TEMP.is_dir(), "needs the ScriptCut temp folder")
class CompanionRenderE2ETests(unittest.TestCase):
    def test_vfr_static_tail_and_2997_camera_frame_lock(self):
        with tempfile.TemporaryDirectory(dir=MEDIA_TEMP) as tmp:
            p = Path(tmp)
            cam_src = p / "cam_2997.mp4"
            scr_vfr = p / "screen_vfr.mp4"
            cam_out = p / "cam_cut.mp4"
            scr_out = p / "scr_cut.mp4"

            # 12s 29.97fps Camera source
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30000/1001:duration=12",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=12",
                    *vcodec(), "-pix_fmt", "yuv420p", "-g", "30",
                    "-c:a", "aac", "-ac", "2",
                    str(cam_src),
                ],
                check=True,
            )

            # 12s VFR sparse-keyframe Screen source:
            # 0-3s Red, 3-6s Green, 6-9s Blue, 9-12s Yellow, one frame per block via select (mpdecimate is GPL-only) + single keyframe!
            # Wait: 1 packet per color block (0, 3, 6, 9s) with 12s audio track so last video frame holds across [9..12]!
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=red:s=640x360:r=1:d=3",
                    "-f", "lavfi", "-i", "color=c=green:s=640x360:r=1:d=3",
                    "-f", "lavfi", "-i", "color=c=blue:s=640x360:r=1:d=3",
                    "-f", "lavfi", "-i", "color=c=yellow:s=640x360:r=1:d=3",
                    "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:duration=12",
                    "-filter_complex", "[0:v][1:v][2:v][3:v]concat=n=4:v=1:a=0,select='not(mod(n\\,3))'[v]",
                    "-map", "[v]", "-map", "4:a", "-fps_mode", "vfr",
                    *vcodec(), "-g", "999", "-keyint_min", "999", "-sc_threshold", "0",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "2",
                    str(scr_vfr),
                ],
                check=True,
            )

            keeps = [
                {"start": 0.5, "end": 1.9},   # Red
                {"start": 3.4, "end": 4.9},   # Green
                {"start": 6.3, "end": 7.7},   # Blue
                {"start": 9.4, "end": 11.2},  # Yellow (after last VFR packet at t=9.0!)
            ]

            assemble_first_cut(
                str(cam_src), str(cam_out), keeps,
                enhance_audio=True, is_source_audio_enhanced=True,
            )
            res_scr = assemble_companion_video(
                companion_video=str(scr_vfr),
                output_video=str(scr_out),
                keep_segments=keeps,
                camera_video=str(cam_src),
                sync_offset_sec=0.0,
                mute_audio=True,
                fps_mode="match_camera",
            )

            cam_v = _probe_stream(cam_out, "v:0")
            scr_v = _probe_stream(scr_out, "v:0")
            scr_a = _probe_stream(scr_out, "a:0")

            self.assertEqual(scr_a, {}, "mute_audio=True must omit audio stream")
            self.assertEqual(int(scr_v["nb_frames"]), int(cam_v["nb_frames"]))
            self.assertEqual(scr_v["r_frame_rate"], "30000/1001")
            self.assertAlmostEqual(float(scr_v["duration"]), float(cam_v["duration"]), delta=1.0 / 29.97)
            self.assertEqual(res_scr["clips_count"], 4)

            # Decode raw RGB of every piece midpoint and verify exact color sequence: Red -> Green -> Blue -> Yellow
            raw = subprocess.run(
                [FFMPEG_BIN, "-v", "error", "-i", str(scr_out), "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                capture_output=True, check=True,
            ).stdout
            stride = 640 * 360 * 3
            total_frames = len(raw) // stride
            self.assertEqual(total_frames, int(scr_v["nb_frames"]))

            def rgb_at(frame_idx: int):
                off = frame_idx * stride
                return tuple(raw[off : off + 3])

            cursor = 0
            mids = []
            for piece in res_scr["pieces"]:
                mids.append(rgb_at(cursor + piece["out_frames"] // 2))
                cursor += piece["out_frames"]

            # Red (R>180, G<60, B<60), Green (G>90, R<60), Blue (B>180, R<60), Yellow (R>180, G>180, B<60)
            self.assertGreater(mids[0][0], 180)
            self.assertLess(mids[0][1], 60)
            self.assertGreater(mids[1][1], 90)
            self.assertLess(mids[1][0], 60)
            self.assertGreater(mids[2][2], 180)
            self.assertLess(mids[2][0], 60)
            self.assertGreater(mids[3][0], 180)
            self.assertGreater(mids[3][1], 180)
            self.assertLess(mids[3][2], 60)

    def test_60fps_preserve_offset_and_unmuted_audio_pad(self):
        with tempfile.TemporaryDirectory(dir=MEDIA_TEMP) as tmp:
            p = Path(tmp)
            cam_src = p / "cam_30.mp4"
            scr_60 = p / "scr_60.mp4"
            cam_out = p / "cam_out.mp4"
            scr_out = p / "scr_out.mp4"

            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=6",
                    "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000:duration=6",
                    *vcodec(), "-pix_fmt", "yuv420p", "-g", "30",
                    "-c:a", "aac", "-ac", "2", str(cam_src),
                ],
                check=True,
            )
            # Screen 60fps solid blue with 440Hz tone
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=blue:s=320x240:rate=60:duration=6",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=6",
                    *vcodec(), "-pix_fmt", "yuv420p", "-g", "60",
                    "-c:a", "aac", "-ac", "2", str(scr_60),
                ],
                check=True,
            )

            # Offset -0.5: screen started 0.5s AFTER camera -> [0.0..1.5] has 0.5s black+silence slate then 1.0s blue+tone
            keeps = [
                {"start": 0.0, "end": 1.5},
                {"start": 2.5, "end": 4.2},
            ]
            assemble_first_cut(
                str(cam_src), str(cam_out), keeps,
                enhance_audio=True, is_source_audio_enhanced=True,
            )
            res = assemble_companion_video(
                companion_video=str(scr_60),
                output_video=str(scr_out),
                keep_segments=keeps,
                camera_video=str(cam_src),
                sync_offset_sec=-0.5,
                mute_audio=False,
                fps_mode="preserve_screen",
            )

            cam_v = _probe_stream(cam_out, "v:0")
            scr_v = _probe_stream(scr_out, "v:0")
            scr_a = _probe_stream(scr_out, "a:0")
            self.assertTrue(res["audio_included"])
            self.assertNotEqual(scr_a, {})
            self.assertEqual(scr_v["r_frame_rate"], "60/1")
            self.assertAlmostEqual(float(scr_v["duration"]), float(cam_v["duration"]), delta=1.0 / 60.0 + 0.005)
            self.assertAlmostEqual(float(scr_a["duration"]), float(scr_v["duration"]), delta=0.03)

            # Verify first 0.4s is black/silent and after 0.6s is blue/audible
            raw = subprocess.run(
                [FFMPEG_BIN, "-v", "error", "-i", str(scr_out), "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                capture_output=True, check=True,
            ).stdout
            stride = 320 * 240 * 3
            self.assertLess(max(raw[0:3]), 20)         # frame 0 black slate
            self.assertGreater(raw[45 * stride + 2], 180)  # frame 45 (0.75s) blue screen

            pcm = subprocess.run(
                [FFMPEG_BIN, "-v", "error", "-i", str(scr_out), "-vn", "-ac", "1", "-ar", "48000", "-f", "f32le", "-"],
                capture_output=True, check=True,
            ).stdout
            samples = np.frombuffer(pcm, np.float32)
            # First 0.45s (21600 samples) lies inside the -0.5s pre-roll silence slate
            self.assertLess(np.max(np.abs(samples[:21600])), 0.005)
            # Active 440 Hz FFmpeg lavfi sine (default amplitude 0.125 -> expected RMS ~0.0884)
            self.assertGreater(np.sqrt(np.mean(samples[30000:60000] ** 2)), 0.05)


@unittest.skipUnless(MEDIA_TEMP.is_dir(), "needs the ScriptCut temp folder")
class CompanionApiTests(unittest.TestCase):
    def setUp(self):
        self.prev_project = server.CURRENT_PROJECT
        self.prev_file = server.CURRENT_DRIFT_FILE
        self.prev_rev = server.CURRENT_REVISION
        self.prev_undo = list(server.UNDO_STACK)
        self.prev_redo = list(server.REDO_STACK)
        self.created_input_files = []

    def tearDown(self):
        server.CURRENT_PROJECT = self.prev_project
        server.CURRENT_DRIFT_FILE = self.prev_file
        server.CURRENT_REVISION = self.prev_rev
        server.UNDO_STACK[:] = self.prev_undo
        server.REDO_STACK[:] = self.prev_redo
        for f in self.created_input_files:
            try:
                Path(f).unlink(missing_ok=True)
            except OSError:
                pass

    def test_attach_manifest_companion_export_and_combined_first_cut(self):
        with tempfile.TemporaryDirectory(dir=MEDIA_TEMP) as tmp:
            folder = Path(tmp)
            cam_src = folder / "api_cam.mp4"
            scr_src = folder / "api_scr.mp4"

            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=5",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=5",
                    *vcodec(), "-pix_fmt", "yuv420p", "-g", "30",
                    "-c:a", "aac", "-ac", "2", str(cam_src),
                ],
                check=True,
            )
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=green:s=320x240:rate=30:duration=5",
                    "-f", "lavfi", "-i", "sine=frequency=550:sample_rate=48000:duration=5",
                    *vcodec(), "-pix_fmt", "yuv420p", "-g", "30",
                    "-c:a", "aac", "-ac", "2", str(scr_src),
                ],
                check=True,
            )

            model = DriftProjectModel(
                str(cam_src),
                project_name="__companion_api_test__",
                aspect_ratio="16:9",
                metadata={"duration": 5.0, "fps": 30.0, "width": 320, "height": 240},
            )
            model.audio_enhanced = True
            model.set_transcript(
                [
                    {"id": 1, "word": "Hello", "start": 0.60, "end": 1.30, "confidence": 1.0, "is_deleted": False},
                    {"id": 2, "word": "um", "start": 1.70, "end": 2.20, "confidence": 1.0, "is_deleted": True},
                    {"id": 3, "word": "world.", "start": 2.90, "end": 3.80, "confidence": 1.0, "is_deleted": False},
                ],
                [{"start": 1.50, "end": 2.75, "duration": 1.25, "is_deleted": True}],
            )
            drift_file = folder / "__companion_api_test__.drift"
            model.save_to_drift_file(str(drift_file))

            server.CURRENT_PROJECT = model
            server.CURRENT_DRIFT_FILE = str(drift_file)
            server.CURRENT_REVISION = "rev-comp-1"
            server.UNDO_STACK.clear()
            server.REDO_STACK.clear()

            client = TestClient(server.app)

            # 1. Attach missing file -> 404
            missing_resp = client.post("/api/companion/attach", json={"path": str(folder / "nope.mp4")})
            self.assertEqual(missing_resp.status_code, 404)

            # 2. Attach real companion file -> 200
            ok_resp = client.post(
                "/api/companion/attach",
                json={"path": str(scr_src), "sync_offset_sec": 0.0, "mute_audio": True, "fps_mode": "match_camera"},
            )
            self.assertEqual(ok_resp.status_code, 200)
            payload = ok_resp.json()
            self.assertTrue(payload["companion_video"]["attached"])
            self.assertTrue(payload["companion_video"]["exists"])

            # 3. Export cut manifest -> kept & removed intervals JSON
            man_resp = client.get("/api/export_cut_manifest")
            self.assertEqual(man_resp.status_code, 200)
            man = man_resp.json()
            self.assertEqual(man["schema"], "scriptcut_companion_timeline_v1")
            self.assertGreater(len(man["kept_segments"]), 0)
            self.assertGreater(len(man["removed_intervals"]), 0)

            # 4. Export combined First Cut Camera + Companion Screen
            fc_resp = client.post("/api/export_first_cut?enhance_audio=false&include_companion=true")
            self.assertEqual(fc_resp.status_code, 200)
            fc = fc_resp.json()
            self.assertTrue(fc["companion_exported"])
            for k in ("file_path", "srt_path", "edl_path", "drift_path", "cuts_manifest_path", "companion_file_path"):
                if fc.get(k):
                    self.created_input_files.append(fc[k])
                    self.assertTrue(Path(fc[k]).is_file(), f"Missing output {k}: {fc[k]}")

            cam_probe = _probe_stream(Path(fc["file_path"]), "v:0")
            scr_probe = _probe_stream(Path(fc["companion_file_path"]), "v:0")
            self.assertEqual(int(cam_probe["nb_frames"]), int(scr_probe["nb_frames"]))

            # 5. Standalone companion export right after -> must auto-increment _SCREEN_v2 without overwriting v1!
            solo_resp = client.post("/api/companion/export", json={})
            self.assertEqual(solo_resp.status_code, 200)
            solo = solo_resp.json()
            for k in ("file_path", "cuts_manifest_path"):
                if solo.get(k):
                    self.created_input_files.append(solo[k])
            self.assertNotEqual(solo["file_path"], fc["companion_file_path"])
            self.assertTrue(Path(solo["file_path"]).is_file())

            # 6. Detach companion -> resets attached flag cleanly
            detach_resp = client.post("/api/companion/attach", json={"clear": True})
            self.assertEqual(detach_resp.status_code, 200)
            self.assertFalse(detach_resp.json()["companion_video"]["attached"])

            # 7. UI index & HTML element contract check
            ui_resp = client.get("/")
            self.assertEqual(ui_resp.status_code, 200)
            html = ui_resp.text
            for elem_id in (
                "btnDownloadAsCompanion",
                "btnDownloadCutManifest",
                "checkIncludeCompanion",
                "labelIncludeCompanionStatus",
                "btnOpenCompanionModal",
                "companionModal",
                "companionPathInput",
                "companionOffsetInput",
                "companionFpsModeSelect",
                "companionMuteAudioCheckbox",
                "exportModalManifestPath",
                "exportModalCompanionBox",
                "btnModalExportScreenNow",
            ):
                self.assertIn(f'id="{elem_id}"', html, f"Missing UI element id={elem_id}")


if __name__ == "__main__":
    unittest.main()
