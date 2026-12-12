"""Pick a working video encoder without needing GPL encoders.

HEVC chain (export):  hevc_nvenc -> hevc_qsv -> hevc_amf -> h264_mf -> libx264 (only if present)
H.264 chain (preview): h264_nvenc -> h264_qsv -> h264_amf -> h264_mf -> libx264 (only if present)
Each candidate must pass a 1-frame test encode.
"""
from __future__ import annotations

import subprocess
import threading
from dataclasses import dataclass
from typing import Dict, List, Tuple

_ARGS = {
    "hevc_nvenc": ["-c:v", "hevc_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "23", "-tag:v", "hvc1"],
    "hevc_qsv": ["-c:v", "hevc_qsv", "-global_quality", "23", "-tag:v", "hvc1"],
    "hevc_amf": ["-c:v", "hevc_amf", "-quality", "quality", "-rc", "cqp", "-qp_i", "22", "-qp_p", "24",
                 "-tag:v", "hvc1"],
    "h264_nvenc": ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "23"],
    "h264_qsv": ["-c:v", "h264_qsv", "-global_quality", "23"],
    "h264_amf": ["-c:v", "h264_amf", "-quality", "balanced", "-rc", "cqp", "-qp_i", "22", "-qp_p", "24"],
    "h264_mf": ["-c:v", "h264_mf", "-rate_control", "quality", "-quality", "80", "-hw_encoding", "0"],
    "libx264": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"],
}
CHAINS = {
    "hevc": ["hevc_nvenc", "hevc_qsv", "hevc_amf", "h264_mf", "libx264"],
    "h264": ["h264_nvenc", "h264_qsv", "h264_amf", "h264_mf", "libx264"],
}


@dataclass(frozen=True)
class Encoder:
    name: str
    args: Tuple[str, ...]

    @property
    def is_hevc(self) -> bool:
        return self.name.startswith("hevc")


_cache: Dict[Tuple[str, str], Encoder] = {}
_lock = threading.Lock()


def available(ffmpeg: str) -> List[str]:
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True,
                             timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    names = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].startswith("V"):
            names.add(parts[1])
    return [n for n in _ARGS if n in names]


def video_args(enc: "Encoder", *, bitrate: int = 0, ten_bit: bool = False, gop: int = 30) -> List[str]:
    """The exact encoder arguments the export uses (and the test encode checks)."""
    name = enc.name
    pix = "p010le" if (ten_bit and enc.is_hevc and name != "h264_mf") else "yuv420p"
    args = ["-c:v", name]
    if name.endswith("_nvenc"):
        profile = ("main10" if pix == "p010le" else "main") if enc.is_hevc else "high"
        args += ["-preset", "p5", "-profile:v", profile]
    elif name == "h264_mf":
        args += ["-hw_encoding", "0"]
    args += ["-pix_fmt", pix]
    if bitrate > 0:
        args += ["-b:v", str(int(bitrate)), "-maxrate", str(int(bitrate * 1.25)), "-bufsize", str(int(bitrate * 2))]
    else:  # bitrate unknown: the encoder's own quality setting
        own = list(_ARGS.get(name, []))
        skip = {"-c:v", "-tag:v", "-preset"}
        i = 0
        while i < len(own):
            if own[i] in skip:
                i += 2
                continue
            args.append(own[i])
            i += 1
    args += ["-g", str(int(gop) or 30)]
    if enc.is_hevc:
        args += ["-tag:v", "hvc1"]
    return args


def test_encode(ffmpeg: str, name: str, ten_bit: bool = False) -> bool:
    enc = Encoder(name, tuple(_ARGS.get(name, ())))
    cmd = [ffmpeg, "-hide_banner", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=256x256:r=30",
           "-frames:v", "1", *video_args(enc, bitrate=8_000_000, ten_bit=ten_bit, gop=30), "-f", "null", "-"]
    try:
        return subprocess.run(cmd, capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def fallbacks(ffmpeg: str, after: str, family: str = "hevc") -> List["Encoder"]:
    """Encoders later in the chain than `after` (all of them if `after` is not in it) that FFmpeg has."""
    chain = CHAINS[family]
    rest = chain[chain.index(after) + 1:] if after in chain else chain
    present = set(available(ffmpeg))
    return [Encoder(n, tuple(_ARGS[n])) for n in rest if n in present]


def pick(ffmpeg: str, family: str = "hevc") -> Encoder:
    key = (ffmpeg, family)
    with _lock:
        if key in _cache:
            return _cache[key]
    present = set(available(ffmpeg))
    for name in CHAINS[family]:
        if name in present and test_encode(ffmpeg, name):
            enc = Encoder(name, tuple(_ARGS[name]))
            with _lock:
                _cache[key] = enc
            return enc
    raise RuntimeError("No working video encoder was found in FFmpeg.")


def clear_cache() -> None:
    with _lock:
        _cache.clear()
