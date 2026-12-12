"""Companion-sync encodes fall back through the shared encoder chain, never to GPL libx265."""
import subprocess
import unittest
from unittest import mock

from scriptcut.engine import companion_sync, encoders


def _enc(name):
    return encoders.Encoder(name, tuple(encoders._ARGS[name]))


class CompanionEncoderFallbackTests(unittest.TestCase):
    def setUp(self):
        self.v_args = ["-c:v", "hevc_nvenc", "-preset", "p5", "-tune", "uhq", "-profile:v", "main",
                       "-pix_fmt", "yuv420p", "-cq", "16", "-tag:v", "hvc1", "-g", "30"]
        self.cmd = ["ffmpeg", "-y", "-i", "in.mp4", "-vf", "fps=30", *self.v_args, "out.mp4"]
        self.calls = []

    def _fake_run(self, failing):
        def run(cmd, check=False, **kwargs):
            self.calls.append(list(cmd))
            codec = cmd[cmd.index("-c:v") + 1]
            if codec in failing:
                raise subprocess.CalledProcessError(1, cmd)
            return subprocess.CompletedProcess(cmd, 0)
        return run

    def test_no_nvenc_uses_next_working_chain_encoder(self):
        chain = [_enc("hevc_qsv"), _enc("h264_mf")]
        with mock.patch.object(companion_sync.encoders, "fallbacks", return_value=chain), \
                mock.patch.object(companion_sync.subprocess, "run",
                                  side_effect=self._fake_run({"hevc_nvenc", "hevc_qsv"})):
            companion_sync._run_with_encoder_fallback(self.cmd, self.v_args, ["-cq", "16"], "yuv420p", "30")
        codecs = [c[c.index("-c:v") + 1] for c in self.calls]
        self.assertEqual(codecs, ["hevc_nvenc", "hevc_qsv", "h264_mf"])
        self.assertNotIn("libx265", " ".join(" ".join(c) for c in self.calls))
        last = self.calls[-1]
        self.assertEqual(last[:6], self.cmd[:6])
        self.assertEqual(last[-1], "out.mp4")
        self.assertEqual(last[last.index("-g") + 1], "30")

    def test_bitrate_is_carried_to_the_fallback(self):
        br = ["-b:v", "8000000", "-maxrate", "10000000", "-bufsize", "16000000"]
        with mock.patch.object(companion_sync.encoders, "fallbacks", return_value=[_enc("hevc_amf")]), \
                mock.patch.object(companion_sync.subprocess, "run",
                                  side_effect=self._fake_run({"hevc_nvenc"})):
            companion_sync._run_with_encoder_fallback(self.cmd, self.v_args, br, "yuv420p", "30")
        last = self.calls[-1]
        self.assertEqual(last[last.index("-b:v") + 1], "8000000")

    def test_every_encoder_failing_raises(self):
        with mock.patch.object(companion_sync.encoders, "fallbacks", return_value=[_enc("h264_mf")]), \
                mock.patch.object(companion_sync.subprocess, "run",
                                  side_effect=self._fake_run({"hevc_nvenc", "h264_mf"})):
            with self.assertRaises(subprocess.CalledProcessError):
                companion_sync._run_with_encoder_fallback(self.cmd, self.v_args, ["-cq", "16"], "yuv420p", "30")


if __name__ == "__main__":
    unittest.main()
