"""Run FFmpeg in the background of other work, and say how far it is."""
from __future__ import annotations

import subprocess
import tempfile
from typing import Callable, List

# Speech recognition goes first when both want the processor.
_BACKGROUND = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)


def run(cmd: List[str], seconds: float, report: Callable[[float], None]) -> None:
    """`cmd` starts with ffmpeg. Calls report(0..1). Raises CalledProcessError with FFmpeg's message."""
    with tempfile.TemporaryFile() as errors:
        proc = subprocess.Popen([cmd[0], "-progress", "pipe:1", "-nostats", *cmd[1:]], stdout=subprocess.PIPE,
                                stderr=errors, text=True, creationflags=_BACKGROUND)
        try:
            for line in proc.stdout:
                key, _, value = line.strip().partition("=")
                if key == "out_time_us" and value.isdigit() and seconds > 0:
                    report(min(1.0, int(value) / 1e6 / seconds))
        finally:
            proc.stdout.close()
            code = proc.wait()
        if code:
            errors.seek(0)
            raise subprocess.CalledProcessError(code, cmd, stderr=errors.read())
