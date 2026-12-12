import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pytest

from scriptcut.engine.audio_mastering import FFMPEG_BIN
from scriptcut.engine.video_assembler import assemble_first_cut
from tests.media import vcodec

FFPROBE = str(Path(FFMPEG_BIN).with_name("ffprobe.exe"))
MEDIA_TEMP = Path(__import__("scriptcut.config", fromlist=["paths"]).paths().temp)  # never write test media to C:
FPS = 30000 / 1001
KEEPS = [{"start": 0.5, "end": 1.2}, {"start": 1.9, "end": 2.5}, {"start": 3.1, "end": 3.75}, {"start": 4.4, "end": 5.6}]


def test_relinked_single_camera_is_probed_instead_of_old_audio(tmp_path, monkeypatch):
    from scriptcut.engine import video_assembler

    camera = tmp_path / "original.mp4"
    audio = tmp_path / "travel.m4a"
    camera.touch()
    audio.touch()
    probed = []

    def record_probe(path):
        probed.append(path)
        return {"codec_name": "unknown"}  # Stop before invoking the encoder.

    monkeypatch.setattr(video_assembler, "_probe_source", record_probe)
    with pytest.raises(ValueError, match="No camera video stream"):
        assemble_first_cut(str(camera), str(tmp_path / "cut.mp4"), KEEPS, sources=[str(audio)])
    assert probed == [camera.resolve()]


def probe_duration(path, stream):
    out = subprocess.run([FFPROBE, "-v", "error", "-select_streams", stream, "-show_entries", "stream=duration",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    return float(json.loads(out)["streams"][0]["duration"])


@unittest.skipUnless(MEDIA_TEMP.is_dir(), "needs the ScriptCut temp folder")
class AssemblerJoinTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(dir=MEDIA_TEMP)
        cls.src = Path(cls.tmp.name) / "tone.mp4"
        subprocess.run([FFMPEG_BIN, "-v", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30000/1001:duration=6",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=6",
                        *vcodec(), "-pix_fmt", "yuv420p", "-g", "30", "-c:a", "aac", "-ac", "2",
                        str(cls.src)], check=True)
        cls.out = Path(cls.tmp.name) / "cut.mp4"
        assemble_first_cut(str(cls.src), str(cls.out), KEEPS, enhance_audio=True, is_source_audio_enhanced=True)
        pcm = subprocess.run([FFMPEG_BIN, "-v", "error", "-i", str(cls.out), "-vn", "-ac", "1", "-ar", "48000",
                              "-f", "f32le", "-"], capture_output=True, check=True).stdout
        cls.audio = np.frombuffer(pcm, np.float32)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_no_silent_dropout_at_joins(self):
        quiet = np.abs(self.audio[2400:-2400]) < 1e-3   # ignore the first/last 50 ms
        longest = run = 0
        for q in quiet:
            run = run + 1 if q else 0
            longest = max(longest, run)
        self.assertLess(longest / 48000, 0.006, f"silent run of {longest / 48:.1f} ms inside the cut")

    def test_length_matches_cut_list(self):
        expected = sum(round(k["end"] * FPS) - round(k["start"] * FPS) for k in KEEPS) / FPS
        v, a = probe_duration(self.out, "v:0"), probe_duration(self.out, "a:0")
        self.assertAlmostEqual(v, expected, delta=1.0 / FPS)
        self.assertAlmostEqual(a, expected, delta=0.025)
        self.assertAlmostEqual(v, a, delta=0.025)

    def test_multi_source_slicing_directly_from_original_clips(self):
        # Create two 3-second source clips
        src1 = Path(self.tmp.name) / "clip1.mp4"
        src2 = Path(self.tmp.name) / "clip2.mp4"
        subprocess.run([FFMPEG_BIN, "-v", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30000/1001:duration=3",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
                        *vcodec(), "-pix_fmt", "yuv420p", "-g", "30", "-c:a", "aac", "-ac", "2",
                        str(src1)], check=True)
        subprocess.run([FFMPEG_BIN, "-v", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30000/1001:duration=3",
                        "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=3",
                        *vcodec(), "-pix_fmt", "yuv420p", "-g", "30", "-c:a", "aac", "-ac", "2",
                        str(src2)], check=True)

        multi_out = Path(self.tmp.name) / "multi_cut.mp4"
        # Keeps: piece from clip 1 (0.5..1.5) and piece from clip 2 (3.5..4.5)
        keeps = [{"start": 0.5, "end": 1.5}, {"start": 3.5, "end": 4.5}]
        res = assemble_first_cut(
            input_video=str(src1),
            output_video=str(multi_out),
            keep_segments=keeps,
            enhance_audio=True,
            is_source_audio_enhanced=True,
            sources=[str(src1), str(src2)],
            clip_offsets=[0.0, 3.0],
        )
        self.assertTrue(multi_out.is_file())
        self.assertGreater(multi_out.stat().st_size, 1000)
        v_dur = probe_duration(multi_out, "v:0")
        expected_dur = 2.0
        self.assertAlmostEqual(v_dur, expected_dur, delta=0.1)


if __name__ == "__main__":
    unittest.main()
