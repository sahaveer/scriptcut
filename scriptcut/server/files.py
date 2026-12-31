"""File-name checks and media probing. The browser never sends paths; names are checked and sanitised."""
from __future__ import annotations

import json
import re
import subprocess
import unicodedata
from pathlib import Path
from typing import Any, Dict, Optional

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}
ASSET_EXT = {
    "image": {".png", ".jpg", ".jpeg", ".webp"},
    "video": {".mp4", ".mov", ".mkv", ".webm"},
    "audio": {".wav", ".mp3", ".m4a", ".ogg"},
}
MAX_ASSET = 2 * 1024 ** 3
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def check_filename(name: str) -> Optional[str]:
    """Return the problem with a client file name, or None if it is acceptable."""
    if not name or len(name) > 255:
        return "Choose a file with a normal name."
    if "/" in name or "\\" in name or ".." in name or any(ord(c) < 32 for c in name) or ":" in name:
        return "Choose a file with a normal name."
    ext = Path(name).suffix.lower()
    if ext not in VIDEO_EXT | AUDIO_EXT | set().union(*ASSET_EXT.values()):
        return "ScriptCut opens video (MP4, MOV, MKV, WEBM) and audio (MP3, WAV, M4A) files."
    return None


def is_source_media(name: str) -> bool:
    """True for files a project can be made from (video or audio), not for image-only assets."""
    return Path(name).suffix.lower() in VIDEO_EXT | AUDIO_EXT


def kind_of(name: str) -> str:
    return "audio" if Path(name).suffix.lower() in AUDIO_EXT else "video"


def safe_name(name: str, max_stem: int = 80) -> str:
    """ASCII, no spaces, no reserved names: 'Café vlog.mp4' -> 'Cafe_vlog.mp4'."""
    p = Path(name)
    stem = unicodedata.normalize("NFKD", p.stem).encode("ascii", "ignore").decode()
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")[:max_stem] or "recording"
    if stem.lower() in _RESERVED:
        stem = "file_" + stem
    return stem + p.suffix.lower()


def display_name(name: str) -> str:
    """Project name shown in the UI: the file name without extension, tidied."""
    stem = Path(name).stem
    stem = re.sub(r"[_]+", " ", stem)
    stem = re.sub(r"\s+", " ", "".join(c for c in stem if c.isprintable())).strip()
    return stem[:120] or "Untitled"


def probe(path: Path) -> Dict[str, Any]:
    cmd = ["ffprobe", "-v", "error", "-show_entries",
           "stream=codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,duration:"
           "stream_side_data=rotation:stream_tags=rotate:"
           "stream_disposition=attached_pic:format=duration",
           "-of", "json", str(path)]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise ValueError("unreadable")
    data = json.loads(res.stdout or "{}")
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration = float((data.get("format") or {}).get("duration") or 0.0)

    def rate(text):
        try:
            num, _, den = str(text or "0/1").partition("/")
            return float(num) / float(den or 1)
        except (ValueError, ZeroDivisionError):
            return 0.0

    fps = rate(video.get("avg_frame_rate")) if video else 0.0
    if video and (fps <= 0 or fps > 240):
        fps = rate(video.get("r_frame_rate"))
    width, height = (int(video.get("width") or 0), int(video.get("height") or 0)) if video else (0, 0)
    if video:  # phones store upright video on its side with a turn mark; FFmpeg and browsers show it upright
        turns = [d["rotation"] for d in video.get("side_data_list") or [] if d.get("rotation") not in (None, "")]
        turn = float(turns[0] if turns else (video.get("tags") or {}).get("rotate") or 0)
        if round(abs(turn)) % 180 == 90:
            width, height = height, width
    return {
        "has_video": video is not None,
        "has_audio": audio is not None,
        "duration": duration,
        "width": width,
        "height": height,
        "fps": round(fps, 3) if fps else 30.0,
        "vcodec": video.get("codec_name") if video else None,
        "acodec": audio.get("codec_name") if audio else None,
    }


def browser_playable(info: Dict[str, Any], path: Path) -> bool:
    return (info.get("vcodec") == "h264" and info.get("acodec") in ("aac", "mp3", None)
            and path.suffix.lower() in (".mp4", ".m4v", ".mov"))
