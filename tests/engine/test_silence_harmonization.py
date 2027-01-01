import unittest
from fastapi.testclient import TestClient
from tests.engine.legacy_server import server
from scriptcut.engine.drift_schema import (
    DriftProjectModel,
    harmonize_words_with_acoustic_silences,
    get_merged_acoustic_silences
)

class SilenceHarmonizationTests(unittest.TestCase):
    def test_merged_acoustic_silences_bridges_micro_gaps(self):
        raw = [
            {"start": 25.11, "end": 29.70, "duration": 4.59, "kind": "silence"},
            {"start": 29.71, "end": 30.20, "duration": 0.49, "kind": "silence"}
        ]
        merged = get_merged_acoustic_silences(raw, bridge_gap=0.08)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["start"], 25.11)
        self.assertEqual(merged[0]["end"], 30.20)
        self.assertEqual(merged[0]["duration"], 5.09)

    def test_trailing_dead_air_snapped_from_word(self):
        words = [
            {"id": 1, "word": "and", "start": 25.14, "end": 30.40, "is_deleted": False},
            {"id": 2, "word": "I", "start": 30.40, "end": 30.74, "is_deleted": False}
        ]
        silences = [
            {"start": 25.20, "end": 30.20, "duration": 5.0, "kind": "silence"}
        ]
        harmonized = harmonize_words_with_acoustic_silences(words, silences)
        w1 = harmonized[0]
        self.assertLessEqual(w1["end"], 25.25)
        self.assertGreaterEqual(w1["end"], 25.18)
        self.assertGreaterEqual(w1["end"], w1["start"] + 0.04)

    def test_leading_dead_air_snapped_from_word(self):
        words = [
            {"id": 1, "word": "question", "start": 361.98, "end": 362.30, "is_deleted": False},
            {"id": 2, "word": "now", "start": 362.30, "end": 373.12, "is_deleted": False},
            {"id": 3, "word": "the", "start": 373.12, "end": 373.28, "is_deleted": False}
        ]
        silences = [
            {"start": 362.50, "end": 372.95, "duration": 10.45, "kind": "silence"}
        ]
        harmonized = harmonize_words_with_acoustic_silences(words, silences)
        w2 = harmonized[1]
        dur = round(w2["end"] - w2["start"], 2)
        self.assertLess(dur, 0.50)
        self.assertGreaterEqual(w2["start"], harmonized[0]["end"] - 1e-6)
        self.assertLessEqual(w2["end"], harmonized[2]["start"] + 1e-6)

    def test_ensure_speech_gap_silences_creates_pause_tokens(self):
        p = DriftProjectModel("dummy.mp4", metadata={"width": 1080, "height": 1920, "fps": 30, "duration": 60.0})
        words = [
            {"id": 1, "word": "First", "start": 1.0, "end": 1.4, "is_deleted": False},
            {"id": 2, "word": "Second", "start": 6.5, "end": 7.0, "is_deleted": False}
        ]
        p.words = words
        p.ensure_speech_gap_silences(min_gap=0.15)
        self.assertTrue(any(s["start"] == 1.4 and s["end"] == 6.5 for s in p.silences))
        pause = next(s for s in p.silences if s["start"] == 1.4)
        self.assertEqual(pause["duration"], 5.1)

    def test_chronological_monotonicity_guaranteed(self):
        words = [
            {"id": 1, "word": "A", "start": 1.0, "end": 2.5, "is_deleted": False},
            {"id": 2, "word": "B", "start": 2.0, "end": 3.0, "is_deleted": False}
        ]
        silences = [{"start": 2.2, "end": 2.8, "duration": 0.6, "kind": "silence"}]
        harmonized = harmonize_words_with_acoustic_silences(words, silences)
        for i in range(len(harmonized) - 1):
            self.assertLessEqual(harmonized[i]["end"], harmonized[i+1]["start"] + 1e-6)

    def test_api_harmonize_pauses_endpoint(self):
        client = TestClient(server.app)
        p = DriftProjectModel("dummy.mp4", metadata={"width": 1080, "height": 1920, "fps": 30, "duration": 60.0})
        p.words = [
            {"id": 1, "word": "One", "start": 1.0, "end": 1.5, "is_deleted": False},
            {"id": 2, "word": "Two", "start": 5.0, "end": 5.5, "is_deleted": False}
        ]
        server.CURRENT_PROJECT = p
        server.CURRENT_DRIFT_FILE = "dummy.drift"
        res = client.post("/api/harmonize_pauses")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data["success"])
        self.assertTrue(any(s["start"] == 1.5 and s["end"] == 5.0 for s in data["silences"]))

if __name__ == "__main__":
    unittest.main()


def test_evening_out_pauses_never_moves_trimmed_words():
    from scriptcut.engine.drift_schema import harmonize_words_with_acoustic_silences
    silences = [{"start": 1.0, "end": 2.0, "duration": 1.0}]

    def words(**locked):
        return [{"id": 1, "word": "hold", "start": 0.5, "end": 1.8, **locked},
                {"id": 2, "word": "on", "start": 2.1, "end": 2.4}]

    moved = harmonize_words_with_acoustic_silences(words(), silences)
    assert moved[0]["end"] == 1.02
    kept = harmonize_words_with_acoustic_silences(words(timing_locked=True), silences)
    assert (kept[0]["start"], kept[0]["end"]) == (0.5, 1.8)
