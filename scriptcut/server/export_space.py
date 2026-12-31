"""How much room an export needs on its drive, checked before it starts."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

MARGIN = 1.15                      # the encoder may go over the average bitrate
RESERVE = 500 * 1024 ** 2          # room left for Windows and ScriptCut
SOUND = 500_000                    # bytes per recorded second: temporary 48 kHz stereo WAVs
CLEAN_SOUND = 1_100_000            # Clean voice keeps more of them for a moment
_rates: Dict[tuple, Optional[float]] = {}


def readable(size: float) -> str:
    return f"{size / 1024 ** 3:.1f} GB" if size >= 1024 ** 3 else f"{max(0, round(size / 1024 ** 2))} MB"


def free_bytes(folder: Path) -> int:
    folder = Path(folder)
    return shutil.disk_usage(next(p for p in (folder, *folder.parents) if p.is_dir())).free


def _rate(source: Path, lossless: bool) -> Optional[float]:
    """Bytes per second of the finished picture (lossless: picture and sound). None when it can't be read."""
    from scriptcut.engine import lossless_master
    from scriptcut.engine.video_assembler import _probe_source
    try:
        stat = source.stat()
        key = (str(source), stat.st_size, stat.st_mtime_ns, lossless)
        if key not in _rates:
            if lossless:
                _rates[key] = lossless_master.bytes_per_second(source)
            else:
                spec = _probe_source(source)
                _rates[key] = spec["bit_rate"] / 8 if spec["codec_name"] != "unknown" else None
        return _rates[key]
    except Exception:
        return None


def needed_bytes(sources: List[Path], edited_sec: float, raw_sec: float, lossless=False, clean=False) -> Optional[int]:
    rates = [r for r in (_rate(Path(s), lossless) for s in dict.fromkeys(sources)) if r]
    if not rates or edited_sec <= 0:
        return None
    if lossless:
        return int(max(rates) * edited_sec * MARGIN + (raw_sec + edited_sec) * SOUND)
    # The pieces stay beside the joined file until the end.
    return int(max(rates) * edited_sec * 2 * MARGIN + raw_sec * (CLEAN_SOUND if clean else SOUND))


def check(folder: Path, need: Optional[int]) -> Dict[str, Any]:
    """fits is True when the need is unknown: an estimate that failed must not block an export."""
    free = free_bytes(folder)
    fits = need is None or free >= need + RESERVE
    drive = Path(folder).drive
    text = "" if need is None else f"About {readable(need)} needed, {readable(free)} free"
    if not fits:
        text = (f"Not enough space on drive {drive} {readable(free)} free, about {readable(need + RESERVE)} needed. "
                "Free some space, then export again.")
    return {"fits": fits, "free": free, "need": need, "message": text}
