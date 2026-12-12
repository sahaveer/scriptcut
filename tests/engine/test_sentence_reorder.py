import copy
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from tests.engine.legacy_server import server
from scriptcut.engine.audio_mastering import FFMPEG_BIN
from scriptcut.engine.caption_styler import generate_canonical_ass, map_source_to_timeline, pack_words_into_cues
from scriptcut.engine.drift_schema import DriftProjectModel
from scriptcut.engine.video_assembler import assemble_first_cut
from tests.media import vcodec

MEDIA_TEMP = Path(__import__("scriptcut.config", fromlist=["paths"]).paths().temp)  # never write test media to C:
META = {"duration": 10.0, "fps": 30.0, "width": 1080, "height": 1920}


def build_three_sentence_project(folder: Path) -> DriftProjectModel:
    video = folder / "clip.mp4"
    video.write_bytes(b"")
    model = DriftProjectModel(str(video), project_name="reorder_test", aspect_ratio="9:16", metadata=META)
    # Chronological sentences separated by wide pauses so boundaries stay well separated
    words = [
        {"id": 1, "word": "First", "start": 0.60, "end": 1.10, "confidence": 1.0, "is_deleted": False},
        {"id": 2, "word": "sentence.", "start": 1.15, "end": 1.70, "confidence": 1.0, "is_deleted": False},
        {"id": 3, "word": "Second", "start": 3.40, "end": 3.90, "confidence": 1.0, "is_deleted": False},
        {"id": 4, "word": "sentence.", "start": 3.95, "end": 4.50, "confidence": 1.0, "is_deleted": False},
        {"id": 5, "word": "Third", "start": 6.40, "end": 6.90, "confidence": 1.0, "is_deleted": False},
        {"id": 6, "word": "sentence.", "start": 6.95, "end": 7.50, "confidence": 1.0, "is_deleted": False},
    ]
    model.set_transcript(words, [])
    return model


class SentenceReorderModelTests(unittest.TestCase):
    def test_move_backward_forward_and_collapse_to_chronological(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = build_three_sentence_project(Path(tmp))
            self.assertFalse(model.is_reordered())
            self.assertEqual([w["id"] for w in model.ordered_words()], [1, 2, 3, 4, 5, 6])

            # Move Sentence 3 ([5, 6]) before Sentence 2 ([3])
            info = model.move_words_span([5, 6], target_word_id=3, position="before")
            self.assertTrue(info["is_reordered"])
            self.assertEqual(info["block_count"], 3)
            self.assertEqual([w["id"] for w in model.ordered_words()], [1, 2, 5, 6, 3, 4])
            self.assertEqual(model.timeline_order, [1, 2, 5, 6, 3, 4])

            keeps = model.compute_keep_segments()
            self.assertEqual(len(keeps), 3)
            # S1 (~0.6..1.7), S3 (~6.4..7.5), S2 (~3.4..4.5)
            self.assertLess(keeps[0]["end"], keeps[1]["start"])   # S1 -> S3 goes forward
            self.assertGreater(keeps[1]["start"], keeps[2]["end"])  # S3 -> S2 jumps backward!

            # Every kept segment must remain inside its neighboring source word boundary (no bleed!)
            self.assertLessEqual(keeps[0]["end"], 3.40)   # S1 never bleeds into S2
            self.assertGreaterEqual(keeps[1]["start"], 4.50)  # S3 never bleeds into S2 tail
            self.assertGreaterEqual(keeps[2]["start"], 1.70)  # S2 never bleeds into S1
            self.assertLessEqual(keeps[2]["end"], 6.40)   # S2 never bleeds into S3

            # Moving S3 back after word 4 restores exact chronological order and collapses timeline_order to []
            info2 = model.move_words_span([5, 6], target_word_id=4, position="after")
            self.assertFalse(info2["is_reordered"])
            self.assertEqual(model.timeline_order, [])
            self.assertEqual(info2["block_count"], 1)

    def test_validation_rejects_non_contiguous_or_invalid_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = build_three_sentence_project(Path(tmp))
            with self.assertRaises(ValueError):
                model.move_words_span([1, 5], target_word_id=3, position="before")
            with self.assertRaises(ValueError):
                model.move_words_span([3, 4], target_word_id=3, position="before")
            with self.assertRaises(ValueError):
                model.move_words_span([], target_word_id=3, position="before")
            with self.assertRaises(ValueError):
                model.move_words_span([3, 4], target_word_id=1, position="middle")

    def test_reset_order_keeps_word_cuts_intact(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = build_three_sentence_project(Path(tmp))
            model.cut_words([3], True)  # Cut "Second"
            model.move_words_span([5, 6], target_word_id=1, position="before")
            self.assertTrue(model.is_reordered())
            model.reset_timeline_order()
            self.assertFalse(model.is_reordered())
            self.assertTrue(next(w for w in model.words if w["id"] == 3)["is_deleted"])

    def test_captions_srt_ass_edl_and_drift_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            model = build_three_sentence_project(folder)
            model.caption_style = "bold_pop"  # multi-word packing (new projects default to one_word_punch)
            model.move_words_span([5, 6], target_word_id=3, position="before")

            # Seam break prevents packing words from S1 + S3 + S2 into the same cue
            seams = model.get_seam_word_ids()
            self.assertIn(5, seams)
            self.assertIn(3, seams)
            cues = model.repack_caption_cues()
            self.assertEqual(len(cues), 3)
            self.assertIn("FIRST", cues[0]["text"].upper())
            self.assertIn("THIRD", cues[1]["text"].upper())
            self.assertIn("SECOND", cues[2]["text"].upper())

            # Non-monotonic map_source_to_timeline maps in S1 -> S3 -> S2 timeline time order
            keeps = model.compute_keep_segments()
            t_s1 = map_source_to_timeline(0.7, keeps)
            t_s3 = map_source_to_timeline(6.5, keeps)
            t_s2 = map_source_to_timeline(3.5, keeps)
            self.assertLess(t_s1, t_s3)
            self.assertLess(t_s3, t_s2)

            # SRT timestamps are strictly advancing in S1 -> S3 -> S2 order
            srt = model.export_srt_content()
            self.assertLess(srt.find("FIRST"), srt.find("THIRD"))
            self.assertLess(srt.find("THIRD"), srt.find("SECOND"))

            # Canonical ASS Dialogue events match rearranged S1 -> S3 -> S2 order
            ass_path = folder / "subs.ass"
            generate_canonical_ass(cues, keeps, str(ass_path), 1080, 1920, style_key="bold_pop")
            ass_text = ass_path.read_text(encoding="utf-8")
            self.assertLess(ass_text.find("FIRST"), ass_text.find("THIRD"))
            self.assertLess(ass_text.find("THIRD"), ass_text.find("SECOND"))

            # (EDL export is not part of the free core; that check was dropped.)

            # .drift JSON round-trip preserves timeline_order & keeps
            drift_path = folder / "proj.drift"
            model.save_to_drift_file(str(drift_path))
            reloaded = DriftProjectModel.load_from_drift_file(str(drift_path))
            self.assertTrue(reloaded.is_reordered())
            self.assertEqual(reloaded.timeline_order, [1, 2, 5, 6, 3, 4])
            self.assertEqual(reloaded.compute_keep_segments(), keeps)

            # (Scene fingerprint and Zoom re-transcribe checks dropped: those modules are not in the free core.)


class SentenceReorderApiTests(unittest.TestCase):
    def setUp(self):
        self.prev_project = server.CURRENT_PROJECT
        self.prev_file = server.CURRENT_DRIFT_FILE
        self.prev_rev = server.CURRENT_REVISION
        self.prev_undo = list(server.UNDO_STACK)
        self.prev_redo = list(server.REDO_STACK)

    def tearDown(self):
        server.CURRENT_PROJECT = self.prev_project
        server.CURRENT_DRIFT_FILE = self.prev_file
        server.CURRENT_REVISION = self.prev_rev
        server.UNDO_STACK[:] = self.prev_undo
        server.REDO_STACK[:] = self.prev_redo

    def test_api_move_undo_redo_reset_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            model = build_three_sentence_project(folder)
            server.CURRENT_PROJECT = model
            server.CURRENT_DRIFT_FILE = str(folder / "api_test.drift")
            server.CURRENT_REVISION = "rev-test-1"
            server.UNDO_STACK.clear()
            server.REDO_STACK.clear()

            client = TestClient(server.app)

            def headers():
                return {"X-Studio-Revision": server.CURRENT_REVISION}

            # Invalid non-contiguous move returns 422
            bad = client.post("/api/move_words", json={"word_ids": [1, 5], "target_word_id": 3, "position": "before"}, headers=headers())
            self.assertEqual(bad.status_code, 422)

            # Valid move: S3 before S1 -> [5, 6, 1, 2, 3, 4]
            ok = client.post("/api/move_words", json={"word_ids": [5, 6], "target_word_id": 1, "position": "before"}, headers=headers())
            self.assertEqual(ok.status_code, 200)
            data = ok.json()
            self.assertTrue(data["is_reordered"])
            self.assertEqual(data["timeline_order"], [5, 6, 1, 2, 3, 4])
            self.assertTrue(data["can_undo"])
            self.assertGreater(len(data["keep_segments"]), 0)
            self.assertGreater(data["keep_segments"][0]["start"], data["keep_segments"][1]["end"])

            # Undo restores chronological order
            undone = client.post("/api/undo", headers=headers())
            self.assertEqual(undone.status_code, 200)
            self.assertFalse(undone.json()["is_reordered"])

            # Redo re-applies the move
            redone = client.post("/api/redo", headers=headers())
            self.assertEqual(redone.status_code, 200)
            self.assertTrue(redone.json()["is_reordered"])
            self.assertEqual(redone.json()["timeline_order"], [5, 6, 1, 2, 3, 4])

            # Reset restores chronological order
            reset = client.post("/api/reset_order", json={}, headers=headers())
            self.assertEqual(reset.status_code, 200)
            self.assertFalse(reset.json()["is_reordered"])


@unittest.skipUnless(MEDIA_TEMP.is_dir(), "needs the ScriptCut temp folder")
class SentenceReorderRenderE2ETests(unittest.TestCase):
    def test_ffmpeg_reordered_render_produces_exact_rearranged_audio_order(self):
        with tempfile.TemporaryDirectory(dir=MEDIA_TEMP) as tmp:
            folder = Path(tmp)
            src = folder / "three_tones.mp4"
            out = folder / "reordered.mp4"

            # Build 9s clip with 3 clearly separated frequency segments:
            # 0.5-2.5s = 440Hz (S1), 3.5-5.5s = 660Hz (S2), 6.5-8.5s = 880Hz (S3)
            filter_a = (
                "sine=frequency=440:sample_rate=48000:duration=2.0,adelay=500|500[a1];"
                "sine=frequency=660:sample_rate=48000:duration=2.0,adelay=3500|3500[a2];"
                "sine=frequency=880:sample_rate=48000:duration=2.0,adelay=6500|6500[a3];"
                "[a1][a2][a3]amix=inputs=3:duration=longest:normalize=0,apad=whole_dur=9.0[aout]"
            )
            subprocess.run(
                [
                    FFMPEG_BIN, "-v", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30000/1001:duration=9",
                    "-filter_complex", filter_a,
                    "-map", "0:v", "-map", "[aout]",
                    *vcodec(), "-pix_fmt", "yuv420p", "-g", "30",
                    "-c:a", "aac", "-ac", "2", "-t", "9.0",
                    str(src),
                ],
                check=True,
            )

            model = DriftProjectModel(
                str(src),
                project_name="tone_reorder",
                aspect_ratio="9:16",
                metadata={"duration": 9.0, "fps": 30000 / 1001, "width": 320, "height": 240},
            )
            model.set_transcript(
                [
                    {"id": 1, "word": "Low", "start": 0.65, "end": 1.40, "confidence": 1.0, "is_deleted": False},
                    {"id": 2, "word": "tone.", "start": 1.45, "end": 2.20, "confidence": 1.0, "is_deleted": False},
                    {"id": 3, "word": "Mid", "start": 3.65, "end": 4.40, "confidence": 1.0, "is_deleted": False},
                    {"id": 4, "word": "tone.", "start": 4.45, "end": 5.20, "confidence": 1.0, "is_deleted": False},
                    {"id": 5, "word": "High", "start": 6.65, "end": 7.40, "confidence": 1.0, "is_deleted": False},
                    {"id": 6, "word": "tone.", "start": 7.45, "end": 8.20, "confidence": 1.0, "is_deleted": False},
                ],
                [
                    {"start": 2.40, "end": 3.50, "duration": 1.1, "is_deleted": True},
                    {"start": 5.40, "end": 6.50, "duration": 1.1, "is_deleted": True},
                ],
            )
            model.cut_silences(0.4)

            # Rearrange timeline by cutting Sentence 3 (880 Hz) and moving it BETWEEN S1 (440 Hz) and S2 (660 Hz)
            model.move_words_span([5, 6], target_word_id=3, position="before")
            keeps = model.compute_keep_segments()
            self.assertEqual(len(keeps), 3)

            res = assemble_first_cut(
                str(src),
                str(out),
                keeps,
                enhance_audio=True,
                is_source_audio_enhanced=True,
            )
            self.assertTrue(out.is_file(), f"Expected rendered output {out}")
            self.assertEqual(res.get("clips_count"), 3)

            # Decode output audio and check dominant tone inside each segment window
            pcm = subprocess.run(
                [FFMPEG_BIN, "-v", "error", "-i", str(out), "-vn", "-ac", "1", "-ar", "48000", "-f", "f32le", "-"],
                capture_output=True,
                check=True,
            ).stdout
            samples = np.frombuffer(pcm, np.float32)

            def dominant_hz(seg_samples: np.ndarray) -> float:
                spec = np.abs(np.fft.rfft(seg_samples))
                freqs = np.fft.rfftfreq(len(seg_samples), d=1.0 / 48000.0)
                return float(freqs[int(np.argmax(spec))])

            offset = 0
            detected = []
            for k in keeps:
                n = int(round((k["end"] - k["start"]) * 48000))
                # Sample center 50% of each rendered segment to avoid boundary micro-fades
                seg = samples[offset + n // 4 : offset + (3 * n) // 4]
                offset += n
                detected.append(dominant_hz(seg))

            self.assertAlmostEqual(detected[0], 440.0, delta=15.0, msg=f"Expected ~440Hz first, got {detected}")
            self.assertAlmostEqual(detected[1], 880.0, delta=15.0, msg=f"Expected ~880Hz second, got {detected}")
            self.assertAlmostEqual(detected[2], 660.0, delta=15.0, msg=f"Expected ~660Hz third, got {detected}")


if __name__ == "__main__":
    unittest.main()
