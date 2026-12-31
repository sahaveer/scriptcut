"""Lossless master: the kept pieces in FFV1 video and PCM sound (MKV). Cuts only.

No fades, scaling, frame rate change or sound work: every kept frame and sample is the recorded one.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

PIXEL_FORMATS = {f"yuv{sub}p{depth}" for sub in ("420", "422", "444") for depth in ("", "10le", "12le")}
PCM = {"fltp": "pcm_f32le", "flt": "pcm_f32le", "s16": "pcm_s16le", "s16p": "pcm_s16le",
       "s32": "pcm_s32le", "s32p": "pcm_s32le", "dblp": "pcm_f64le", "dbl": "pcm_f64le"}
BLOCK = 1024 * 1024
Piece = Tuple[int, float, float]  # (clip number, start, end) in the clip's own time


class MasterError(ValueError):
    """Shown to the user as written."""


def media_info(path) -> Tuple[Dict[str, Any], Dict[str, Any], float]:
    raw = subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                                  timeout=60, stderr=subprocess.DEVNULL)
    doc = json.loads(raw)
    video = next((s for s in doc["streams"] if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in doc["streams"] if s["codec_type"] == "audio"), None)
    if not video or not audio:
        raise MasterError("A lossless master needs a video with sound.")
    return video, audio, float(doc["format"]["duration"])


def stored_format(video: Dict[str, Any]) -> str:
    """Phone yuvj video holds the same samples as yuv, marked as full range."""
    return video["pix_fmt"].replace("yuvj", "yuv", 1)


def _must_match(video, audio) -> tuple:
    """Everything that has to be equal before clips can share one lossless stream."""
    turn = next((abs(int(d["rotation"])) for d in video.get("side_data_list", []) if "rotation" in d), 0)
    size = (video["width"], video["height"])
    return (size[::-1] if turn % 180 else size, video["pix_fmt"],
            *((video.get(k) or "unknown") for k in ("color_range", "color_space", "color_transfer", "color_primaries")),
            audio["sample_fmt"], audio["sample_rate"], audio["channels"])


def clip_pieces(keeps: Sequence[Dict[str, float]], offsets: Sequence[float], lengths: Sequence[float]) -> List[Piece]:
    """Split timeline pieces into (clip, start, end) in each recording's own time."""
    pieces = []
    for keep in keeps:
        for i, (offset, length) in enumerate(zip(offsets, lengths)):
            a, b = max(keep["start"], offset), min(keep["end"], offset + length)
            if b - a > 0.0005:
                pieces.append((i, max(0.0, a - offset), b - offset))
    return pieces


def bytes_per_second(source) -> float:
    """Measured from two decoded frames in the middle of the recording, plus its sound."""
    video, audio, length = media_info(source)
    out = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{length / 2:.3f}", "-i", str(source),
                          "-map", "0:V:0", "-frames:v", "2", "-c:v", "ffv1", "-level", "3", "-slicecrc", "1",
                          "-pix_fmt", stored_format(video), "-fps_mode", "passthrough", "-f", "framecrc", "pipe:1"],
                         capture_output=True, timeout=60, check=True).stdout.decode()
    sizes = [int(row.split(",")[4]) for row in out.splitlines() if row and not row.startswith("#")]
    top, _, bottom = video["avg_frame_rate"].partition("/")
    return sum(sizes) / len(sizes) * float(top) / float(bottom or 1) + _sound_rate(audio)


def _sound_rate(audio) -> int:
    pcm = PCM.get(audio["sample_fmt"], "pcm_f32le")
    return int(audio["sample_rate"]) * int(audio["channels"]) * int(pcm[5:7]) // 8


def _run(cmd: List[str], length: float, progress, errors: Path) -> int:
    # Errors go to a file, so a full pipe cannot block FFmpeg.
    with open(errors, "wb") as log:
        proc = subprocess.Popen([cmd[0], "-progress", "pipe:1", "-nostats", *cmd[1:]],
                                stdout=subprocess.PIPE, stderr=log, text=True)
        timer = threading.Timer(6 * 3600, proc.kill)
        timer.start()
        try:
            for line in proc.stdout:
                name, _, value = line.strip().partition("=")
                if name == "out_time_us" and value.isdigit() and progress:
                    progress(min(0.99, int(value) / 1e6 / length))
            return proc.wait()
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()


def _cut_sound(sources, pieces: List[Piece], audio, pcm: str, work: Path) -> Path:
    # Decode each recording once from its beginning: seeking inside AAC can change the decoded noise.
    raw_format, rate = pcm[4:], int(audio["sample_rate"])
    stride = _sound_rate(audio) // rate
    raws = {clip: work / f"full{clip}.pcm" for clip in sorted({clip for clip, _, _ in pieces})}
    for clip, raw in raws.items():
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(sources[clip]), "-map", "0:a:0",
                        "-c:a", pcm, "-f", raw_format, str(raw)], check=True, capture_output=True, timeout=3600)
    cut = work / "cut.pcm"
    with cut.open("xb") as dest:
        for clip, start, end in pieces:
            with raws[clip].open("rb") as src:
                src.seek(round(start * rate) * stride)
                left = (round(end * rate) - round(start * rate)) * stride
                while left:
                    data = src.read(min(left, BLOCK))
                    if not data:
                        if left > rate * stride * 0.12:
                            raise MasterError("The sound ends before the last cut.")
                        dest.write(bytes(left))  # keeps later pieces in step with the picture
                        break
                    dest.write(data)
                    left -= len(data)
    for raw in raws.values():
        raw.unlink()
    return cut


def render(sources: Sequence, pieces: List[Piece], target: Path, work_dir: Path,
           progress: Optional[Callable[[float], None]] = None) -> None:
    """Write the master to `target` (it appears only when finished and checked)."""
    found = [media_info(s) for s in sources]
    for i, (video, audio, _) in enumerate(found):
        if _must_match(video, audio) != _must_match(*found[0][:2]):
            raise MasterError(f"Clip {i + 1} has a different picture size, colour or sound format than clip 1, so they "
                              "cannot share one lossless file. Export an MP4 instead.")
    video, audio, _ = found[0]
    if not pieces:
        raise MasterError("Everything is cut. Bring some words back first.")
    pixel, pcm = stored_format(video), PCM.get(audio["sample_fmt"])
    if pixel not in PIXEL_FORMATS or not pcm:
        raise MasterError("This recording's format is not supported for a lossless master. Export an MP4 instead.")
    length = sum(end - start for _, start, end in pieces)

    runs: List[Tuple[int, List[Tuple[float, float]]]] = []  # one input per stretch that moves forward in one clip
    for clip, start, end in pieces:
        if runs and runs[-1][0] == clip and start >= runs[-1][1][-1][1]:
            runs[-1][1].append((start, end))
        else:
            runs.append((clip, [(start, end)]))
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror", "-y"]
    filters = []
    for i, (clip, ranges) in enumerate(runs):
        seek = 0 if len(runs) == 1 else max(0, math.floor(ranges[0][0]) - 1)
        if len(runs) > 1:
            cmd += ["-ss", str(seek), "-t", f"{ranges[-1][1] - seek + 0.25:.6f}"]
        cmd += ["-i", str(sources[clip])]
        # Subtract the removed gaps on the recording's own clock: variable frame rates keep their timing.
        select, gaps, previous = [], [], 0.0
        for start, end in ranges:
            start, end = start - seek, end - seek
            select.append(f"gte(t,{start:.6f})*lt(t,{end:.6f})")
            gaps.append(f"gte(T,{start:.6f})*{start - previous:.6f}")
            previous = end
        label = "v" if len(runs) == 1 else f"v{i}"
        filters.append(f"[{i}:V:0]select='{'+'.join(select)}',settb=AVTB,setpts='PTS-({'+'.join(gaps)})/TB'[{label}]")
    if len(runs) > 1:
        filters.append("".join(f"[v{i}]" for i in range(len(runs))) + f"concat=n={len(runs)}:v=1:a=0[v]")

    with tempfile.TemporaryDirectory(dir=work_dir, prefix="tmp_master_") as tmp:
        work = Path(tmp)
        cut = _cut_sound(sources, pieces, audio, pcm, work)
        graph, made, errors = work / "cuts.txt", work / "master.mkv", work / "errors.txt"
        graph.write_text(";".join(filters), encoding="ascii")
        cmd += ["-f", pcm[4:], "-ar", audio["sample_rate"], "-ac", str(audio["channels"]), "-i", str(cut),
                "-/filter_complex", str(graph), "-map", "[v]", "-map", f"{len(runs)}:a:0",
                "-fps_mode", "passthrough", "-enc_time_base:v", "1:1000", "-c:v", "ffv1", "-level", "3",
                "-threads", "4", "-slicecrc", "1", "-pix_fmt", pixel,
                *(["-color_range", "pc"] if video["pix_fmt"].startswith("yuvj") else []),
                "-c:a", "copy", "-map_metadata", "-1", str(made)]
        if _run(cmd, length, progress, errors):
            raise subprocess.CalledProcessError(1, "ffmpeg", stderr=errors.read_bytes()[-2000:])
        v, a, made_length = media_info(made)
        if (v["codec_name"] != "ffv1" or v["pix_fmt"] != pixel or a["codec_name"] != pcm
                or a["sample_rate"] != audio["sample_rate"] or abs(made_length - length) > 0.15):
            raise MasterError("The lossless master did not pass its check. Please try again.")
        os.replace(made, target)
