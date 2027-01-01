"""Several recordings in one project.

The clips play one after the other on one timeline. `meta["clips"]` holds them, by media id:
  {"preview": <media id>, "size": [w, h], "encoder": <name>,
   "items": [{"media_id", "name", "start", "duration", "width", "height"}, ...]}
`preview` is one joined file (picture and sound of every clip) that the player and the pause search read.
The export reads the original recordings.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from scriptcut.server import encode

PREVIEW_FPS = 30
PREVIEW_LONG_SIDE = 1280


def total_length(items: List[Dict[str, Any]]) -> float:
    return items[-1]["start"] + items[-1]["duration"]


def preview_size(width: int, height: int) -> List[int]:
    k = min(1.0, PREVIEW_LONG_SIDE / max(width, height, 1))
    return [max(2, round(v * k / 2) * 2) for v in (width, height)]


def _frames(items, index: int) -> int:
    """Preview frames of one clip. Counted from the start of the timeline, so rounding never adds up."""
    start, end = items[index]["start"], items[index]["start"] + items[index]["duration"]
    return max(1, round(end * PREVIEW_FPS) - round(start * PREVIEW_FPS))


def build_preview(studio, items: List[Dict[str, Any]], previous: Optional[Dict[str, Any]],
                  report: Callable[[float], None]) -> Dict[str, Any]:
    """Make the joined preview and return the new `clips` value. `previous` is the value for all but the last clip."""
    from scriptcut.engine import encoders
    from scriptcut.engine.audio_mastering import join_source_audio

    enc = encoders.pick("ffmpeg", "h264")
    width, height = size = preview_size(items[0]["width"], items[0]["height"])
    sources = [studio.media_file(i["media_id"]) for i in items]
    if any(s is None for s in sources):
        raise ValueError("A clip of this project is missing.")
    old = studio.media_file(previous["preview"]) if previous and previous["encoder"] == enc.name else None
    preview_id = studio.new_id()
    folder = studio.paths.media / preview_id
    folder.mkdir(parents=True)
    try:
        studio.paths.temp.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=studio.paths.temp, prefix="clips_") as tmp:
            work = Path(tmp)
            pieces = [old] if old else []
            first = len(items) - 1 if old else 0
            for n in range(first, len(items)):
                piece = work / f"piece_{n}.mp4"
                encode.run([
                    "ffmpeg", "-y", "-v", "error", "-i", str(sources[n]), "-map", "0:V:0", "-an",
                    "-vf", f"fps={PREVIEW_FPS},scale={width}:{height}:force_original_aspect_ratio=decrease,"
                           f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,"
                           "tpad=stop=-1:stop_mode=clone",
                    "-frames:v", str(_frames(items, n)), *enc.args, "-video_track_timescale", "15360", str(piece),
                ], items[n]["duration"], lambda f, _n=n: report((_n - first + f) / (len(items) - first) * 0.9))
                pieces.append(piece)
            playlist = work / "pieces.txt"
            playlist.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in pieces), encoding="utf-8")
            sound = work / "sound.wav"
            join_source_audio(sources, sound, work, [i["duration"] for i in items])
            report(0.95)
            part = folder / "preview.part.mp4"
            subprocess.run([
                "ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(playlist), "-i", str(sound),
                "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
                "-movflags", "+faststart", str(part),
            ], check=True, capture_output=True)
            part.replace(folder / "preview.mp4")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    report(1.0)
    return {"preview": preview_id, "size": size, "encoder": enc.name, "items": items}


def append(studio, project_id: str, expected: Optional[Dict[str, Any]], clips: Dict[str, Any],
           words: List[Dict[str, Any]], silences: List[Dict[str, Any]], suggest: Callable[[Any], list]) -> None:
    """Put the last clip of `clips` at the end of the open project, as one edit that undo takes back.

    Raises ValueError when the project is no longer the one the preview was made for."""
    from scriptcut.engine.drift_schema import DriftProjectModel

    path = studio.media_file(clips["preview"])
    offset, total = clips["items"][-1]["start"], total_length(clips["items"])

    def op(model):
        before = {id(s): (s.get("is_deleted"), s.get("deleted_with_words")) for s in model.silences}
        known = {w["id"] for w in model.words}
        model.append_transcript_media(str(path), words, silences, offset, total)
        model.cut_silences(min_duration=0.75)
        for s in model.silences:  # the first cut is for the new clip only
            if id(s) in before:
                s["is_deleted"], with_words = before[id(s)]
                s.pop("deleted_with_words", None)
                if with_words is not None:
                    s["deleted_with_words"] = with_words
        part = DriftProjectModel("", metadata={"duration": total, "fps": model.fps, "width": 0, "height": 0})
        part.words = [w for w in model.words if w["id"] not in known]
        part.silences = [s for s in model.silences if s["start"] >= offset]
        held = studio.meta.get("suggestions") or []
        last = max((int(s["id"][1:]) for s in held if s["id"][1:].isdigit()), default=0)
        fresh = [{**s, "id": f"s{last + n}"} for n, s in enumerate(suggest(part), start=1)]
        studio.meta["suggestions"] = held + fresh
        studio.meta["clips"] = clips
        studio.meta["duration"] = round(total, 3)

    with studio.lock:
        if studio.active_id != project_id:
            raise ValueError("The project was closed. Open it and add the clip again.")
        if studio.meta.get("clips") != expected:
            raise ValueError("The clips changed meanwhile. Add the clip again.")
        # Every clip and preview stays listed here, so undo and redo find them and deleting the project
        # removes them. Older ScriptCut versions keep and delete these ids too.
        held = studio.meta.setdefault("old_media", [])
        ids = [m for m in (clips["items"][-1]["media_id"], clips["preview"]) if m not in held]
        held.extend(ids)
        try:
            studio.commit(studio.revision, op)
        except Exception:
            studio.meta["old_media"] = [m for m in held if m not in ids]
            raise
