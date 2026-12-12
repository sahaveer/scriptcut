import json
import unittest
import unittest.mock
import wave
from pathlib import Path

import numpy as np

from scriptcut.engine import audio_events as ae
from tests.media import vcodec

FIX = Path(__file__).resolve().parent / "fixtures" / "zoom"


def load_fixture(name):
    with wave.open(str(FIX / f"{name}.wav"), "rb") as w:
        samples = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
    words = json.loads((FIX / f"{name}.words.json").read_text(encoding="utf-8"))
    return samples, words


class AudioEventsTests(unittest.TestCase):
    def test_reanchor_moves_i_out_of_silence(self):
        samples, words = load_fixture("i_wish")
        db = ae.envelope_from_samples(samples)
        voice = ae.voice_regions_from_samples(samples, 16000, 0.0)
        moved = ae.reanchor_words(words, db, voice)
        i_word = next(w for w in words if w["word"] == "i")
        wish = next(w for w in words if w["word"] == "wish")
        self.assertIn(i_word["id"], moved)
        self.assertGreaterEqual(i_word["start"], 2.40)
        self.assertLessEqual(i_word["start"], 2.50)
        self.assertLessEqual(i_word["end"], wish["start"])
        self.assertGreaterEqual(wish["end"] - wish["start"], 0.04)

    def test_untranscribed_found_nov2(self):
        samples, words = load_fixture("nov2_imean")
        db = ae.envelope_from_samples(samples)
        voice = ae.voice_regions_from_samples(samples, 16000, 0.0)
        events = ae.find_events(db, voice, words, 0.0, len(samples) / 16000)
        hits = [e for e in events if e["kind"] == "untranscribed" and e["end"] > 2.78 and e["start"] < 5.18]
        self.assertTrue(hits, events)
        self.assertGreaterEqual(max(e["end"] - e["start"] for e in hits), 0.3)

    def test_breath_not_untranscribed(self):
        samples, words = load_fixture("i_wish")
        db = ae.envelope_from_samples(samples)
        voice = ae.voice_regions_from_samples(samples, 16000, 0.0)
        ae.reanchor_words(words, db, voice)
        events = ae.find_events(db, voice, words, 0.0, len(samples) / 16000)
        self.assertEqual([e for e in events if e["kind"] == "untranscribed"], [])

    def test_long_word_flagged(self):
        db = np.full(300, -10.0)
        words = [{"id": 7, "word": "shouldn't", "start": 0.5, "end": 1.5, "is_deleted": False}]
        events = ae.find_events(db, [(0.5, 1.5)], words, 0.0, 3.0)
        self.assertIn({"kind": "long_word", "start": 0.5, "end": 1.5, "word_id": 7}, events)

    def test_quietest_point_respects_bounds(self):
        db = np.full(200, -10.0)
        db[20] = -60.0   # global minimum at 0.20 s, outside the bounds
        db[105] = -30.0  # quietest inside [1.00, 1.20]; frame 105 spans 1.05-1.07 s, centre 1.06
        self.assertAlmostEqual(ae.quietest_point(db, 1.1, 0.12, lo=1.0, hi=1.2), 1.06, places=2)
        self.assertEqual(ae.quietest_point(db, 1.1, 0.12, lo=1.5, hi=1.4), 1.1)


class ReanchorSafetyTests(unittest.TestCase):
    def test_reanchor_keeps_loud_word_silero_missed(self):
        db = np.full(500, -60.0, dtype=np.float32)
        db[100:112] = -20.0          # "So." is loud at 1.00-1.12 s
        db[300:340] = -15.0          # "Today" at 3.00-3.40 s
        words = [{"id": 1, "word": "So.", "start": 1.0, "end": 1.12},
                 {"id": 2, "word": "Today", "start": 3.0, "end": 3.4}]
        moved = ae.reanchor_words(words, db, [(3.0, 3.4)])
        self.assertEqual(moved, [])
        self.assertEqual((words[0]["start"], words[1]["start"], words[1]["end"]), (1.0, 3.0, 3.4))

    def test_reanchor_caps_move_distance(self):
        db = np.full(600, -60.0, dtype=np.float32)
        db[400:440] = -15.0
        words = [{"id": 1, "word": "uh", "start": 0.5, "end": 0.6}]
        self.assertEqual(ae.reanchor_words(words, db, [(4.0, 4.4)]), [])
        self.assertEqual(words[0]["start"], 0.5)


MEDIA_TEMP = Path(__import__("scriptcut.config", fromlist=["paths"]).paths().temp)


@unittest.skipUnless(MEDIA_TEMP.is_dir(), "needs the ScriptCut temp folder")
class TimestampFaithfulDecodeTests(unittest.TestCase):
    """Multi-clip RAWs: each camera clip's audio is a bit shorter than its video, so the joined audio
    has timestamp gaps. Decoders must honour them, or word times drift early in later clips."""

    @classmethod
    def setUpClass(cls):
        import subprocess, tempfile
        from scriptcut.engine.audio_mastering import FFMPEG_BIN
        cls.tmp = tempfile.TemporaryDirectory(dir=MEDIA_TEMP)
        d = Path(cls.tmp.name)
        for name, freq in (("a", 300), ("b", 900)):
            subprocess.run([FFMPEG_BIN, "-v", "error", "-y",
                            "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=30:duration=2",
                            "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration=1.95",
                            *vcodec(), "-pix_fmt", "yuv420p", "-c:a", "aac", str(d / f"{name}.mp4")], check=True)
        (d / "list.txt").write_text(f"file '{(d / 'a.mp4').as_posix()}'\nfile '{(d / 'b.mp4').as_posix()}'\n")
        cls.joined = d / "joined.mp4"
        subprocess.run([FFMPEG_BIN, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(d / "list.txt"),
                        "-c", "copy", str(cls.joined)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_decode_honours_timestamp_gaps(self):
        samples = ae.decode_samples(str(self.joined))
        # Clip b's tone (900 Hz) must start at 2.0 s (its picture time), not at 1.95 s.
        t = np.arange(len(samples)) / 16000.0
        win = int(0.01 * 16000)
        zc = [np.mean(np.abs(np.diff(np.sign(samples[i:i + win])))) for i in range(0, len(samples) - win, win)]
        onset = next(i * 0.01 for i, z in enumerate(zc) if z > 0.2)  # sign-change rate: 300 Hz ~0.075, 900 Hz ~0.225 at 16 kHz
        self.assertGreaterEqual(onset, 1.995)   # sample-concatenated decoding puts it at ~1.97 s

    def test_transcriber_extract_audio_honours_gaps(self):
        import tempfile, wave
        from scriptcut.engine.transcriber import AudioTranscriber
        with tempfile.TemporaryDirectory(dir=MEDIA_TEMP) as d:
            out = Path(d) / "x.wav"
            AudioTranscriber.extract_audio(str(self.joined), str(out))
            with wave.open(str(out), "rb") as w:
                s = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
            win = 160
            zc = [np.mean(np.abs(np.diff(np.sign(s[i:i + win])))) for i in range(0, len(s) - win, win)]
            onset = next(i * 0.01 for i, z in enumerate(zc) if z > 0.2)
            self.assertGreaterEqual(onset, 1.995)   # clip b's tone sits at its picture time (2.0 s)


class VoiceCacheTests(unittest.TestCase):
    def test_full_voice_regions_cached(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            media = Path(tmp) / "i_wish.wav"
            media.write_bytes((FIX / "i_wish.wav").read_bytes())
            cache = Path(tmp) / "p.voice.json"
            ae._VOICE.clear()
            regions = ae.full_voice_regions(str(media), cache, background=False)
            self.assertTrue(regions and regions[0][0] > 2.3)
            self.assertTrue(cache.is_file())
            ae._VOICE.clear()
            with unittest.mock.patch.object(ae, "voice_regions_from_samples", side_effect=AssertionError("recomputed")):
                self.assertEqual(ae.full_voice_regions(str(media), cache, background=False), regions)


if __name__ == "__main__":
    unittest.main()
