"""Video codec arguments for generated test clips.

The LGPL FFmpeg that ScriptCut installs (and CI uses) has no libx264, so test clips use libx264
only when the FFmpeg on PATH has it, else FFmpeg's built-in mpeg4 encoder.
"""
from __future__ import annotations

import functools
import subprocess
from typing import List


@functools.lru_cache(maxsize=None)
def _has_libx264(ffmpeg: str) -> bool:
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True,
                             timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return any(line.split()[1:2] == ["libx264"] for line in out.splitlines())


def vcodec(ffmpeg: str = "ffmpeg", q: int = 6, crf: int = 30) -> List[str]:
    """`-c:v` plus quality arguments for a small test clip. `q` is the mpeg4 quantizer (2-31,
    higher = smaller file) and `crf` the libx264 one; they keep large fixtures under the server's
    upload part size."""
    if _has_libx264(ffmpeg):
        return ["-c:v", "libx264", "-preset", "ultrafast", "-crf", str(crf)]
    return ["-c:v", "mpeg4", "-q:v", str(q)]
