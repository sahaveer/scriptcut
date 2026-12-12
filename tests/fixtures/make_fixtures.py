"""Build synthetic test media (no real voices): Windows SAPI speech + FFmpeg test pattern.

Outputs (tests/fixtures/generated/, git-ignored):
  talk.wav / talk.mp3 / talk.mp4   a repeated take: "So today we will talk about." ... "So today we will talk about
                                   editing videos faster." ... (1080x1920 test pattern, length = audio length)
  other.mp4                        different sentences, same length (for the attach-mismatch test)
  silent.mp4                       video with no audio track
  talk_vfr.mp4                     variable-frame-rate copy of talk.mp4
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

if not __package__:  # run as a script: make the repo root importable
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.media import vcodec  # noqa: E402

OUT = Path(__file__).resolve().parent / "generated"

TALK = [
    ("So today we will talk about.", 1400),
    ("So today we will talk about editing videos faster.", 1100),
    ("First, cut the long pauses.", 900),
    ("Then keep only your best take.", 600),
]
OTHER = [
    ("The weather was sunny and warm.", 700),
    ("Birds were singing in the old park near the river.", 800),
    ("Everyone had a lovely picnic lunch.", 600),
]


def _ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if not found:
        raise RuntimeError("ffmpeg not on PATH (under pytest, SCRIPTCUT_TEST_FFMPEG_DIR adds it)")
    return found


def _speak(parts, wav: Path) -> None:
    lines = [
        "Add-Type -AssemblyName System.Speech",
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer",
        "$s.Rate = 0",
        "$p = New-Object System.Speech.Synthesis.PromptBuilder",
        "$p.AppendBreak([TimeSpan]::FromMilliseconds(500))",
    ]
    for text, pause_ms in parts:
        lines.append(f"$p.AppendText('{text}')")
        lines.append(f"$p.AppendBreak([TimeSpan]::FromMilliseconds({pause_ms}))")
    lines += [f"$s.SetOutputToWaveFile('{wav}')", "$s.Speak($p)", "$s.Dispose()"]
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", "; ".join(lines)], check=True)


def _duration(path: Path) -> float:
    probe = shutil.which("ffprobe")
    out = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return float(json.loads(out)["format"]["duration"])


def _run(*args) -> None:
    subprocess.run([_ffmpeg(), "-y", "-v", "error", *map(str, args)], check=True)


def build(force: bool = False) -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    marker = OUT / "done.json"
    if marker.is_file() and not force:
        return OUT
    talk_wav, other_wav = OUT / "talk.wav", OUT / "other_raw.wav"
    _speak(TALK, talk_wav)
    _speak(OTHER, other_wav)
    dur = _duration(talk_wav)
    vid = ["-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=30"]
    enc = [*vcodec(_ffmpeg(), q=31, crf=35), "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000", "-ac", "2", "-shortest", "-t", f"{dur:.3f}"]
    _run(*vid, "-i", talk_wav, *enc, OUT / "talk.mp4")
    _run("-i", talk_wav, "-c:a", "libmp3lame", "-b:a", "128k", OUT / "talk.mp3")
    _run(*vid, "-i", other_wav, "-af", "apad", "-c:v", "mpeg4", "-q:v", "8", "-c:a", "aac", "-ar", "48000",
         "-ac", "2", "-t", f"{dur:.3f}", OUT / "other.mp4")
    _run(*vid, "-c:v", "mpeg4", "-q:v", "8", "-t", "4", OUT / "silent.mp4")
    # Variable frame rate: drop every third frame, keep timestamps (passthrough).
    _run("-i", OUT / "talk.mp4", "-vf", r"select='not(eq(mod(n,3),2))'", "-fps_mode", "passthrough",
         "-c:v", "mpeg4", "-q:v", "8", "-c:a", "copy", OUT / "talk_vfr.mp4")
    marker.write_text(json.dumps({"talk_duration": dur}), encoding="utf-8")
    return OUT


if __name__ == "__main__":
    build(force="--force" in sys.argv)
    print(OUT)
