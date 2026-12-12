import tempfile
import unittest
from pathlib import Path

from scriptcut.engine.drift_schema import DriftProjectModel
from scriptcut.engine.pacing_profiles import apply_pacing_profile

META = {"duration": 10.0, "fps": 30.0, "width": 1080, "height": 1920}


def make_model(folder: Path) -> DriftProjectModel:
    video = folder / "clip.mp4"
    video.write_bytes(b"")
    model = DriftProjectModel(str(video), project_name="t", aspect_ratio="9:16", metadata=META)
    model.set_transcript([
        {"id": 1, "word": "Hello", "start": 1.0, "end": 1.4, "confidence": 1.0, "is_deleted": False},
        {"id": 2, "word": "there.", "start": 2.5, "end": 2.9, "confidence": 1.0, "is_deleted": False},
        {"id": 3, "word": "Bye", "start": 4.0, "end": 4.3, "confidence": 1.0, "is_deleted": False},
    ], [])
    return model


class PacingPersistTests(unittest.TestCase):
    def test_pacing_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            model = make_model(folder)
            apply_pacing_profile(model, "tight")
            before = model.compute_keep_segments()
            path = folder / "p.drift"
            model.save_to_drift_file(str(path))
            loaded = DriftProjectModel.load_from_drift_file(str(path))
            self.assertEqual(loaded.lead_in_sec, 0.015)
            self.assertEqual(loaded.sentence_gap_sec, 0.0)
            self.assertEqual(loaded.intra_sentence_clamp_sec, 0.03)
            self.assertEqual(loaded.active_pacing_profile, "tight")
            self.assertEqual(loaded.compute_keep_segments(), before)


if __name__ == "__main__":
    unittest.main()
