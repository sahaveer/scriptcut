import copy
import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np

from scriptcut.engine import audio_events as ae
from scriptcut.engine.drift_schema import DriftProjectModel
from scriptcut.engine.pacing_profiles import apply_pacing_profile

FIX = Path(__file__).resolve().parent / "fixtures" / "zoom"
META = {"duration": 5.0, "fps": 30.0, "width": 2160, "height": 3840}
COMPANY, AND1, IMPROVE, AND2 = 433, 434, 435, 436


def company_model(folder: Path, envelope=True) -> DriftProjectModel:
    video = folder / "company.wav"
    video.write_bytes((FIX / "company.wav").read_bytes())
    words = json.loads((FIX / "company.words.json").read_text(encoding="utf-8"))
    words = [w for w in words if w["start"] >= 0]
    model = DriftProjectModel(str(video), project_name="c", aspect_ratio="9:16", metadata=META)
    model.set_transcript(words, [])
    apply_pacing_profile(model, "tight")
    for w in model.words:
        w["is_deleted"] = w["id"] in (AND1, IMPROVE)
    if envelope:
        with wave.open(str(FIX / "company.wav"), "rb") as f:
            s = np.frombuffer(f.readframes(f.getnframes()), np.int16).astype(np.float32) / 32768.0
        model.audio_envelope = ae.envelope_from_samples(s)
    else:
        model.audio_envelope, model._envelope_tried = None, False
    return model


def keep_around(keeps, t):
    return [k for k in keeps if k["start"] - 0.5 <= t <= k["end"] + 0.5]


class CutGeometryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def test_leadout_stops_at_deleted_word(self):
        keeps = company_model(self.folder).compute_keep_segments()
        before = [k for k in keeps if k["start"] < 1.5 < k["end"]][0]
        self.assertLessEqual(before["end"], 1.90 + 0.04)

    def test_leadin_never_starts_inside_deleted_word(self):
        keeps = company_model(self.folder).compute_keep_segments()
        after = [k for k in keeps if k["start"] > 2.0][0]
        self.assertGreaterEqual(after["start"], 3.10 - 0.001)

    def test_user_edge_overrides(self):
        model = company_model(self.folder)
        model.set_cut_edge(COMPANY, AND2, 1.94, 3.18)
        keeps = model.compute_keep_segments()
        self.assertIn(1.94, [k["end"] for k in keeps])
        self.assertIn(3.18, [k["start"] for k in keeps])
        apply_pacing_profile(model, "tutorial_explainer")
        for w in model.words:
            w["is_deleted"] = w["id"] in (AND1, IMPROVE)
        path = self.folder / "c.drift"
        model.save_to_drift_file(str(path))
        loaded = DriftProjectModel.load_from_drift_file(str(path))
        loaded.audio_envelope = model.audio_envelope
        keeps = loaded.compute_keep_segments()
        self.assertIn(1.94, [k["end"] for k in keeps])
        self.assertIn(3.18, [k["start"] for k in keeps])

    def test_prune_drops_edge_when_pair_breaks(self):
        model = company_model(self.folder)
        model.set_cut_edge(COMPANY, AND2, 1.94, 3.18)
        for w in model.words:
            if w["id"] == IMPROVE:
                w["is_deleted"] = False
        dropped = model.prune_cut_edges()
        self.assertEqual([(d["after_word_id"], d["before_word_id"]) for d in dropped], [(COMPANY, AND2)])
        self.assertEqual(model.cut_edges, [])

    def test_no_envelope_falls_back(self):
        model = company_model(self.folder, envelope=False)
        with patch("scriptcut.engine.drift_schema.load_envelope", return_value=None):
            keeps = model.compute_keep_segments()
        before = [k for k in keeps if k["start"] < 1.5 < k["end"]][0]
        after = [k for k in keeps if k["start"] > 2.0][0]
        # Without audio: clamp only. Lead-out stops at max(deleted start, end + 0.08) = 1.90.
        self.assertAlmostEqual(before["end"], 1.90, places=3)
        self.assertAlmostEqual(after["start"], 3.10, places=3)


def simple_model(folder: Path, words) -> DriftProjectModel:
    video = folder / "v.mp4"
    video.write_bytes(b"")
    model = DriftProjectModel(str(video), project_name="s", aspect_ratio="9:16", metadata=META)
    model.set_transcript(words, [])
    apply_pacing_profile(model, "tight")
    model.audio_envelope, model._envelope_tried = None, True
    return model


class HeadTailAndBoundsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.words = [
            {"id": 1, "word": "Um", "start": 0.40, "end": 0.70, "is_deleted": True},
            {"id": 2, "word": "Here", "start": 0.72, "end": 1.00, "is_deleted": False},
            {"id": 3, "word": "it.", "start": 1.20, "end": 1.50, "is_deleted": False},
            {"id": 4, "word": "Thank", "start": 1.55, "end": 1.80, "is_deleted": True},
            {"id": 5, "word": "you.", "start": 1.80, "end": 2.10, "is_deleted": True},
        ]
        self.model = simple_model(Path(self.tmp.name), self.words)

    def test_tail_cut_does_not_keep_deleted_word(self):
        keeps = self.model.compute_keep_segments()
        self.assertLessEqual(keeps[-1]["end"], max(1.55, 1.50 + 0.08) + 0.001)

    def test_head_and_tail_edges(self):
        self.model.set_cut_edge(None, 2, 0.0, 0.70)
        self.model.set_cut_edge(3, None, 1.53, 5.0)
        keeps = self.model.compute_keep_segments()
        self.assertEqual(keeps[0]["start"], 0.70)
        self.assertEqual(keeps[-1]["end"], 1.53)
        self.assertEqual(self.model.prune_cut_edges(), [])

    def test_edge_cannot_cut_into_kept_words(self):
        self.model.set_cut_edge(2, 3, 0.90, 1.25)       # inside [Here.start, it.end]: allowed
        with self.assertRaises(ValueError):
            self.model.set_cut_edge(2, 3, 1.05, 1.60)   # ends after "it." ends
        with self.assertRaises(ValueError):
            self.model.set_cut_edge(2, 3, 0.60, 1.10)   # starts before "Here" starts


if __name__ == "__main__":
    unittest.main()
