"""Per-word boundary refinement (core/word_timing.py) and POST /api/refine_word_timing."""
import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np

from scriptcut.engine import audio_events as ae
from scriptcut.engine.word_timing import refine_word_boundaries

FIX = Path(__file__).resolve().parent / "fixtures" / "word_timing"
FLOOR, SPEECH, TAIL, DIP = -55.0, -20.0, -44.0, -34.0


def envelope(spans, total=3.0):
    """10 ms dB envelope: FLOOR everywhere, `level` inside each (start, end, level) span."""
    db = np.full(int(round(total / 0.01)), FLOOR, dtype=np.float32)
    for a, b, level in spans:
        db[int(round(a / 0.01)):int(round(b / 0.01))] = level
    return db


def word(i, text, start, end, **kw):
    return dict({"id": i, "word": text, "start": start, "end": end, "is_deleted": False}, **kw)


class RefineSyntheticTests(unittest.TestCase):
    def test_word_after_pause_starts_at_the_onset_not_at_the_previous_end(self):
        # "her" sounds 0.30-0.60, silence, "I" sounds 1.80-2.00; Whisper glued "I" to 0.60.
        db = envelope([(0.30, 0.60, SPEECH), (1.80, 2.00, SPEECH)])
        ws = [word(1, "her", 0.30, 0.55), word(2, "I", 0.55, 2.00)]
        refine_word_boundaries(ws, db)
        self.assertAlmostEqual(ws[1]["start"], 1.80, delta=0.02)
        self.assertAlmostEqual(ws[0]["end"], 0.60, delta=0.02)
        self.assertAlmostEqual(ws[1]["end"], 2.00, delta=0.02)

    def test_fricative_tail_kept_on_the_word_before_a_pause(self):
        # "backlash" voiced to 1.00, quiet "sh" to 1.25, then silence; Whisper ended it at 1.00.
        db = envelope([(0.40, 1.00, SPEECH), (1.00, 1.25, TAIL), (2.00, 2.40, SPEECH)])
        ws = [word(1, "backlash", 0.40, 1.00), word(2, "not", 2.00, 2.40)]
        refine_word_boundaries(ws, db)
        self.assertAlmostEqual(ws[0]["end"], 1.25, delta=0.02)
        self.assertAlmostEqual(ws[1]["start"], 2.00, delta=0.02)

    def test_tail_before_a_pause_inside_the_next_word_goes_to_the_previous_word(self):
        # "first" 0.30-0.80 incl. its "st" tail; "should" 1.10-1.40; Whisper split at 0.60.
        db = envelope([(0.30, 0.60, SPEECH), (0.60, 0.80, TAIL), (1.10, 1.40, SPEECH)])
        ws = [word(1, "first", 0.30, 0.60), word(2, "should", 0.60, 1.40)]
        refine_word_boundaries(ws, db)
        self.assertAlmostEqual(ws[0]["end"], 0.80, delta=0.02)
        self.assertAlmostEqual(ws[1]["start"], 1.10, delta=0.02)

    def test_join_between_touching_words_moves_to_the_dip(self):
        # "reboot myself": the t-closure dip at 1.05-1.10; Whisper put the join at 1.00.
        db = envelope([(0.40, 1.05, SPEECH), (1.05, 1.10, DIP), (1.10, 1.60, SPEECH)])
        ws = [word(1, "reboot", 0.40, 1.00), word(2, "myself", 1.00, 1.60)]
        refine_word_boundaries(ws, db)
        self.assertEqual(ws[0]["end"], ws[1]["start"])
        self.assertGreaterEqual(ws[1]["start"], 1.05)
        self.assertLessEqual(ws[1]["start"], 1.10)

    def test_locked_words_never_move_and_neighbours_stay_out(self):
        db = envelope([(0.30, 0.60, SPEECH), (1.80, 2.00, SPEECH)])
        ws = [word(1, "her", 0.30, 0.55), word(2, "I", 0.55, 2.00, timing_locked=True)]
        refine_word_boundaries(ws, db)
        self.assertEqual((ws[1]["start"], ws[1]["end"]), (0.55, 2.00))
        self.assertLessEqual(ws[0]["end"], 0.55)
        ws = [word(1, "her", 0.30, 0.55), word(2, "I", 0.55, 2.00)]
        refine_word_boundaries(ws, db, skip_ids={2})
        self.assertEqual((ws[1]["start"], ws[1]["end"]), (0.55, 2.00))

    def test_never_drops_reorders_or_overlaps_words(self):
        rng = np.random.default_rng(7)
        db = (rng.normal(-40, 12, 600)).astype(np.float32)
        t, ws = 0.0, []
        for i in range(40):
            d = float(rng.uniform(0.04, 0.5))
            ws.append(word(i + 1, f"w{i}", round(t, 3), round(t + d, 3), is_deleted=bool(i % 3 == 0)))
            t += d + float(rng.choice([0.0, 0.0, 0.2]))
        before = [(w["id"], w["word"], w["is_deleted"]) for w in ws]
        refine_word_boundaries(ws, db)
        self.assertEqual([(w["id"], w["word"], w["is_deleted"]) for w in ws], before)
        for a, b in zip(ws, ws[1:]):
            self.assertLessEqual(a["end"], b["start"] + 1e-9)
        for w in ws:
            self.assertGreaterEqual(w["end"] - w["start"], 0.04 - 1e-9)

    def test_no_audio_is_a_no_op(self):
        ws = [word(1, "a", 0.1, 0.2)]
        self.assertEqual(refine_word_boundaries(ws, None), [])
        self.assertEqual((ws[0]["start"], ws[0]["end"]), (0.1, 0.2))


class RefineRealAudioTests(unittest.TestCase):
    """DIWALI_DIYA_MIRZA 47.4-50.3 s: "first should such" after a long pause. Edges read off the
    waveform: first starts 1.34 ("f"), ends 1.88 ("st"); should starts 2.17 after a pause."""

    def test_first_should(self):
        with wave.open(str(FIX / "first_should.wav"), "rb") as w:
            samples = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
        ws = json.loads((FIX / "first_should.words.json").read_text(encoding="utf-8"))
        refine_word_boundaries(ws, ae.envelope_from_samples(samples))
        first, should = ws[0], ws[1]
        self.assertLessEqual(abs(first["start"] - 1.34), 0.10)  # faint "f" vs room-noise ripple
        self.assertLessEqual(abs(first["end"] - 1.88), 0.06)
        self.assertLessEqual(abs(should["start"] - 2.17), 0.06)


class RefineApiTests(unittest.TestCase):
    def setUp(self):
        from tests.engine.legacy_server import server
        from scriptcut.engine.drift_schema import DriftProjectModel
        from fastapi.testclient import TestClient
        self.server = server
        self.directory = tempfile.TemporaryDirectory(dir=server.BASE_DIR / "projects")
        self.addCleanup(self.directory.cleanup)
        folder = Path(self.directory.name)
        cfg = patch.object(server.storage, "CONFIG_FILE", folder / "workspace.json")
        cfg.start()
        self.addCleanup(cfg.stop)
        media = folder / "fs.wav"
        media.write_bytes((FIX / "first_should.wav").read_bytes())
        words = json.loads((FIX / "first_should.words.json").read_text(encoding="utf-8"))
        meta = {"duration": 2.9, "fps": 30.0, "width": 1080, "height": 1920}
        project = DriftProjectModel(str(media), project_name="fs", aspect_ratio="9:16", metadata=meta)
        project.set_transcript(words, [])
        project.words[2]["is_deleted"] = True
        self.file = folder / "fs.drift"
        project.save_to_drift_file(str(self.file))
        server.CURRENT_PROJECT, server.CURRENT_DRIFT_FILE = project, str(self.file)
        server.UNDO_STACK.clear(); server.REDO_STACK.clear()
        self.addCleanup(self.clear)
        self.client = TestClient(server.app)

    def clear(self):
        self.server.CURRENT_PROJECT = self.server.CURRENT_DRIFT_FILE = None

    def words(self):
        return {w["id"]: w for w in self.server.CURRENT_PROJECT.words}

    def test_refine_keeps_cuts_and_hand_nudged_words(self):
        r = self.client.post("/api/nudge_word_boundary", json={"word_id": 62, "edge": "end", "delta_frames": 1, "fps": 30})
        self.assertEqual(r.status_code, 200, r.text)
        such = dict(self.words()[62])
        self.assertTrue(such["timing_locked"])
        r = self.client.post("/api/refine_word_timing")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertGreaterEqual(r.json()["refine"]["moved"], 1)
        w = self.words()
        self.assertTrue(w[62]["is_deleted"])
        self.assertFalse(w[60]["is_deleted"] or w[61]["is_deleted"])
        self.assertEqual((w[62]["start"], w[62]["end"]), (such["start"], such["end"]))
        # word 61 touches the cut word 62, so it is protected: the creator's cut stays exactly where it was
        self.assertEqual(w[61]["start"], 1.68)
        self.assertTrue(self.file.with_name("fs_refine_timing_snapshot.drift").exists())
        saved = json.loads(self.file.read_text(encoding="utf-8"))["aiStudio"]["words"]
        self.assertTrue(next(x for x in saved if x["id"] == 62)["timing_locked"])
        r = self.client.post("/api/undo")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.words()[61]["start"], 1.68)


if __name__ == "__main__":
    unittest.main()
